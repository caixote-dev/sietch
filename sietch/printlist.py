"""Print the folder listing, or save it as a PDF ("Print to File" in the print dialog).

The list uses the columns, sort order, hidden-file setting and search filter of the
Details view. A "File List" tab in the print dialog can include all subfolders,
printed as an indented tree.

Sietch shows GTK's print dialog itself rather than letting Gtk.PrintOperation do it:
on GNOME, GTK 4 hands its dialog to the desktop portal, which drops the File List tab
and cannot preview. The list is rendered to a PDF and sent with Gtk.PrintJob."""

import functools
import os
import shutil
import tempfile

from gi.repository import Gio, GLib, Gtk, Pango, PangoCairo

from . import util
from .folderview import ATTRS, COLUMN_TITLES

MAX_ROWS = 20000          # stop walking subfolders after this many entries
FONT = "Sans 9"
INDENT = 12               # points per subfolder level
GAP = 14                  # points between columns
MAX_COL = 0.28            # no column but Name gets more than this share of the width

_settings = None          # print settings kept between prints in this session
_page_setup = None
_include_subfolders = False


class _Row:
    __slots__ = ("info", "depth")

    def __init__(self, info, depth):
        self.info = info
        self.depth = depth


def collect_rows(view, recursive, limit=MAX_ROWS):
    """Rows as the view shows them; with recursive, each folder is followed by its
    contents (same sort order), skipping symlinked folders. Returns (rows, truncated)."""
    rows = []
    if view.search_recursive and view.search_text:
        recursive = False  # results already come from all subfolders
    show_hidden = view.cfg.get("show_hidden")
    key = functools.cmp_to_key(lambda a, b: int(view.sorter.compare(a, b)))

    def walk(folder, depth):
        try:
            enum = folder.enumerate_children(ATTRS, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
            children = []
            for info in enum:
                if show_hidden or not util.is_hidden(info):
                    info.set_attribute_object("standard::file", folder.get_child(info.get_name()))
                    children.append(info)
            enum.close(None)
        except GLib.Error:
            return False
        for info in sorted(children, key=key):
            if not add(info, depth):
                return True
        return False

    def add(info, depth):
        if len(rows) >= limit:
            return False
        rows.append(_Row(info, depth))
        if recursive and util.is_dir(info) and not info.get_is_symlink():
            f = util.info_file(info)
            if f is not None and walk(f, depth + 1):
                return False
        return len(rows) < limit

    truncated = False
    for i in range(view.sort_model.get_n_items()):
        if not add(view.sort_model.get_item(i), 0):
            truncated = len(rows) >= limit
            break
    return rows, truncated


def visible_columns(view):
    cols = view.columnview.get_columns()
    out = []
    for i in range(cols.get_n_items()):
        c = cols.get_item(i)
        if c.get_visible():
            out.append(c.get_id())
    if "name" not in out:
        out.insert(0, "name")
    return out


class FileListPrint:
    def __init__(self, window, view):
        self.window = window
        self.view = view
        self.location = view.location
        self.columns = visible_columns(view)
        self.recursive = _include_subfolders
        self.rows = []
        self.truncated = False
        self.job_name = f"Files in {self._folder_name()}"
        self.dialog = None

    def _folder_name(self):
        if self.location is None:
            return "folder"
        return self.location.get_basename() or util.display_path(self.location)

    def _initial_settings(self):
        if _settings is not None:
            settings = _settings.copy()
        else:
            settings = Gtk.PrintSettings()
            settings.set(Gtk.PRINT_SETTINGS_OUTPUT_FILE_FORMAT, "pdf")
        docs = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS) or GLib.get_home_dir()
        name = f"Files in {self._folder_name()}".replace("/", "-")
        settings.set(Gtk.PRINT_SETTINGS_OUTPUT_URI, Gio.File.new_for_path(docs).get_child(name + ".pdf").get_uri())
        settings.set(Gtk.PRINT_SETTINGS_OUTPUT_BASENAME, name)
        return settings

    # -- rendering to PDF
    def export_pdf(self, path, page_setup=None, settings=None):
        """Lay the list out on pages of page_setup and write it to path as PDF."""
        op = Gtk.PrintOperation()
        op.set_job_name(self.job_name)
        op.set_unit(Gtk.Unit.POINTS)
        if page_setup is not None:
            op.set_default_page_setup(page_setup)
        if settings is not None:
            op.set_print_settings(settings)
        op.connect("begin-print", self._begin)
        op.connect("draw-page", self._draw)
        op.set_export_filename(path)
        return op.run(Gtk.PrintOperationAction.EXPORT, self.window)

    def _temp_pdf(self, page_setup, settings):
        fd, path = tempfile.mkstemp(prefix="sietch-print-", suffix=".pdf")
        os.close(fd)
        try:
            res = self.export_pdf(path, page_setup, settings)
        except GLib.Error as e:
            os.unlink(path)
            util.show_error(self.window, "Could not print", e.message)
            return None
        if res != Gtk.PrintOperationResult.APPLY:
            os.unlink(path)
            return None
        return path

    # -- dialog
    def show_dialog(self):
        dlg = Gtk.PrintUnixDialog(title="Print File List", transient_for=self.window, modal=True)
        dlg.set_settings(self._initial_settings())
        if _page_setup is not None:
            dlg.set_page_setup(_page_setup)
        dlg.set_embed_page_setup(True)
        dlg.set_support_selection(False)
        # Sietch only makes PDF; copies, page ranges, n-up and the like are left to the printer
        dlg.set_manual_capabilities(Gtk.PrintCapabilities.GENERATE_PDF | Gtk.PrintCapabilities.PREVIEW)
        dlg.add_custom_tab(self._create_widget(), Gtk.Label(label="File List"))
        dlg.connect("response", self._on_response)
        self.dialog = dlg
        dlg.present()

    def _on_response(self, dlg, response):
        global _settings, _page_setup
        if dlg is not self.dialog:
            return  # already handled (the dialog can answer twice when closing)
        self.recursive = self._sub_check.get_active()
        settings, page_setup = dlg.get_settings(), dlg.get_page_setup()
        if response == Gtk.ResponseType.APPLY:  # Preview: the dialog stays open
            self._preview(page_setup, settings)
            return
        printer = dlg.get_selected_printer()
        self.dialog = None
        dlg.set_visible(False)
        GLib.idle_add(lambda: dlg.destroy() and False)  # GTK's own response handlers still run after ours
        if response != Gtk.ResponseType.OK or printer is None:
            return
        _settings, _page_setup = settings.copy(), page_setup.copy()
        self._apply_widget()
        self._print(printer, settings, page_setup)

    def _print(self, printer, settings, page_setup):
        if not printer.accepts_pdf():
            util.show_error(self.window, "Could not print",
                            f"The printer “{printer.get_name()}” does not accept PDF documents.")
            return
        path = self._temp_pdf(page_setup, settings)
        if path is None:
            return
        job = Gtk.PrintJob.new(self.job_name, printer, settings, page_setup)
        try:
            job.set_source_file(path)
        except GLib.Error as e:
            os.unlink(path)
            util.show_error(self.window, "Could not print", e.message)
            return
        window = self.window

        def sent(j, error):
            try:
                os.unlink(path)
            except OSError:
                pass
            if error is not None:
                util.show_error(window, "Could not print", str(error))
            elif hasattr(window, "show_toast"):
                if printer.is_virtual():
                    out = settings.get(Gtk.PRINT_SETTINGS_OUTPUT_URI)
                    name = Gio.File.new_for_uri(out).get_basename() if out else "the file"
                    window.show_toast(f"Saved {name}")
                else:
                    window.show_toast(f"Sent to {printer.get_name()}")
        job.send(sent)

    def _preview(self, page_setup, settings):
        path = self._temp_pdf(page_setup, settings)
        if path is None:
            return
        cmd = Gtk.Settings.get_default().props.gtk_print_preview_command or ""
        try:
            ok, argv = GLib.shell_parse_argv(cmd) if cmd else (False, [])
        except GLib.Error:
            ok, argv = False, []
        if ok and argv and shutil.which(argv[0]):
            fd, keyfile = tempfile.mkstemp(prefix="sietch-print-", suffix=".settings")
            os.close(fd)
            try:
                settings.to_file(keyfile)
            except GLib.Error:
                pass
            argv = [a.replace("%f", path).replace("%s", keyfile) for a in argv]
            try:
                Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE)
                return
            except GLib.Error:
                pass
        util.launch_default(Gio.File.new_for_path(path), self.dialog or self.window)

    def _create_widget(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for m in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{m}")(12)
        self._sub_check = Gtk.CheckButton(label="Include subfolders", active=self.recursive)
        box.append(self._sub_check)
        hint = Gtk.Label(xalign=0, wrap=True, max_width_chars=60,
                         label="Subfolder contents are listed under each folder, indented. "
                               "Columns, sort order, hidden files and the search filter follow the "
                               "Details view. To save a PDF, pick “Print to File” on the General tab.")
        hint.add_css_class("dim-label")
        box.append(hint)
        return box

    def _apply_widget(self):
        global _include_subfolders
        _include_subfolders = self.recursive

    # -- layout
    def _begin(self, op, context):
        self.rows, self.truncated = collect_rows(self.view, self.recursive)
        width = context.get_width()
        self.font = Pango.FontDescription.from_string(FONT)
        self.bold = self.font.copy()
        self.bold.set_weight(Pango.Weight.BOLD)
        layout = self._layout(context, "Ag")
        self.line_h = layout.get_pixel_size()[1] + 2

        # widths: every column but Name fits its widest text (capped); Name takes the rest
        self.widths = {}
        for cid in self.columns:
            if cid == "name":
                continue
            w = self._text_width(context, COLUMN_TITLES.get(cid, cid), self.bold)
            for row in self.rows:
                w = max(w, self._text_width(context, self.view._column_text(cid, row.info), self.font))
            self.widths[cid] = min(w, width * MAX_COL)
        rest = width - sum(self.widths.values()) - GAP * (len(self.columns) - 1)
        self.widths["name"] = max(rest, width * 0.25)

        header_lines = 3 + (1 if self.truncated else 0)   # title, details, blank (+ truncation note)
        per_page = max(1, int(context.get_height() // self.line_h) - 2)  # column header + footer
        first = max(1, per_page - header_lines)
        n = len(self.rows)
        pages = 1 if n <= first else 1 + -(-(n - first) // per_page)
        self.first_rows = first
        self.per_page = per_page
        op.set_n_pages(pages)

    def _layout(self, context, text, font=None, width=None, align=Pango.Alignment.LEFT):
        layout = context.create_pango_layout()
        layout.set_font_description(font or self.font)
        layout.set_text(text, -1)
        layout.set_alignment(align)
        if width is not None:
            layout.set_width(int(width * Pango.SCALE))
            layout.set_ellipsize(Pango.EllipsizeMode.END)
        return layout

    def _text_width(self, context, text, font):
        if not text:
            return 0
        return self._layout(context, text, font).get_pixel_size()[0]

    def _draw(self, op, context, page):
        cr = context.get_cairo_context()
        cr.set_source_rgb(0, 0, 0)
        y = 0
        if page == 0:
            start, count = 0, self.first_rows
            title = self._layout(context, util.display_path(self.location) if self.location else "", self.bold,
                                 context.get_width())
            self._show(cr, title, 0, y)
            y += self.line_h
            n = len(self.rows)
            info = (f"{n} item{'s' if n != 1 else ''}" + (", including subfolders" if self.recursive else "")
                    + " · printed " + util.format_dt(GLib.DateTime.new_now_local()))
            self._show(cr, self._layout(context, info), 0, y, grey=True)
            y += self.line_h
            if self.truncated:
                self._show(cr, self._layout(context, f"Only the first {MAX_ROWS} entries are listed."), 0, y)
                y += self.line_h
            y += self.line_h
        else:
            start = self.first_rows + (page - 1) * self.per_page
            count = self.per_page

        # column header
        x = 0
        for cid in self.columns:
            align = Pango.Alignment.RIGHT if cid == "size" else Pango.Alignment.LEFT
            self._show(cr, self._layout(context, COLUMN_TITLES.get(cid, cid), self.bold, self.widths[cid], align), x, y)
            x += self.widths[cid] + GAP
        y += self.line_h
        cr.set_line_width(0.5)
        cr.move_to(0, y - 1.5)
        cr.line_to(context.get_width(), y - 1.5)
        cr.stroke()

        for row in self.rows[start:start + count]:
            x = 0
            for cid in self.columns:
                w = self.widths[cid]
                if cid == "name":
                    indent = min(row.depth * INDENT, w * 0.5)
                    text = row.info.get_display_name() + ("/" if util.is_dir(row.info) else "")
                    font = self.bold if util.is_dir(row.info) else self.font
                    self._show(cr, self._layout(context, text, font, w - indent), x + indent, y)
                else:
                    align = Pango.Alignment.RIGHT if cid == "size" else Pango.Alignment.LEFT
                    self._show(cr, self._layout(context, self.view._column_text(cid, row.info), None, w, align), x, y)
                x += w + GAP
            y += self.line_h

        footer = self._layout(context, f"Page {page + 1} of {op.get_property('n-pages')}", None,
                              context.get_width(), Pango.Alignment.CENTER)
        self._show(cr, footer, 0, context.get_height() - self.line_h, grey=True)

    def _show(self, cr, layout, x, y, grey=False):
        cr.save()
        if grey:
            cr.set_source_rgb(0.4, 0.4, 0.4)
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        cr.restore()

    def run(self, export_path=None):
        """Show the print dialog; export_path skips it and writes a PDF (used by tests)."""
        if export_path:
            return self.export_pdf(export_path)
        self.show_dialog()
        return None


def print_folder(window, view, export_path=None):
    if view is None or view.location is None:
        return None
    if view.dirlist.is_loading():
        # print the whole folder, not the part listed so far
        ctx = GLib.MainContext.default()
        end = GLib.get_monotonic_time() + 10 * 1000000
        while view.dirlist.is_loading() and GLib.get_monotonic_time() < end:
            ctx.iteration(True)
    return FileListPrint(window, view).run(export_path)

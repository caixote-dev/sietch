"""Dialogs: name prompts, properties, connect to server, compress, preferences."""

import os
import stat
import threading

from gi.repository import Adw, Gio, GLib, Gtk

from . import archive, commands, util
from .fileops import tree_stats


# ---------------------------------------------------------------- name prompt

def ask_name(window, title, initial, callback, parent_dir=None, select_stem=True, action_label="Create",
             rename=False):
    """Ask for a file name. callback(name) is called with a valid name."""
    dlg = Adw.AlertDialog.new(title, None)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("ok", action_label)
    dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("ok")
    dlg.set_close_response("cancel")

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    entry = Gtk.Entry(text=initial, activates_default=True)
    error = Gtk.Label(xalign=0, wrap=True)
    error.add_css_class("error")
    error.add_css_class("caption")
    box.append(entry)
    box.append(error)
    dlg.set_extra_child(box)

    def validate(*_):
        name = entry.get_text().strip()
        msg = ""
        if not name:
            msg = " "
        elif "/" in name or name in (".", ".."):
            msg = "Names cannot contain “/” or be “.” or “..”."
        elif parent_dir is not None and not (rename and name == initial) and parent_dir.get_child(name).query_exists(None):
            msg = f"An item named “{name}” already exists."
        error.set_text(msg.strip())
        dlg.set_response_enabled("ok", not msg)
        return not msg

    entry.connect("changed", validate)
    validate()

    def on_response(d, response):
        if response == "ok":
            name = entry.get_text().strip()
            if name and not (rename and name == initial):
                callback(name)

    dlg.connect("response", on_response)
    dlg.present(window)

    def select():
        entry.grab_focus()
        if select_stem:
            stem, _ = util.split_ext(initial)
            entry.select_region(0, len(stem))
        else:
            entry.select_region(0, -1)
        return False
    GLib.idle_add(select)


def new_file_dialog(window, parent_dir, templates, preselect, callback):
    """New File with an optional template as the base. callback(name, template_path_or_None)."""
    dlg = Adw.AlertDialog.new("New File", None)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("ok", "Create")
    dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("ok")
    dlg.set_close_response("cancel")

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    labels = ["Empty file"] + [label for label, _ in templates]
    paths = [None] + [path for _, path in templates]
    picker = None
    if templates:
        row = Gtk.Box(spacing=8)
        cap = Gtk.Label(label="Based on")
        cap.add_css_class("dim-label")
        row.append(cap)
        picker = Gtk.DropDown.new_from_strings(labels)
        picker.set_hexpand(True)
        picker.set_enable_search(len(labels) > 8)
        row.append(picker)
        box.append(row)
    entry = Gtk.Entry(activates_default=True)
    error = Gtk.Label(xalign=0, wrap=True)
    error.add_css_class("error")
    error.add_css_class("caption")
    box.append(entry)
    box.append(error)
    if not templates:
        hint = Gtk.Label(xalign=0, wrap=True,
                         label=f"Tip: files placed in {commands.templates_dir()} are offered as templates.")
        hint.add_css_class("caption")
        hint.add_css_class("dim-label")
        box.append(hint)
    dlg.set_extra_child(box)

    def suggested(index):
        base = os.path.basename(paths[index]) if paths[index] else "New File.txt"
        return util.unique_child(parent_dir, base).get_basename()

    state = {"auto_name": None}

    def set_name(index):
        state["auto_name"] = suggested(index)
        entry.set_text(state["auto_name"])
        stem, _ = util.split_ext(entry.get_text())
        entry.grab_focus()
        entry.select_region(0, len(stem))

    def validate(*_):
        name = entry.get_text().strip()
        msg = ""
        if not name:
            msg = " "
        elif "/" in name or name in (".", ".."):
            msg = "Names cannot contain “/” or be “.” or “..”."
        elif parent_dir.get_child(name).query_exists(None):
            msg = f"An item named “{name}” already exists."
        error.set_text(msg.strip())
        dlg.set_response_enabled("ok", not msg)

    def on_changed(*_):
        validate()

    def on_pick(*_):
        # keep a name the user typed; otherwise follow the template's name/extension
        if entry.get_text().strip() in ("", state["auto_name"]):
            set_name(picker.get_selected())

    entry.connect("changed", on_changed)
    if picker is not None:
        start = paths.index(preselect) if preselect in paths else 0
        picker.set_selected(start)
        picker.connect("notify::selected", on_pick)
        GLib.idle_add(lambda: set_name(start) and False)
    else:
        GLib.idle_add(lambda: set_name(0) and False)

    def on_response(d, response):
        if response == "ok":
            name = entry.get_text().strip()
            if name:
                callback(name, paths[picker.get_selected()] if picker is not None else None)

    dlg.connect("response", on_response)
    dlg.present(window)


# ---------------------------------------------------------------- properties

class _PropertyRow(Adw.ActionRow):
    """Full-width property row: small dim label on top, the value below it."""

    def __init__(self, title, value):
        super().__init__(title=title)
        self.add_css_class("property")
        self.set_use_markup(False)
        self.set_subtitle_selectable(True)
        self.set_subtitle_lines(0)
        self.set_text(value)

    def set_text(self, value):
        self.set_subtitle(value or "—")


def show_properties(window, files):
    files = [f for f in files if f is not None]
    if not files:
        return
    built = build_properties(window, files)
    if built is None:
        return
    content, cancel = built
    dlg = Adw.Dialog()
    dlg.set_title("Properties")
    dlg.set_content_width(500)
    dlg.set_content_height(640)
    dlg.set_child(content)
    dlg.connect("closed", lambda *_: cancel.cancel())
    dlg.present(window)


def build_properties(window, files):
    """Build the properties view. Returns (widget, cancellable) or None."""
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(Adw.HeaderBar())
    page = Adw.PreferencesPage()
    toolbar.set_content(page)
    cancel = Gio.Cancellable()

    top = Adw.PreferencesGroup()       # icon + name (kept separate so it sits above the rows)
    page.add(top)
    general = Adw.PreferencesGroup()
    page.add(general)

    def row(group, title, value, selectable=True):
        r = _PropertyRow(title, value)
        group.add(r)
        return r

    attrs = "standard::*,time::*,unix::*,owner::*,access::*,filesystem::*"
    if len(files) == 1:
        f = files[0]
        try:
            info = f.query_info(attrs, Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error as e:
            util.show_error(window, "Cannot read properties", e.message)
            return None
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.CENTER)
        img = Gtk.Image.new_from_gicon(info.get_icon())
        img.set_pixel_size(72)
        header.append(img)
        title = Gtk.Label(label=info.get_display_name(), wrap=True, selectable=True,
                          justify=Gtk.Justification.CENTER, focusable=False)
        title.add_css_class("title-3")
        header.append(title)
        top.add(header)
        row(general, "Type", util.content_description(info))
        if info.get_content_type() and not util.is_dir(info):
            row(general, "MIME type", info.get_content_type())
        row(general, "Location", util.display_path(f.get_parent()) if f.get_parent() else "")
        if info.get_is_symlink():
            row(general, "Link target", info.get_symlink_target())
        size_lbl = row(general, "Size", "" if util.is_dir(info) else
                       f"{util.format_size(info.get_size())} ({info.get_size():,} bytes)")
        if util.is_dir(info):
            contents_lbl = row(general, "Contents", "Calculating…")
            size_lbl.set_text("Calculating…")
            _calc_async([f], cancel, size_lbl, contents_lbl)

        dates = Adw.PreferencesGroup(title="Dates")
        page.add(dates)
        row(dates, "Modified", util.format_dt(info.get_modification_date_time()))
        if info.has_attribute("time::created"):
            row(dates, "Created", util.format_dt(info.get_creation_date_time()))
        if info.has_attribute("time::access"):
            row(dates, "Accessed", util.format_dt(info.get_access_date_time()))

        if info.has_attribute("unix::mode"):
            _permissions_group(page, f, info, window)
    else:
        header = Gtk.Label(label=f"{len(files)} items selected")
        header.add_css_class("title-3")
        top.add(header)
        parent = files[0].get_parent()
        row(general, "Location", util.display_path(parent) if parent else "")
        size_lbl = row(general, "Total size", "Calculating…")
        contents_lbl = row(general, "Contents", "Calculating…")
        _calc_async(files, cancel, size_lbl, contents_lbl, include_self=True)

    return toolbar, cancel


def _calc_async(files, cancel, size_lbl, contents_lbl, include_self=False):
    def work():
        total = nfiles = nfolders = 0
        for f in files:
            try:
                info = f.query_info("standard::type,standard::size", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, cancel)
            except GLib.Error:
                continue
            if info.get_file_type() == Gio.FileType.DIRECTORY:
                s, fi, fo = tree_stats(f, cancel)
                total += s
                nfiles += fi
                nfolders += fo + (1 if include_self else 0)
            else:
                total += info.get_size()
                nfiles += 1
        GLib.idle_add(done, total, nfiles, nfolders)

    def done(total, nfiles, nfolders):
        if cancel.is_cancelled():
            return False
        size_lbl.set_text(f"{util.format_size(total)} ({total:,} bytes)")
        contents_lbl.set_text(f"{nfiles:,} file{'s' if nfiles != 1 else ''}, {nfolders:,} folder{'s' if nfolders != 1 else ''}")
        return False

    threading.Thread(target=work, daemon=True).start()


def _permissions_group(page, f, info, window):
    """Permission checkboxes plus their octal value, laid out to teach how the numbers work:
    each digit is Read (4) + Write (2) + Execute (1) for owner, group and others."""
    mode = info.get_attribute_uint32("unix::mode")
    state = {"mode": stat.S_IMODE(mode), "updating": False}
    group = Adw.PreferencesGroup(title="Permissions",
                                 description=f"Owner: {info.get_attribute_string('owner::user') or '?'}    "
                                             f"Group: {info.get_attribute_string('owner::group') or '?'}")
    page.add(group)
    grid = Gtk.Grid(column_spacing=22, row_spacing=8, halign=Gtk.Align.CENTER)
    grid.set_margin_top(12)
    grid.set_margin_start(12)
    grid.set_margin_end(12)
    for c, (h, n) in enumerate((("", ""), ("Read", "4"), ("Write", "2"), ("Execute", "1"), ("Digit", ""))):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        lbl = Gtk.Label(label=h)
        lbl.add_css_class("dim-label")
        box.append(lbl)
        if n:
            num = Gtk.Label(label=n)
            num.add_css_class("caption")
            num.add_css_class("accent")
            num.add_css_class("monospace")
            box.append(num)
        grid.attach(box, c, 0, 1, 1)
    who = [("Owner", 6, stat.S_IRUSR, stat.S_IWUSR, stat.S_IXUSR),
           ("Group", 3, stat.S_IRGRP, stat.S_IWGRP, stat.S_IXGRP),
           ("Others", 0, stat.S_IROTH, stat.S_IWOTH, stat.S_IXOTH)]
    checks = []
    sums = []
    editable = (hasattr(os, "getuid") and f.get_path() is not None
                and info.get_attribute_uint32("unix::uid") == os.getuid())
    for r, (name, shift, *masks) in enumerate(who, start=1):
        grid.attach(Gtk.Label(label=name, xalign=0), 0, r, 1, 1)
        for c, m in enumerate(masks, start=1):
            cb = Gtk.CheckButton(sensitive=editable, halign=Gtk.Align.CENTER)
            checks.append((cb, m))
            grid.attach(cb, c, r, 1, 1)
        total = Gtk.Label(xalign=0)
        total.add_css_class("monospace")
        sums.append((total, shift))
        grid.attach(total, 4, r, 1, 1)

    # octal + symbolic summary, with an editable octal field
    summary = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
    summary.set_margin_top(10)
    summary.append(Gtk.Label(label="Octal"))
    octal = Gtk.Entry(width_chars=5, max_width_chars=5, max_length=4, sensitive=editable,
                      input_purpose=Gtk.InputPurpose.DIGITS, tooltip_text="Type a value like 644 or 755 and press Enter")
    octal.add_css_class("monospace")
    summary.append(octal)
    symbolic = Gtk.Label()
    symbolic.add_css_class("monospace")
    summary.append(symbolic)
    grid.attach(summary, 0, 4, 5, 1)

    hint = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
    hint.add_css_class("caption")
    hint.add_css_class("dim-label")
    hint.set_margin_bottom(12)
    grid.attach(hint, 0, 5, 5, 1)

    card = Gtk.Box(hexpand=True)
    card.add_css_class("card")
    grid.set_hexpand(True)
    card.append(grid)
    group.add(card)

    def refresh():
        m = state["mode"]
        state["updating"] = True
        for cb, bit in checks:
            cb.set_active(bool(m & bit))
        state["updating"] = False
        for (lbl, shift), (_, _, r, w, x) in zip(sums, who):
            parts = [4 if m & r else 0, 2 if m & w else 0, 1 if m & x else 0]
            lbl.set_text(f"{parts[0]}+{parts[1]}+{parts[2]} = {sum(parts)}")
        code = f"{m & 0o7777:o}".rjust(3, "0")
        if not octal.has_focus():
            octal.set_text(code)
        octal.remove_css_class("error")
        symbolic.set_text(stat.filemode(stat.S_IFMT(mode) | m))
        name = f.get_basename() or "file"
        hint.set_text(f"Each digit adds Read 4 + Write 2 + Execute 1, for owner, group and others.\n"
                      f"Terminal equivalent:  chmod {code} {GLib.shell_quote(name)}")

    def write(new):
        try:
            os.chmod(f.get_path(), new)
        except OSError as e:
            util.show_error(window, "Cannot change permissions", str(e))
            refresh()
            return
        state["mode"] = new
        refresh()

    def toggled(*_):
        if state["updating"]:
            return
        new = state["mode"] & ~0o777
        for cb, bit in checks:
            if cb.get_active():
                new |= bit
        write(new)

    def octal_entered(entry):
        text = entry.get_text().strip()
        if not text or len(text) > 4 or any(ch not in "01234567" for ch in text):
            entry.add_css_class("error")
            return
        new = int(text, 8)
        if len(text) <= 3:
            new |= state["mode"] & 0o7000  # keep setuid/setgid/sticky unless given
        write(new)

    for cb, _ in checks:
        cb.connect("toggled", toggled)
    octal.connect("activate", octal_entered)
    focus = Gtk.EventControllerFocus()
    focus.connect("leave", lambda *_: refresh())
    octal.add_controller(focus)
    refresh()


# ---------------------------------------------------------------- connect to server

def connect_server(window, callback):
    """callback(gfile) after the user picks a server address."""
    dlg = Adw.AlertDialog.new("Connect to Server", None)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("connect", "Connect")
    dlg.set_response_appearance("connect", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("connect")
    dlg.set_close_response("cancel")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    entry = Gtk.Entry(placeholder_text="smb://server/share", activates_default=True, width_chars=34)
    box.append(entry)
    help_lbl = Gtk.Label(xalign=0, wrap=True)
    help_lbl.add_css_class("caption")
    help_lbl.add_css_class("dim-label")
    help_lbl.set_markup(
        "<b>Examples</b>\n"
        "Windows share:  <tt>smb://server/share</tt>\n"
        "SSH / SFTP:  <tt>sftp://user@host/path</tt>\n"
        "FTP:  <tt>ftp://host</tt>     WebDAV:  <tt>davs://host/path</tt>\n"
        "NFS:  <tt>nfs://host/export</tt>")
    box.append(help_lbl)
    recent = util.config().get("servers")
    save = Gtk.CheckButton(label="Add to sidebar", active=True)
    box.append(save)
    dlg.set_extra_child(box)

    def resp(d, r):
        if r != "connect":
            return
        text = entry.get_text().strip()
        if not text:
            return
        if "://" not in text:
            text = "smb://" + text.lstrip("\\/").replace("\\", "/")
        if save.get_active() and text not in recent:
            util.config().set("servers", recent + [text])
        callback(Gio.File.new_for_uri(text))

    dlg.connect("response", resp)
    dlg.present(window)


# ---------------------------------------------------------------- compress

def compress(window, fileops, files):
    files = [f for f in files if f is not None]
    if not files:
        return
    parent = files[0].get_parent()
    base = files[0].get_basename() if len(files) == 1 else (parent.get_basename() or "Archive")
    stem, _ = util.split_ext(base) if len(files) == 1 and not _is_dir(files[0]) else (base, "")

    dlg = Adw.AlertDialog.new("Compress", None)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("ok", "Create")
    dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("ok")
    dlg.set_close_response("cancel")
    box = Gtk.Box(spacing=6)
    entry = Gtk.Entry(text=stem, activates_default=True, hexpand=True)
    fmt = Gtk.DropDown.new_from_strings([s for _, s in archive.FORMATS])
    box.append(entry)
    box.append(fmt)
    dlg.set_extra_child(box)

    def resp(d, r):
        if r != "ok" or not entry.get_text().strip():
            return
        key, suffix = archive.FORMATS[fmt.get_selected()]
        out = util.unique_child(parent, entry.get_text().strip() + suffix)
        archive.compress(fileops, files, out, key, window)

    dlg.connect("response", resp)
    dlg.present(window)


def _is_dir(f):
    try:
        return f.query_file_type(Gio.FileQueryInfoFlags.NONE, None) == Gio.FileType.DIRECTORY
    except GLib.Error:
        return False


# ---------------------------------------------------------------- preferences

def show_preferences(window):
    cfg = util.config()
    dlg = Adw.PreferencesDialog()
    dlg.set_title("Preferences")

    # --- General
    page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
    dlg.add(page)

    g = Adw.PreferencesGroup(title="Browsing")
    page.add(g)
    g.add(_switch("Show hidden files", "show_hidden", subtitle="Ctrl+H"))
    g.add(_switch("Folders before files", "folders_first"))
    g.add(_switch("Open items with a single click", "single_click"))
    g.add(_switch("Show thumbnails for images and PDFs", "thumbnails"))
    g.add(_switch("Show preview pane", "show_preview", subtitle="Alt+P"))
    places = Adw.ComboRow(title="Quick Access",
                          subtitle="Sidebar panel, or a toolbar menu (F4)",
                          model=Gtk.StringList.new(["Side panel", "Menu button"]))
    places.set_selected(1 if cfg.get("places_mode") == "menu" else 0)
    places.connect("notify::selected",
                   lambda r, _: cfg.set("places_mode", "menu" if r.get_selected() == 1 else "panel"))
    g.add(places)

    g2 = Adw.PreferencesGroup(title="Startup")
    page.add(g2)
    g2.add(_switch("Restore tabs from the last session", "restore_session"))

    g3 = Adw.PreferencesGroup(title="Formats")
    page.add(g3)
    units = Adw.ComboRow(title="File size units", model=Gtk.StringList.new(["Decimal (kB, MB — 1000)", "Binary (KiB, MiB — 1024)"]))
    units.set_selected(1 if cfg.get("size_units") == "iec" else 0)
    units.connect("notify::selected", lambda r, _: cfg.set("size_units", "iec" if r.get_selected() == 1 else "si"))
    g3.add(units)
    datefmt = Adw.EntryRow(title="Date format (strftime)", text=cfg.get("date_format"))
    datefmt.set_show_apply_button(True)
    datefmt.connect("apply", lambda r: cfg.set("date_format", r.get_text() or "%Y-%m-%d %H:%M"))
    g3.add(datefmt)

    detected = util.detect_terminal()
    g4 = Adw.PreferencesGroup(
        title="Terminal",
        description="The terminal used by “Open in Terminal” (Ctrl+Alt+T, toolbar and right-click menu) "
                    "and by custom commands set to run in a terminal. Leave the command empty to use "
                    "the system default" + (f" (found: {detected})." if detected else
                                            " (none found; install one or set a command)."))
    page.add(g4)
    term = Adw.EntryRow(title="Custom terminal command (optional)", text=cfg.get("terminal"))
    term.set_show_apply_button(True)
    term.connect("apply", lambda r: cfg.set("terminal", r.get_text().strip()))
    test_btn = Gtk.Button(icon_name="utilities-terminal-symbolic", valign=Gtk.Align.CENTER,
                          tooltip_text="Open a terminal in your home folder to try it")
    test_btn.add_css_class("flat")

    def try_terminal(*_):
        if term.get_text().strip() != (cfg.get("terminal") or ""):
            cfg.set("terminal", term.get_text().strip())
        util.open_terminal(GLib.get_home_dir(), dlg.get_root())
    test_btn.connect("clicked", try_terminal)
    term.add_suffix(test_btn)
    g4.add(term)
    examples = Adw.ActionRow(
        title="Most terminals open in the right folder on their own. If yours does not, write {dir} where the folder path goes:",
        subtitle="kitty --directory {dir}     alacritty --working-directory {dir}     konsole --workdir {dir}")
    examples.set_subtitle_selectable(True)
    examples.set_use_markup(False)
    examples.set_subtitle_lines(0)
    examples.add_css_class("dim-label")
    g4.add(examples)

    g5 = Adw.PreferencesGroup(title="Templates",
                              description="Files in this folder are offered as a base when creating a new file "
                                          "(New ▸ New File, and New from Template). Subfolders are included.")
    page.add(g5)
    g5.add(_templates_row(dlg))

    _commands_page(dlg)

    # --- Markdown
    mpage = Adw.PreferencesPage(title="Header & Footer", icon_name="text-x-generic-symbolic")
    dlg.add(mpage)
    mg = Adw.PreferencesGroup(
        title="Folder header",
        description="A markdown file with one of these names (case-insensitive, hidden copies with a leading "
                    "dot count too) is rendered above the file list. Separate names with commas.")
    mpage.add(mg)
    mg.add(_switch("Show header", "show_header"))
    mg.add(_names_row("Header file names", "header_names"))
    fg = Adw.PreferencesGroup(title="Folder footer", description="Rendered below the file list.")
    mpage.add(fg)
    fg.add(_switch("Show footer", "show_footer"))
    fg.add(_names_row("Footer file names", "footer_names"))
    lg = Adw.PreferencesGroup(title="Links")
    mpage.add(lg)
    lg.add(_switch("Open markdown links in a side panel", "md_links_in_panel",
                   subtitle="Links to .md files in the header, footer or preview open in a document "
                            "panel inside Sietch instead of the default app"))
    cg2 = Adw.PreferencesGroup(title="Background",
                               description="Default uses a faint tint of the accent color. "
                                           "None makes the panel transparent.")
    mpage.add(cg2)
    cg2.add(_color_row("Header background", "header_bg"))
    cg2.add(_color_row("Footer background", "footer_bg"))
    hg = Adw.PreferencesGroup()
    mpage.add(hg)
    height = Adw.SpinRow.new_with_range(80, 2000, 20)
    height.set_title("Maximum panel height (pixels)")
    height.set_subtitle("Longer documents scroll inside the panel")
    height.set_value(cfg.get("md_max_height"))
    height.connect("notify::value", lambda r, _: cfg.set("md_max_height", int(r.get_value())))
    hg.add(height)

    # --- Columns
    cpage = Adw.PreferencesPage(title="Columns", icon_name="view-list-symbolic")
    dlg.add(cpage)
    cg = Adw.PreferencesGroup(title="Visible columns in Details view",
                              description="Tip: drag column headers to reorder them; click to sort.")
    cpage.add(cg)
    from .folderview import COLUMNS
    for cid, title in COLUMNS:
        if cid in ("name", "location"):
            continue
        r = Adw.SwitchRow(title=title, active=cfg.column_visible(cid))
        r.connect("notify::active", lambda row, _, c=cid: cfg.set_column_visible(c, row.get_active()))
        cg.add(r)

    dlg.present(window)


def _templates_row(dlg):
    cfg = util.config()
    row = Adw.ActionRow(title="Templates folder")
    row.set_subtitle_selectable(True)

    def refresh():
        path = commands.templates_dir()
        n = len(commands.template_files())
        status = f"{n} template{'s' if n != 1 else ''}" if os.path.isdir(path) else "folder does not exist yet"
        row.set_subtitle(f"{path}  ·  {status}" + ("" if cfg.get("templates_dir") else "  (default)"))

    def choose(*_):
        fd = Gtk.FileDialog(title="Choose Templates Folder")
        current = commands.templates_dir()
        if os.path.isdir(current):
            fd.set_initial_folder(Gio.File.new_for_path(current))

        def done(d, res):
            try:
                folder = d.select_folder_finish(res)
            except GLib.Error:
                return
            if folder and folder.get_path():
                cfg.set("templates_dir", folder.get_path())
                refresh()
        fd.select_folder(dlg.get_root(), None, done)

    def reset(*_):
        cfg.set("templates_dir", "")
        refresh()

    def open_folder(*_):
        path = commands.templates_dir()
        os.makedirs(path, exist_ok=True)
        refresh()
        app = util.app()
        win = app.get_active_window()
        if win is not None and hasattr(win, "add_tab"):
            win.add_tab(Gio.File.new_for_path(path))
            dlg.close()

    for icon, tip, cb in (("folder-open-symbolic", "Choose folder…", choose),
                          ("edit-undo-symbolic", "Use the default (~/Templates)", reset),
                          ("tab-new-symbolic", "Open the templates folder in a new tab", open_folder)):
        b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER)
        b.add_css_class("flat")
        b.connect("clicked", cb)
        row.add_suffix(b)
    refresh()
    return row


# ---------------------------------------------------------------- custom commands

def _commands_page(dlg):
    cfg = util.config()
    page = Adw.PreferencesPage(title="Commands", icon_name="utilities-terminal-symbolic")
    dlg.add(page)
    group = Adw.PreferencesGroup(
        title="Context menu commands",
        description="Your own commands for the right-click menu, run on the selected files.")
    add_btn = Gtk.Button(valign=Gtk.Align.CENTER)
    add_btn.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add"))
    add_btn.add_css_class("flat")
    group.set_header_suffix(add_btn)
    page.add(group)

    help_group = Adw.PreferencesGroup(title="Placeholders")
    page.add(help_group)
    for key, text in (("%f", "each selected path (runs once per item)"),
                      ("%F", "all selected paths (runs once)"),
                      ("%n / %N", "name of each item / all names"),
                      ("%d", "the current folder"),
                      ("", "With no placeholder the selected paths are added at the end. File names with "
                           "spaces are safe: each path is passed as its own argument, without a shell. "
                           "For pipes, use  sh -c '… \"$@\" | …' _ %F")):
        r = Adw.ActionRow(title=key or text, subtitle=text if key else "")
        r.set_use_markup(False)
        r.set_title_lines(0)
        r.set_subtitle_lines(0)
        help_group.add(r)

    rows = []

    def rebuild():
        for r in rows:
            group.remove(r)
        rows.clear()
        cmds = cfg.get("custom_commands") or []
        if not cmds:
            r = Adw.ActionRow(title="No commands yet", subtitle="Click Add to create one")
            group.add(r)
            rows.append(r)
        for idx, cmd in enumerate(cmds):
            r = Adw.ActionRow(title=cmd.get("name") or "(unnamed)", subtitle=cmd.get("command", ""),
                              activatable=True)
            r.set_use_markup(False)
            r.set_subtitle_lines(1)
            r.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            r.connect("activated", lambda _r, i=idx: edit(i))
            group.add(r)
            rows.append(r)

    def save_list(cmds):
        cfg.set("custom_commands", cmds)
        rebuild()

    def edit(index):
        cmds = list(cfg.get("custom_commands") or [])
        cmd = dict(cmds[index]) if index is not None else {
            "name": "", "command": "", "types": "both", "selection": "any",
            "extensions": "", "output": "silent", "background": False}
        dlg.push_subpage(_command_editor(dlg, cmd, index, cmds, save_list))

    add_btn.connect("clicked", lambda *_: edit(None))
    rebuild()


def _command_editor(dlg, cmd, index, cmds, save_list):
    nav = Adw.NavigationPage(title="Edit Command" if index is not None else "New Command")
    tv = Adw.ToolbarView()
    header = Adw.HeaderBar()
    save = Gtk.Button(label="Save")
    save.add_css_class("suggested-action")
    header.pack_end(save)
    tv.add_top_bar(header)
    page = Adw.PreferencesPage()
    tv.set_content(page)
    nav.set_child(tv)

    g = Adw.PreferencesGroup()
    page.add(g)
    name = Adw.EntryRow(title="Name in the menu", text=cmd.get("name", ""))
    command = Adw.EntryRow(title="Command  (e.g.  gimp %F  or  convert %f -resize 50% %f.small.jpg)",
                           text=cmd.get("command", ""))
    command.add_css_class("monospace")
    g.add(name)
    g.add(command)

    def combo(title, options, current):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([label for _, label in options]))
        keys = [k for k, _ in options]
        row.set_selected(keys.index(current) if current in keys else 0)
        row._keys = keys
        return row

    g2 = Adw.PreferencesGroup(title="When to show it")
    page.add(g2)
    types = combo("Applies to", commands.TYPE_LABELS, cmd.get("types", "both"))
    selection = combo("Selection", commands.SELECTION_LABELS, cmd.get("selection", "any"))
    exts = Adw.EntryRow(title="Only these extensions (optional, e.g. jpg, png)", text=cmd.get("extensions", ""))
    background = Adw.SwitchRow(title="Also offer on the folder background",
                               subtitle="Runs on the current folder when you right-click empty space",
                               active=bool(cmd.get("background")))
    for w in (types, selection, exts, background):
        g2.add(w)

    g3 = Adw.PreferencesGroup(title="How to run it")
    page.add(g3)
    output = combo("Output", commands.OUTPUT_LABELS, cmd.get("output", "silent"))
    output.set_subtitle("Silent only shows something if the command fails")
    g3.add(output)

    error = Gtk.Label(xalign=0, wrap=True)
    error.add_css_class("error")
    g3.add(error)

    if index is not None:
        g4 = Adw.PreferencesGroup()
        page.add(g4)
        delete = Gtk.Button(label="Delete Command", halign=Gtk.Align.CENTER)
        delete.add_css_class("destructive-action")
        delete.add_css_class("pill")
        g4.add(delete)

        def do_delete(*_):
            del cmds[index]
            save_list(cmds)
            dlg.pop_subpage()
        delete.connect("clicked", do_delete)

    def do_save(*_):
        n = name.get_text().strip()
        c = command.get_text().strip()
        if not n or not c:
            error.set_text("Both a name and a command are required.")
            return
        try:
            import shlex
            shlex.split(c)
        except ValueError as e:
            error.set_text(f"Command has unbalanced quotes: {e}")
            return
        new = {"name": n, "command": c, "types": types._keys[types.get_selected()],
               "selection": selection._keys[selection.get_selected()],
               "extensions": exts.get_text().strip(), "output": output._keys[output.get_selected()],
               "background": background.get_active()}
        if index is None:
            cmds.append(new)
        else:
            cmds[index] = new
        save_list(cmds)
        dlg.pop_subpage()

    save.connect("clicked", do_save)
    return nav


def _switch(title, key, subtitle=None):
    cfg = util.config()
    row = Adw.SwitchRow(title=title, active=bool(cfg.get(key)))
    if subtitle:
        row.set_subtitle(subtitle)
    row.connect("notify::active", lambda r, _: cfg.set(key, r.get_active()))
    return row


def _color_row(title, key):
    """Combo (Default / None / Custom) plus a color button that is active for Custom."""
    from gi.repository import Gdk
    cfg = util.config()
    choices = ["Default", "None (transparent)", "Custom"]
    row = Adw.ComboRow(title=title, model=Gtk.StringList.new(choices))
    dialog = Gtk.ColorDialog(title=title, with_alpha=True)
    button = Gtk.ColorDialogButton(dialog=dialog, valign=Gtk.Align.CENTER)
    row.add_suffix(button)

    current = (cfg.get(key) or "default").strip()
    rgba = Gdk.RGBA()
    if current not in ("default", "none") and rgba.parse(current):
        row.set_selected(2)
        button.set_rgba(rgba)
    else:
        rgba.parse("rgba(53,132,228,0.12)")
        button.set_rgba(rgba)
        row.set_selected(1 if current == "none" else 0)
    button.set_sensitive(row.get_selected() == 2)

    def store(*_):
        sel = row.get_selected()
        button.set_sensitive(sel == 2)
        if sel == 0:
            cfg.set(key, "default")
        elif sel == 1:
            cfg.set(key, "none")
        else:
            cfg.set(key, button.get_rgba().to_string())

    row.connect("notify::selected", store)
    button.connect("notify::rgba", lambda *_: row.get_selected() == 2 and store())
    return row


def _names_row(title, key):
    cfg = util.config()
    row = Adw.EntryRow(title=title, text=", ".join(cfg.get(key)))
    row.set_show_apply_button(True)

    def apply(r):
        names = [n.strip() for n in r.get_text().split(",") if n.strip()]
        cfg.set(key, names)
    row.connect("apply", apply)
    return row

"""Preview pane: images, PDFs (with page navigation), text, markdown, folders."""

import threading

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from . import thumbnails, util
from .markdown import MarkdownView

TEXT_LIMIT = 256 * 1024
ATTRS = "standard::*,time::modified,unix::mode,owner::user"


class PreviewPane(Gtk.Box):
    def __init__(self, on_link):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("preview-pane")
        self.on_link = on_link
        self.gfile = None
        self.token = 0
        self.pdf_page = 0
        self.pdf_pages = 0

        self.stack = Gtk.Stack(vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.append(self.stack)

        # empty
        empty = Gtk.Label(label="Select a file to preview", vexpand=True)
        empty.add_css_class("dim-label")
        self.stack.add_named(empty, "empty")

        # image / pdf
        img_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.picture = Gtk.Picture(vexpand=True, can_shrink=True)
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_margin_top(12)
        self.picture.set_margin_start(12)
        self.picture.set_margin_end(12)
        img_box.append(self.picture)
        self.pdf_nav = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        prev_btn = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous page")
        prev_btn.add_css_class("flat")
        prev_btn.connect("clicked", lambda *_: self._pdf_goto(self.pdf_page - 1))
        next_btn = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next page")
        next_btn.add_css_class("flat")
        next_btn.connect("clicked", lambda *_: self._pdf_goto(self.pdf_page + 1))
        self.pdf_label = Gtk.Label()
        self.pdf_nav.append(prev_btn)
        self.pdf_nav.append(self.pdf_label)
        self.pdf_nav.append(next_btn)
        img_box.append(self.pdf_nav)
        self.stack.add_named(img_box, "image")

        # text
        self.text = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                 wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.text.set_left_margin(10)
        self.text.set_right_margin(10)
        self.text.set_top_margin(10)
        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.set_child(self.text)
        self.stack.add_named(sw, "text")

        # markdown
        self.md = MarkdownView(on_link=on_link)
        self.md.set_margin_top(12)
        self.md.set_margin_start(12)
        self.md.set_margin_end(12)
        self.md.set_margin_bottom(12)
        sw2 = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw2.set_child(self.md)
        self.stack.add_named(sw2, "markdown")

        # icon
        self.icon = Gtk.Image(pixel_size=128, vexpand=True)
        self.stack.add_named(self.icon, "icon")

        # details
        self.details = Gtk.Grid(column_spacing=12, row_spacing=4)
        self.details.set_margin_top(10)
        self.details.set_margin_bottom(12)
        self.details.set_margin_start(12)
        self.details.set_margin_end(12)
        self.append(Gtk.Separator())
        # scrolls instead of forcing a minimum window height (wrapping labels measure very tall)
        details_sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        propagate_natural_height=True, max_content_height=240)
        details_sw.set_child(self.details)
        self.append(details_sw)

    def clear(self):
        self.token += 1
        self.gfile = None
        self.stack.set_visible_child_name("empty")
        self._set_details([])

    def show_file(self, gfile, info=None):
        if gfile is None:
            self.clear()
            return
        if self.gfile is not None and gfile.equal(self.gfile):
            return
        self.gfile = gfile
        self.token += 1
        token = self.token
        if info is None or not info.has_attribute("standard::content-type"):
            try:
                info = gfile.query_info(ATTRS, Gio.FileQueryInfoFlags.NONE, None)
            except GLib.Error:
                self.clear()
                return
        ct = info.get_content_type() or ""
        rows = [("Name", info.get_display_name()),
                ("Type", util.content_description(info))]
        if not util.is_dir(info):
            rows.append(("Size", util.format_size(info.get_size())))
        rows.append(("Modified", util.format_dt(info.get_modification_date_time())))
        self._set_details(rows)
        path = gfile.get_path()

        if util.is_dir(info):
            self.icon.set_from_gicon(info.get_icon())
            self.stack.set_visible_child_name("icon")
            self._count_children(gfile, token)
        elif ct.startswith("image/"):
            self.stack.set_visible_child_name("image")
            self.pdf_nav.set_visible(False)
            self.picture.set_paintable(None)
            self._load_image(gfile, token, rows)
        elif ct == "application/pdf" and path and (thumbnails.HAVE_POPPLER or thumbnails.HAVE_PDFTOPPM):
            self.stack.set_visible_child_name("image")
            self.pdf_nav.set_visible(True)
            self.picture.set_paintable(None)
            self.pdf_page = 0
            self.pdf_pages = 0
            self.pdf_label.set_text("…")
            self._load_pdf(path, 0, token, rows)
        elif ct == "application/pdf":
            self.icon.set_from_gicon(info.get_icon())
            self.stack.set_visible_child_name("icon")
            self._add_detail("Preview", "Install gir1.2-poppler-0.18 or poppler-utils")
        elif (ct in ("text/markdown", "text/x-markdown") or info.get_name().lower().endswith(".md")) \
                and info.get_size() < TEXT_LIMIT:
            self._load_text(gfile, token, markdown=True)
        elif util.is_textual(ct) and info.get_size() < 50 * 1024 * 1024:
            self._load_text(gfile, token)
        else:
            self.icon.set_from_gicon(info.get_icon())
            self.stack.set_visible_child_name("icon")

    # -- loaders
    def _load_image(self, gfile, token, rows):
        def work():
            try:
                pb, w, h = thumbnails.load_scaled(gfile, 1600, 1600)
            except GLib.Error:
                pb, w, h = None, 0, 0
            GLib.idle_add(done, pb, w, h)

        def done(pb, w, h):
            if token != self.token:
                return False
            if pb is None:
                self.stack.set_visible_child_name("icon")
                self.icon.set_from_icon_name("image-missing")
                return False
            self.picture.set_paintable(Gdk.Texture.new_for_pixbuf(pb))
            if w and h:
                self._add_detail("Dimensions", f"{w} × {h}")
            return False

        threading.Thread(target=work, daemon=True).start()

    def _load_pdf(self, path, page, token, rows=None):
        def work():
            try:
                count = self.pdf_pages or thumbnails.pdf_page_count(path)
                pb = thumbnails.render_pdf_page(path, page, 1400)
            except Exception:
                count, pb = 0, None
            GLib.idle_add(done, pb, count)

        def done(pb, count):
            if token != self.token:
                return False
            first = self.pdf_pages == 0
            self.pdf_pages = count
            self.pdf_page = page
            self.pdf_label.set_text(f"Page {page + 1} of {count or '?'}")
            if pb is not None:
                self.picture.set_paintable(Gdk.Texture.new_for_pixbuf(pb))
            if first and count:
                self._add_detail("Pages", str(count))
            return False

        self._pdf_path = path
        threading.Thread(target=work, daemon=True).start()

    def _pdf_goto(self, page):
        if not self.pdf_pages or page < 0 or page >= self.pdf_pages:
            return
        self._load_pdf(self._pdf_path, page, self.token)

    def _load_text(self, gfile, token, markdown=False):
        def done(f, res):
            if token != self.token:
                return
            try:
                ok, data, _ = f.load_contents_finish(res)
            except GLib.Error:
                self.stack.set_visible_child_name("empty")
                return
            raw = bytes(data[:TEXT_LIMIT])
            if b"\0" in raw[:4096]:
                self.icon.set_from_icon_name("text-x-generic")
                self.stack.set_visible_child_name("icon")
                return
            text = raw.decode("utf-8", "replace")
            if markdown:
                self.md.set_markdown(text, gfile.get_parent())
                self.stack.set_visible_child_name("markdown")
            else:
                if len(data) > TEXT_LIMIT:
                    text += "\n\n… (truncated)"
                self.text.get_buffer().set_text(text)
                self.stack.set_visible_child_name("text")

        gfile.load_contents_async(None, done)

    def _count_children(self, gfile, token):
        def work():
            n = 0
            try:
                for _ in gfile.enumerate_children("standard::name", Gio.FileQueryInfoFlags.NONE, None):
                    n += 1
            except GLib.Error:
                n = None
            GLib.idle_add(done, n)

        def done(n):
            if token == self.token and n is not None:
                self._add_detail("Contains", f"{n} item{'s' if n != 1 else ''}")
            return False

        threading.Thread(target=work, daemon=True).start()

    # -- details grid
    def _set_details(self, rows):
        child = self.details.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.details.remove(child)
            child = nxt
        self._detail_row = 0
        for k, v in rows:
            self._add_detail(k, v)

    def _add_detail(self, key, value):
        k = Gtk.Label(label=key, xalign=1, valign=Gtk.Align.START)
        k.add_css_class("dim-label")
        v = Gtk.Label(label=value or "", xalign=0, selectable=True, wrap=True, hexpand=True)
        v.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.details.attach(k, 0, self._detail_row, 1, 1)
        self.details.attach(v, 1, self._detail_row, 1, 1)
        self._detail_row += 1

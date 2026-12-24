"""Document panel: a side panel that shows a markdown file inside Sietch, with
back/forward history, so help files and folder docs can be read next to the files."""

from gi.repository import Gio, GLib, Gtk, Pango

from . import util
from .markdown import MarkdownView, is_markdown_name

TEXT_LIMIT = 512 * 1024


class DocPanel(Gtk.Box):
    """on_link(target) handles links the panel does not open itself (web links,
    folders, other files). on_close() is called when the close button is pressed."""

    def __init__(self, on_link, on_close):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("doc-panel")
        self.on_link = on_link
        self.on_close = on_close
        self.history = []   # [(Gio.File, fragment)]
        self.index = -1
        self.token = 0

        bar = Gtk.Box(spacing=2)
        bar.add_css_class("doc-bar")
        self.back_btn = self._button("go-previous-symbolic", "Back", lambda *_: self.go(-1))
        self.fwd_btn = self._button("go-next-symbolic", "Forward", lambda *_: self.go(1))
        bar.append(self.back_btn)
        bar.append(self.fwd_btn)
        self.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.title.add_css_class("heading")
        self.title.set_margin_start(6)
        bar.append(self.title)
        bar.append(self._button("document-open-symbolic", "Open with default app",
                                lambda *_: self.current() and util.launch_default(self.current(), self.get_root())))
        bar.append(self._button("window-close-symbolic", "Close document panel", lambda *_: self.on_close()))
        self.append(bar)
        self.append(Gtk.Separator())

        self.md = MarkdownView(on_link=self._on_link)
        self.md.set_valign(Gtk.Align.START)  # natural height; do not stretch blocks apart
        self.md.set_margin_top(12)
        self.md.set_margin_start(16)
        self.md.set_margin_end(16)
        self.md.set_margin_bottom(16)
        self.sw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.sw.set_child(self.md)
        self.append(self.sw)
        self._update_buttons()

    def _button(self, icon, tip, cb):
        b = Gtk.Button(icon_name=icon, tooltip_text=tip)
        b.add_css_class("flat")
        b.connect("clicked", cb)
        return b

    # -- navigation
    def current(self):
        return self.history[self.index][0] if 0 <= self.index < len(self.history) else None

    def open(self, gfile, fragment=None):
        """Show gfile, adding it to the history (a link to the same file only scrolls)."""
        cur = self.current()
        if cur is not None and cur.equal(gfile):
            if fragment:
                self.md.scroll_to_anchor(fragment)
            return
        del self.history[self.index + 1:]
        self.history.append((gfile, fragment))
        self.index = len(self.history) - 1
        self._load(gfile, fragment)

    def go(self, delta):
        i = self.index + delta
        if 0 <= i < len(self.history):
            self.index = i
            self._load(*self.history[i])

    def _update_buttons(self):
        self.back_btn.set_sensitive(self.index > 0)
        self.fwd_btn.set_sensitive(self.index < len(self.history) - 1)

    def _load(self, gfile, fragment):
        self.token += 1
        token = self.token
        self._update_buttons()
        self.title.set_text(gfile.get_basename() or util.display_path(gfile))
        self.title.set_tooltip_text(util.display_path(gfile))

        def done(f, res):
            if token != self.token:
                return
            try:
                ok, data, _ = f.load_contents_finish(res)
                text = bytes(data[:TEXT_LIMIT]).decode("utf-8", "replace")
            except GLib.Error as e:
                text = f"**Could not open this document.**\n\n{e.message}"
            self.md.set_markdown(text, gfile.get_parent())
            self.sw.get_vadjustment().set_value(0)
            if fragment:
                # wait for the new widgets to be allocated before scrolling
                GLib.timeout_add(60, lambda: token == self.token and self.md.scroll_to_anchor(fragment) and False)

        gfile.load_contents_async(None, done)

    # -- links
    def _on_link(self, target):
        if isinstance(target, Gio.File) and is_markdown_name(target.get_basename()):
            try:
                ftype = target.query_file_type(Gio.FileQueryInfoFlags.NONE, None)
            except GLib.Error:
                ftype = Gio.FileType.UNKNOWN
            if ftype == Gio.FileType.REGULAR:
                self.open(target, MarkdownView.last_fragment)
                return
        self.on_link(target)

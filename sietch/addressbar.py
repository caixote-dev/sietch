"""Windows-style address bar: clickable breadcrumbs that turn into an editable
path entry on click (or Ctrl+L)."""

from gi.repository import Gio, GLib, GObject, Gtk

from . import util


class AddressBar(Gtk.Stack):
    __gsignals__ = {
        "navigate": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "navigate-tab": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(self):
        super().__init__(hexpand=True, transition_type=Gtk.StackTransitionType.NONE)
        self.add_css_class("sietch-address")
        self.location = None

        # breadcrumbs
        frame = Gtk.Box()
        frame.add_css_class("crumb-frame")
        self.crumb_scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER,
                                               hscrollbar_policy=Gtk.PolicyType.EXTERNAL, hexpand=True)
        self.crumbs = Gtk.Box(spacing=0)
        self.crumb_scroll.set_child(self.crumbs)
        frame.append(self.crumb_scroll)
        filler = Gtk.Box(hexpand=False, width_request=40)
        frame.append(filler)
        click = Gtk.GestureClick()
        click.connect("released", self._on_frame_click)
        frame.add_controller(click)
        self.add_named(frame, "crumbs")

        # entry
        self.entry = Gtk.Entry(hexpand=True, placeholder_text="Type a path or address (smb://, sftp://, …)")
        self.entry.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "folder-symbolic")
        self.entry.connect("activate", self._on_entry_activate)
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_entry_key)
        self.entry.add_controller(key)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: GLib.timeout_add(150, self._leave_edit))
        self.entry.add_controller(focus)
        self.add_named(self.entry, "entry")
        self.set_visible_child_name("crumbs")

    def set_location(self, gfile):
        self.location = gfile
        self._rebuild()
        if self.get_visible_child_name() == "entry" and not self.entry.has_focus():
            self.set_visible_child_name("crumbs")

    def edit(self):
        self.entry.set_text(util.display_path(self.location) if self.location else "")
        self.set_visible_child_name("entry")
        self.entry.grab_focus()
        self.entry.select_region(0, -1)

    def _leave_edit(self):
        if self.get_visible_child_name() == "entry" and not self.entry.has_focus():
            self.set_visible_child_name("crumbs")
        return False

    def _on_frame_click(self, gesture, n, x, y):
        frame = gesture.get_widget()
        picked = frame.pick(x, y, Gtk.PickFlags.DEFAULT)
        while picked is not None and picked is not frame:
            if isinstance(picked, Gtk.Button):
                return
            picked = picked.get_parent()
        self.edit()

    def _on_entry_activate(self, entry):
        target = util.parse_location(entry.get_text(), self.location)
        if target is None:
            return
        self.set_visible_child_name("crumbs")
        self.emit("navigate", target)

    def _on_entry_key(self, ctrl, keyval, keycode, state):
        from gi.repository import Gdk
        if keyval == Gdk.KEY_Escape:
            self.set_visible_child_name("crumbs")
            root = self.get_root()
            if root and hasattr(root, "focus_current_view"):
                root.focus_current_view()
            return True
        if keyval == Gdk.KEY_Tab:
            self._complete()
            return True
        return False

    def _complete(self):
        """Simple Tab-completion for local paths."""
        text = self.entry.get_text()
        target = util.parse_location(text, self.location)
        if target is None:
            return
        if text.endswith("/"):
            parent, prefix = target, ""
        else:
            parent, prefix = target.get_parent(), target.get_basename() or ""
        if parent is None:
            return
        try:
            names = [i.get_name() for i in parent.enumerate_children("standard::name,standard::type",
                                                                     Gio.FileQueryInfoFlags.NONE, None)
                     if i.get_file_type() == Gio.FileType.DIRECTORY and i.get_name().startswith(prefix)]
        except GLib.Error:
            return
        if not names:
            return
        common = names[0]
        for n in names[1:]:
            while not n.startswith(common):
                common = common[:-1]
        completed = parent.get_child(common)
        new = util.display_path(completed) + ("/" if len(names) == 1 else "")
        self.entry.set_text(new)
        self.entry.set_position(-1)

    # -- breadcrumbs
    def _rebuild(self):
        child = self.crumbs.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.crumbs.remove(child)
            child = nxt
        if self.location is None:
            return
        chain = []
        f = self.location
        home = Gio.File.new_for_path(GLib.get_home_dir())
        while f is not None:
            chain.append(f)
            if f.equal(home):
                break
            f = f.get_parent()
        chain.reverse()
        for i, f in enumerate(chain):
            if i > 0:
                sep = Gtk.Image.new_from_icon_name("go-next-symbolic")
                sep.add_css_class("dim-label")
                sep.set_pixel_size(12)
                self.crumbs.append(sep)
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("crumb")
            box = Gtk.Box(spacing=6)
            label = self._crumb_label(f, home, i == 0)
            icon = self._crumb_icon(f, home) if i == 0 else None
            if icon:
                box.append(Gtk.Image.new_from_icon_name(icon))
            if label:
                box.append(Gtk.Label(label=label))
            btn.set_child(box)
            btn.set_tooltip_text(util.display_path(f))
            btn.connect("clicked", lambda b, target=f: self.emit("navigate", target))
            middle = Gtk.GestureClick(button=2)
            middle.connect("pressed", lambda g, n, x, y, target=f: self.emit("navigate-tab", target))
            btn.add_controller(middle)
            self.crumbs.append(btn)
        GLib.idle_add(self._scroll_end)

    def _scroll_end(self):
        adj = self.crumb_scroll.get_hadjustment()
        adj.set_value(adj.get_upper())
        return False

    @staticmethod
    def _crumb_icon(f, home):
        uri = f.get_uri()
        if f.equal(home):
            return "user-home-symbolic"
        if uri == "file:///":
            return "drive-harddisk-symbolic"
        if uri.startswith("trash:"):
            return "user-trash-symbolic"
        if uri.startswith("network:"):
            return "network-workgroup-symbolic"
        if uri.startswith("recent:"):
            return "document-open-recent-symbolic"
        if f.get_path() is None:
            return "folder-remote-symbolic"
        return None

    @staticmethod
    def _crumb_label(f, home, is_root):
        uri = f.get_uri()
        if f.equal(home):
            return "Home"
        if uri == "file:///":
            return "File System"
        if is_root:
            if uri.startswith("trash:"):
                return "Trash"
            if uri.startswith("network:"):
                return "Network"
            if uri.startswith("recent:"):
                return "Recent"
            try:
                parsed = GLib.Uri.parse(uri, GLib.UriFlags.NONE)
                return parsed.get_host() or uri
            except GLib.Error:
                return uri
        return f.get_basename() or uri

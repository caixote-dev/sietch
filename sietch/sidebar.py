"""Left sidebar: common destinations, devices, network, and a folder tree."""

import os

from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

from . import util

TREE_ATTRS = ("standard::name,standard::display-name,standard::type,standard::icon,"
              "standard::symbolic-icon,standard::is-hidden,standard::is-backup")


class PlaceRow(Gtk.ListBoxRow):
    def __init__(self, label, icon, location=None, action=None, eject=None, removable=None, tooltip=None):
        super().__init__()
        self.location = location      # Gio.File
        self.action = action          # callable for non-location rows
        self.removable = removable    # ("pinned"|"server", uri)
        self.eject_cb = eject
        box = Gtk.Box(spacing=10)
        box.set_margin_start(8)
        box.set_margin_end(4)
        box.set_margin_top(5)
        box.set_margin_bottom(5)
        img = Gtk.Image.new_from_gicon(icon) if isinstance(icon, Gio.Icon) else Gtk.Image.new_from_icon_name(icon)
        box.append(img)
        lbl = Gtk.Label(label=label, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        box.append(lbl)
        if eject is not None:
            btn = Gtk.Button(icon_name="media-eject-symbolic", tooltip_text="Eject / Unmount")
            btn.add_css_class("flat")
            btn.add_css_class("circular")
            btn.connect("clicked", lambda *_: eject())
            box.append(btn)
        self.set_child(box)
        self.set_tooltip_text(tooltip or (util.display_path(location) if location else label))


class SectionHeader(Gtk.ListBoxRow):
    def __init__(self, title):
        super().__init__(activatable=False, selectable=False)
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.add_css_class("caption-heading")
        lbl.add_css_class("dim-label")
        lbl.set_margin_start(10)
        lbl.set_margin_top(10)
        lbl.set_margin_bottom(2)
        self.set_child(lbl)


class Sidebar(Gtk.Box):
    __gsignals__ = {
        # location, where ("here" | "tab" | "window")
        "open-location": (GObject.SignalFlags.RUN_FIRST, None, (object, str)),
    }

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self.cfg = util.config()
        self.add_css_class("sietch-sidebar")

        self.paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.paned.set_wide_handle(True)
        self.append(self.paned)

        # places
        self.places = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.places.add_css_class("navigation-sidebar")
        self.places.connect("row-activated", self._on_row_activated)
        click = Gtk.GestureClick(button=0)
        click.connect("pressed", self._on_places_click)
        self.places.add_controller(click)
        from .folderview import make_drop_target

        def places_action(t, x, y):  # dropping on Trash moves the files there
            row = self._row_at(y)
            if row is not None and row.location is not None and row.location.get_uri().startswith("trash:"):
                return Gdk.DragAction.MOVE
            return None
        drop = make_drop_target(places_action)
        drop.connect("drop", self._on_places_drop)
        self.places.add_controller(drop)
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        sw.set_child(self.places)
        self.places_sw = sw
        self.paned.set_start_child(sw)
        self.paned.set_resize_start_child(True)
        # the same list can live in a popover instead (Quick Access as a menu)
        self.menu_popover = Gtk.Popover(has_arrow=True)
        self.menu_popover.add_css_class("menu")
        self.connect("open-location", lambda *_: self.menu_popover.popdown())

        # tree
        self.tree = FolderTree(self)
        self.paned.set_end_child(self.tree)
        self.paned.set_position(self.cfg.get("tree_position") or 330)
        self.paned.connect("notify::position",
                           lambda p, _: p.get_start_child() is not None and
                           self.cfg.set("tree_position", p.get_position(), notify=False))

        self.monitor = Gio.VolumeMonitor.get()
        for sig in ("volume-added", "volume-removed", "volume-changed", "mount-added",
                    "mount-removed", "mount-changed", "drive-connected", "drive-disconnected"):
            self.monitor.connect(sig, lambda *a: self._schedule_rebuild())
        self._rebuild_id = 0
        self._cfg_handler = self.cfg.connect("changed", self._on_cfg_changed)
        self.connect("destroy", lambda *_: self.cfg.disconnect(self._cfg_handler))
        self.rebuild()
        self.apply_places_mode()

    def apply_places_mode(self):
        """Show Quick Access as the top half of the sidebar, or inside a toolbar popover."""
        menu = self.cfg.get("places_mode") == "menu"
        sw = self.places_sw
        if menu and self.menu_popover.get_child() is not sw:
            self.paned.set_start_child(None)
            sw.set_vexpand(False)
            sw.set_propagate_natural_height(True)
            sw.set_max_content_height(560)
            sw.set_size_request(270, -1)
            self.menu_popover.set_child(sw)
        elif not menu and self.paned.get_start_child() is not sw:
            self.menu_popover.popdown()
            self.menu_popover.set_child(None)
            sw.set_vexpand(True)
            sw.set_propagate_natural_height(False)
            sw.set_size_request(-1, -1)
            self.paned.set_start_child(sw)
            self.paned.set_position(self.cfg.get("tree_position") or 330)

    def _on_cfg_changed(self, cfg, key):
        if key in ("pinned", "servers"):
            self._schedule_rebuild()
        elif key == "places_mode":
            self.apply_places_mode()
        elif key == "show_hidden":
            self.tree.refilter()

    def _schedule_rebuild(self):
        if not self._rebuild_id:
            self._rebuild_id = GLib.timeout_add(150, self._do_rebuild)

    def _do_rebuild(self):
        self._rebuild_id = 0
        self.rebuild()
        return False

    # ------------------------------------------------------------ rows
    def rebuild(self):
        lb = self.places
        child = lb.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            lb.remove(child)
            child = nxt

        home = GLib.get_home_dir()
        lb.append(SectionHeader("Quick Access"))
        lb.append(PlaceRow("Home", "user-home-symbolic", Gio.File.new_for_path(home)))
        specials = [
            (GLib.UserDirectory.DIRECTORY_DESKTOP, "Desktop", "user-desktop-symbolic"),
            (GLib.UserDirectory.DIRECTORY_DOCUMENTS, "Documents", "folder-documents-symbolic"),
            (GLib.UserDirectory.DIRECTORY_DOWNLOAD, "Downloads", "folder-download-symbolic"),
            (GLib.UserDirectory.DIRECTORY_MUSIC, "Music", "folder-music-symbolic"),
            (GLib.UserDirectory.DIRECTORY_PICTURES, "Pictures", "folder-pictures-symbolic"),
            (GLib.UserDirectory.DIRECTORY_VIDEOS, "Videos", "folder-videos-symbolic"),
        ]
        for kind, label, icon in specials:
            path = util.special_dir(kind)
            if path:
                lb.append(PlaceRow(os.path.basename(path) or label, icon, Gio.File.new_for_path(path)))
        for uri in self.cfg.get("pinned"):
            f = Gio.File.new_for_uri(uri)
            name = f.get_basename() or uri
            lb.append(PlaceRow(name, "folder-symbolic", f, removable=("pinned", uri)))
        lb.append(PlaceRow("Recent", "document-open-recent-symbolic", Gio.File.new_for_uri("recent:///")))
        lb.append(PlaceRow("Trash", "user-trash-symbolic", Gio.File.new_for_uri("trash:///")))

        lb.append(SectionHeader("This Computer"))
        lb.append(PlaceRow("File System", "drive-harddisk-symbolic", Gio.File.new_for_path("/")))
        self._add_devices(lb)

        lb.append(SectionHeader("Network"))
        lb.append(PlaceRow("Browse Network", "network-workgroup-symbolic", Gio.File.new_for_uri("network:///")))
        for uri in self.cfg.get("servers"):
            f = Gio.File.new_for_uri(uri)
            lb.append(PlaceRow(_server_label(uri), "folder-remote-symbolic", f, removable=("server", uri),
                               tooltip=uri))
        for mount in self.monitor.get_mounts():
            root = mount.get_root()
            if not _is_network_mount(mount) or root.get_uri() in self.cfg.get("servers"):
                continue
            lb.append(PlaceRow(mount.get_name(), mount.get_symbolic_icon(), root,
                               eject=lambda m=mount: self._unmount(m), tooltip=root.get_uri()))
        lb.append(PlaceRow("Connect to Server…", "list-add-symbolic",
                           action=lambda: self.window.activate_action("win.connect-server", None)))

    def _add_devices(self, lb):
        seen = set()
        for volume in self.monitor.get_volumes():
            mount = volume.get_mount()
            if mount is not None:
                if mount.is_shadowed():
                    continue
                root = mount.get_root()
                seen.add(root.get_uri())
                can_eject = mount.can_eject() or mount.can_unmount()
                lb.append(PlaceRow(mount.get_name(), mount.get_symbolic_icon(), root,
                                   eject=(lambda m=mount: self._unmount(m)) if can_eject else None))
            else:
                if not volume.can_mount():
                    continue
                lb.append(PlaceRow(volume.get_name(), volume.get_symbolic_icon(),
                                   action=lambda v=volume: self._mount_volume(v),
                                   tooltip=f"{volume.get_name()} (not mounted)"))
        for mount in self.monitor.get_mounts():
            root = mount.get_root()
            if root.get_uri() in seen or mount.is_shadowed() or mount.get_volume() is not None:
                continue
            if _is_network_mount(mount):
                continue
            lb.append(PlaceRow(mount.get_name(), mount.get_symbolic_icon(), root,
                               eject=(lambda m=mount: self._unmount(m)) if mount.can_unmount() else None))

    def _mount_volume(self, volume, where="here"):
        op = Gtk.MountOperation.new(self.window)

        def done(v, res):
            try:
                v.mount_finish(res)
            except GLib.Error as e:
                util.show_error(self.window, f"Could not mount {v.get_name()}", e.message)
                return
            mount = v.get_mount()
            if mount is not None:
                self.emit("open-location", mount.get_root(), where)
        volume.mount(Gio.MountMountFlags.NONE, op, None, done)

    def _unmount(self, mount):
        op = Gtk.MountOperation.new(self.window)

        def done(m, res):
            try:
                if eject:
                    m.eject_with_operation_finish(res)
                else:
                    m.unmount_with_operation_finish(res)
                self.window.show_toast(f"{m.get_name()} can be safely removed" if eject else f"{m.get_name()} unmounted")
            except GLib.Error as e:
                util.show_error(self.window, f"Could not unmount {m.get_name()}", e.message)

        eject = mount.can_eject()
        if eject:
            mount.eject_with_operation(Gio.MountUnmountFlags.NONE, op, None, done)
        else:
            mount.unmount_with_operation(Gio.MountUnmountFlags.NONE, op, None, done)

    # ------------------------------------------------------------ interaction
    def _on_row_activated(self, lb, row):
        if not isinstance(row, PlaceRow):
            return
        if row.action is not None:
            self.menu_popover.popdown()
            row.action()
        elif row.location is not None:
            self.emit("open-location", row.location, "here")

    def _row_at(self, y):
        row = self.places.get_row_at_y(int(y))
        return row if isinstance(row, PlaceRow) else None

    def _on_places_click(self, gesture, n, x, y):
        button = gesture.get_current_button()
        row = self._row_at(y)
        if row is None or row.location is None:
            return
        if button == 2:
            self.emit("open-location", row.location, "tab")
        elif button == 3:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._row_menu(row, x, y)

    def _row_menu(self, row, x, y):
        group = Gio.SimpleActionGroup()

        def add(name, cb):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda *_: cb())
            group.add_action(a)

        add("open", lambda: self.emit("open-location", row.location, "here"))
        add("open-tab", lambda: self.emit("open-location", row.location, "tab"))
        add("open-window", lambda: self.emit("open-location", row.location, "window"))
        add("remove", lambda: self._remove(row.removable))
        add("properties", lambda: self.window.show_properties([row.location]))
        add("empty-trash", lambda: util.app().fileops.empty_trash(self.window))
        add("terminal", lambda: row.location.get_path() and util.open_terminal(row.location.get_path(), self.window))
        self.places.insert_action_group("place", group)

        menu = Gio.Menu()
        sec = Gio.Menu()
        sec.append("Open", "place.open")
        sec.append("Open in New Tab", "place.open-tab")
        sec.append("Open in New Window", "place.open-window")
        menu.append_section(None, sec)
        sec2 = Gio.Menu()
        if row.location.get_uri().startswith("trash:"):
            sec2.append("Empty Trash", "place.empty-trash")
        if row.location.get_path():
            sec2.append("Open in Terminal", "place.terminal")
        if row.removable:
            sec2.append("Unpin from Quick Access" if row.removable[0] == "pinned" else "Remove Server", "place.remove")
        sec2.append("Properties", "place.properties")
        menu.append_section(None, sec2)

        pop = Gtk.PopoverMenu.new_from_model(menu)
        pop.set_parent(self.places)
        pop.set_has_arrow(False)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()

    def _remove(self, removable):
        if not removable:
            return
        kind, uri = removable
        key = "pinned" if kind == "pinned" else "servers"
        self.cfg.set(key, [u for u in self.cfg.get(key) if u != uri])

    def _on_places_drop(self, target, value, x, y):
        row = self._row_at(y)
        if row is None or row.location is None:
            return False
        from .folderview import perform_drop
        if row.location.get_uri().startswith("trash:"):
            util.app().fileops.trash(list(value.get_files()), self.window)
            return True
        perform_drop(self.window, target, list(value.get_files()), row.location)
        return True


def _is_network_mount(mount):
    uri = mount.get_root().get_uri()
    return uri.startswith(("smb:", "sftp:", "ftp:", "ftps:", "dav:", "davs:", "nfs:", "afp:", "ssh:", "google-drive:", "onedrive:"))


def _server_label(uri):
    try:
        parsed = GLib.Uri.parse(uri, GLib.UriFlags.NONE)
        host = parsed.get_host() or uri
        path = parsed.get_path().strip("/")
        return f"{path.split('/')[-1]} on {host}" if path else host
    except GLib.Error:
        return uri


# ====================================================================== tree

class FolderTree(Gtk.Box):
    def __init__(self, sidebar):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.sidebar = sidebar
        self.cfg = util.config()
        self._filters = []

        header = Gtk.Label(label="Folders", xalign=0)
        header.add_css_class("caption-heading")
        header.add_css_class("dim-label")
        header.set_margin_start(10)
        header.set_margin_top(8)
        header.set_margin_bottom(4)
        self.append(header)

        roots = Gio.ListStore.new(Gio.FileInfo)
        for path, name, icon in ((GLib.get_home_dir(), "Home", "user-home-symbolic"),
                                 ("/", "File System", "drive-harddisk-symbolic")):
            info = Gio.FileInfo()
            info.set_name(name)
            info.set_display_name(name)
            info.set_file_type(Gio.FileType.DIRECTORY)
            info.set_symbolic_icon(Gio.ThemedIcon.new(icon))
            info.set_attribute_object("standard::file", Gio.File.new_for_path(path))
            roots.append(info)

        self.tree_model = Gtk.TreeListModel.new(roots, False, False, self._create_children)
        self.selection = Gtk.SingleSelection.new(self.tree_model)
        self.selection.set_autoselect(False)
        self.selection.set_can_unselect(True)
        self.selection.set_selected(Gtk.INVALID_LIST_POSITION)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        self.view = Gtk.ListView.new(self.selection, factory)
        self.view.add_css_class("navigation-sidebar")
        self.view.set_single_click_activate(True)
        self.view.connect("activate", self._on_activate)

        click = Gtk.GestureClick(button=2)
        click.connect("pressed", self._on_middle)
        self.view.add_controller(click)

        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.set_child(self.view)
        self.append(sw)

    def _create_children(self, item, *_):
        f = item.get_attribute_object("standard::file")
        if f is None:
            return None
        dl = Gtk.DirectoryList.new(TREE_ATTRS, f)
        flt = Gtk.CustomFilter.new(self._tree_filter)
        self._filters.append(flt)
        fm = Gtk.FilterListModel.new(dl, flt)
        sorter = Gtk.CustomSorter.new(
            lambda a, b, *_: _cmp(GLib.utf8_collate_key_for_filename(a.get_display_name(), -1),
                                  GLib.utf8_collate_key_for_filename(b.get_display_name(), -1)))
        return Gtk.SortListModel.new(fm, sorter)

    def _tree_filter(self, info, *_):
        if info.get_file_type() != Gio.FileType.DIRECTORY:
            return False
        if not self.cfg.get("show_hidden") and (info.get_is_hidden() or info.get_name().startswith(".")):
            return False
        return True

    def refilter(self):
        alive = []
        for f in self._filters:
            try:
                f.changed(Gtk.FilterChange.DIFFERENT)
                alive.append(f)
            except Exception:
                pass
        self._filters = alive

    def _setup(self, factory, item):
        expander = Gtk.TreeExpander()
        box = Gtk.Box(spacing=8)
        box.append(Gtk.Image())
        box.append(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))
        expander.set_child(box)
        item.set_child(expander)
        from .folderview import make_drop_target
        drop = make_drop_target()
        drop.connect("drop", self._on_drop, expander)
        expander.add_controller(drop)

    def _bind(self, factory, item):
        expander = item.get_child()
        row = item.get_item()
        expander.set_list_row(row)
        info = row.get_item()
        box = expander.get_child()
        img = box.get_first_child()
        img.set_from_gicon(info.get_symbolic_icon() or Gio.ThemedIcon.new("folder-symbolic"))
        img.get_next_sibling().set_text(info.get_display_name())
        f = info.get_attribute_object("standard::file")
        expander.set_tooltip_text(util.display_path(f))

    def _on_activate(self, view, pos):
        row = self.tree_model.get_item(pos)
        info = row.get_item()
        f = info.get_attribute_object("standard::file")
        if f is not None:
            self.sidebar.emit("open-location", f, "here")
            row.set_expanded(True)

    def _on_middle(self, gesture, n, x, y):
        w = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and not isinstance(w, Gtk.TreeExpander):
            w = w.get_parent()
        if w is not None and w.get_list_row() is not None:
            f = w.get_list_row().get_item().get_attribute_object("standard::file")
            if f is not None:
                self.sidebar.emit("open-location", f, "tab")

    def _on_drop(self, target, value, x, y, expander):
        row = expander.get_list_row()
        if row is None:
            return False
        f = row.get_item().get_attribute_object("standard::file")
        from .folderview import perform_drop
        perform_drop(self.sidebar.window, target, list(value.get_files()), f)
        return True


def _cmp(a, b):
    if a < b:
        return Gtk.Ordering.SMALLER
    if a > b:
        return Gtk.Ordering.LARGER
    return Gtk.Ordering.EQUAL

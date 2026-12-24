"""The content of one tab: header markdown, file listing (several views),
footer markdown, status bar and optional preview pane."""

import fnmatch
import os
import threading

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from . import thumbnails, util
from .docpanel import DocPanel
from .markdown import MarkdownView, is_markdown_name
from .preview import PreviewPane

ATTRS = ",".join([
    "standard::name", "standard::display-name", "standard::type", "standard::size",
    "standard::icon", "standard::symbolic-icon", "standard::content-type",
    "standard::is-hidden", "standard::is-backup", "standard::is-symlink",
    "standard::target-uri", "time::modified", "time::created", "time::access",
    "unix::mode", "owner::user", "owner::group", "access::can-write",
    "access::can-trash", "access::can-rename", "thumbnail::path",
    "trash::orig-path", "trash::deletion-date",
])

COLUMNS = [
    ("name", "Name"), ("size", "Size"), ("type", "Type"), ("modified", "Date Modified"),
    ("created", "Date Created"), ("accessed", "Date Accessed"), ("permissions", "Permissions"),
    ("owner", "Owner"), ("group", "Group"), ("location", "Location"),
]
COLUMN_TITLES = dict(COLUMNS)

VIEW_MODES = [("details", "Details"), ("list", "List"), ("icons", "Icons"), ("large", "Large Icons")]
ICON_SIZES = {"icons": 64, "large": 128}

SEARCH_LIMIT = 5000

# GTK 4.18's Gtk.DirectoryList stops applying monitor events for good when an item is
# created and renamed before its info query finishes (e.g. a folder made and then renamed
# by Compress or Extract). A watchdog compares the list with the disk for the names that
# changed and swaps in a fresh list when they disagree twice in a row.
WATCH_DELAY_MS = 1500
WATCH_MAX_NAMES = 200


def _order(a, b):
    if a < b:
        return Gtk.Ordering.SMALLER
    if a > b:
        return Gtk.Ordering.LARGER
    return Gtk.Ordering.EQUAL


def _ts(dt):
    return dt.to_unix() if dt is not None else 0


class Cell(Gtk.Box):
    """A list cell remembering its Gtk.ListItem so we can map clicks to items."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.list_item = None
        self.bound_uri = None
        self.image = None
        self.label = None


_VIEWS = []


def _all_views():
    return list(_VIEWS)


class FolderView(Gtk.Box):
    __gsignals__ = {
        "location-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "selection-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "open-location": (GObject.SignalFlags.RUN_FIRST, None, (object, str)),
        "images-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, location=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.cfg = util.config()
        self.location = None
        self.back_stack = []
        self.fwd_stack = []
        self.search_text = ""
        self.search_recursive = False
        self._search_cancel = None
        self._name_keys = {}
        self._pending_select = None
        self._mount_tried = False
        self._md_check_id = 0
        self._status_id = 0
        self._watch = None          # our own Gio.FileMonitor for the stall watchdog
        self._watch_names = set()
        self._watch_all = False     # too many names changed: compare the whole folder
        self._watch_id = 0
        self._watch_suspect = None  # names that disagreed at the previous check
        self.dirlist_replacements = 0
        self._md_state = {"header": None, "footer": None}
        self.image_count = 0

        # ------------------------------------------------ models
        self.dirlist = self._new_dirlist()
        self.search_store = Gio.ListStore.new(Gio.FileInfo)

        self.filter = Gtk.CustomFilter.new(self._filter_func)
        self.filter_model = Gtk.FilterListModel.new(self.dirlist, self.filter)

        self.columnview = Gtk.ColumnView()
        self.columnview.add_css_class("data-table")
        self.columnview.set_show_column_separators(False)
        self.columnview.set_enable_rubberband(True)
        self.columnview.set_reorderable(True)
        self.columns = {}
        self._build_columns()

        self.dirs_first = Gtk.CustomSorter.new(self._cmp_dirs_first)
        self.sorter = Gtk.MultiSorter()
        self.sorter.append(self.dirs_first)
        self.sorter.append(self.columnview.get_sorter())
        self.sort_model = Gtk.SortListModel.new(self.filter_model, self.sorter)
        self.selection = Gtk.MultiSelection.new(self.sort_model)
        self.selection.connect("selection-changed", self._on_selection_changed)
        self.sort_model.connect("items-changed", self._on_visible_items_changed)
        self.columnview.set_model(self.selection)
        self.columnview.get_sorter().connect("changed", self._on_sort_changed)
        self.columnview.connect("activate", self._on_activate)

        self.listview = Gtk.GridView.new(self.selection, self._make_list_factory())
        self.listview.set_max_columns(12)
        self.listview.set_enable_rubberband(True)
        self.listview.add_css_class("sietch-list")
        self.listview.connect("activate", self._on_activate)

        self.gridview = Gtk.GridView.new(self.selection, None)
        self.gridview.set_max_columns(40)
        self.gridview.set_enable_rubberband(True)
        self.gridview.add_css_class("sietch-grid")
        self.gridview.connect("activate", self._on_activate)

        # ------------------------------------------------ layout
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True)
        self.paned.set_shrink_end_child(False)
        self.paned.set_resize_end_child(False)
        self.append(self.paned)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.paned.set_start_child(main)

        self.header_panel = self._make_md_panel("header")
        main.append(self.header_panel)

        self.view_stack = Gtk.Stack(vexpand=True, hexpand=True)
        for name, widget in (("details", self.columnview), ("list", self.listview), ("icons", self.gridview)):
            sw = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
            sw.set_child(widget)
            self.view_stack.add_named(sw, name)
            self._attach_view_controllers(widget, sw)

        self.error_page = Adw.StatusPage(icon_name="dialog-error-symbolic")
        self.view_stack.add_named(self.error_page, "error")

        overlay = Gtk.Overlay(vexpand=True)
        overlay.set_child(self.view_stack)
        self.empty_label = Gtk.Label(label="This folder is empty", can_target=False, visible=False,
                                     valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.empty_label.add_css_class("dim-label")
        self.empty_label.add_css_class("title-3")
        overlay.add_overlay(self.empty_label)
        self.spinner = Adw.Spinner(can_target=False, visible=False, halign=Gtk.Align.CENTER,
                                   valign=Gtk.Align.CENTER, width_request=32, height_request=32)
        overlay.add_overlay(self.spinner)
        main.append(overlay)

        self.footer_panel = self._make_md_panel("footer")
        main.append(self.footer_panel)

        # status bar
        status = Gtk.Box(spacing=12)
        status.add_css_class("sietch-status")
        self.status_left = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.status_right = Gtk.Label(xalign=1)
        status.append(self.status_left)
        status.append(self._build_job_progress())
        status.append(self.status_right)
        main.append(status)

        # side area: the preview pane, or the document panel while a document is open
        self.preview = PreviewPane(on_link=self._on_md_link)
        self.doc_panel = DocPanel(on_link=self._on_doc_link, on_close=self.close_doc)
        self.side = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE, hhomogeneous=False)
        self.side.add_named(self.preview, "preview")
        self.side.add_named(self.doc_panel, "doc")
        self.side.set_size_request(220, -1)
        self.paned.set_end_child(self.side)
        self.side.set_visible(self.cfg.get("show_preview"))
        GLib.idle_add(self._restore_paned)
        self.paned.connect("notify::position", self._on_paned_moved)

        self._cfg_handler = self.cfg.connect("changed", self._on_config_changed)
        self.connect("destroy", self._on_destroy)
        _VIEWS.append(self)
        self._apply_view_mode()
        self._apply_sort_from_config()
        self._apply_single_click()

        if location is not None:
            self.navigate(location)

    # ================================================================ columns
    def _build_columns(self):
        widths = self.cfg.get("column_widths") or {}
        for cid, title in COLUMNS:
            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", self._col_setup, cid)
            factory.connect("bind", self._col_bind, cid)
            factory.connect("unbind", self._cell_unbind)
            col = Gtk.ColumnViewColumn.new(title, factory)
            col.set_id(cid)
            col.set_resizable(True)
            col.set_sorter(Gtk.CustomSorter.new(self._make_cmp(cid)))
            if cid == "name":
                col.set_expand(True)
            if cid in widths and widths[cid] > 20:
                col.set_fixed_width(widths[cid])
                if cid == "name":
                    col.set_expand(False)
            elif cid != "name":
                col.set_fixed_width({"size": 100, "type": 160, "permissions": 110, "owner": 100,
                                     "group": 100, "location": 260}.get(cid, 150))
            col.connect("notify::fixed-width", self._on_col_width, cid)
            col.set_visible(cid != "location" and self.cfg.column_visible(cid))
            self.columnview.append_column(col)
            self.columns[cid] = col

    def _col_setup(self, factory, item, cid):
        cell = Cell(spacing=8)
        cell.list_item = item
        if cid == "name":
            cell.image = Gtk.Image(pixel_size=20)
            cell.append(cell.image)
            self._attach_drag(cell)
        cell.label = Gtk.Label(xalign=1 if cid == "size" else 0, ellipsize=Pango.EllipsizeMode.END, hexpand=True)
        if cid == "name":
            cell.label.set_width_chars(18)
        if cid in ("size", "modified", "created", "accessed", "permissions", "owner", "group", "type", "location"):
            cell.label.add_css_class("dim-label" if cid in ("type", "location") else "numeric")
        cell.append(cell.label)
        item.set_child(cell)

    def _col_bind(self, factory, item, cid):
        cell = item.get_child()
        info = item.get_item()
        cell.list_item = item
        if cid == "name":
            cell.image.set_from_gicon(info.get_icon())
            cell.label.set_text(info.get_display_name())
            cell.set_opacity(0.6 if util.is_hidden(info) else 1.0)
            cell.set_tooltip_text(info.get_display_name())
            return
        cell.label.set_text(self._column_text(cid, info))

    def _cell_unbind(self, factory, item):
        cell = item.get_child()
        if cell is not None:
            cell.bound_uri = None

    def _column_text(self, cid, info):
        if cid == "size":
            return "" if util.is_dir(info) else util.format_size(info.get_size())
        if cid == "type":
            return util.content_description(info)
        if cid == "modified":
            return util.format_dt(info.get_modification_date_time())
        if cid == "created":
            return util.format_dt(info.get_creation_date_time()) if info.has_attribute("time::created") else ""
        if cid == "accessed":
            return util.format_dt(info.get_access_date_time()) if info.has_attribute("time::access") else ""
        if cid == "permissions":
            return util.mode_string(info.get_attribute_uint32("unix::mode")) if info.has_attribute("unix::mode") else ""
        if cid == "owner":
            return info.get_attribute_string("owner::user") or ""
        if cid == "group":
            return info.get_attribute_string("owner::group") or ""
        if cid == "location":
            orig = info.get_attribute_byte_string("trash::orig-path") if info.has_attribute("trash::orig-path") else None
            if orig:
                return os.path.dirname(orig)
            f = util.info_file(info)
            parent = f.get_parent() if f else None
            if parent is None:
                return ""
            if self.location is not None:
                rel = self.location.get_relative_path(parent)
                if rel is not None:
                    return rel
                if parent.equal(self.location):
                    return "."
            return util.display_path(parent)
        return ""

    # -- sorting
    def _name_key(self, info):
        name = info.get_display_name()
        key = self._name_keys.get(name)
        if key is None:
            key = GLib.utf8_collate_key_for_filename(name, -1)
            self._name_keys[name] = key
        return key

    def _make_cmp(self, cid):
        def cmp(a, b, *_):
            if cid == "name":
                return _order(self._name_key(a), self._name_key(b))
            if cid == "size":
                r = _order(a.get_size(), b.get_size())
            elif cid == "type":
                r = _order(util.content_description(a), util.content_description(b))
            elif cid == "modified":
                r = _order(_ts(a.get_modification_date_time()), _ts(b.get_modification_date_time()))
            elif cid == "created":
                r = _order(_ts(a.get_creation_date_time()) if a.has_attribute("time::created") else 0,
                           _ts(b.get_creation_date_time()) if b.has_attribute("time::created") else 0)
            elif cid == "accessed":
                r = _order(_ts(a.get_access_date_time()) if a.has_attribute("time::access") else 0,
                           _ts(b.get_access_date_time()) if b.has_attribute("time::access") else 0)
            else:
                r = _order(self._column_text(cid, a), self._column_text(cid, b))
            if r == Gtk.Ordering.EQUAL:
                return _order(self._name_key(a), self._name_key(b))
            return r
        return cmp

    def _cmp_dirs_first(self, a, b, *_):
        if not self.cfg.get("folders_first"):
            return Gtk.Ordering.EQUAL
        da, db = util.is_dir(a), util.is_dir(b)
        if da == db:
            return Gtk.Ordering.EQUAL
        return Gtk.Ordering.SMALLER if da else Gtk.Ordering.LARGER

    def _on_sort_changed(self, sorter, change):
        col = sorter.get_primary_sort_column()
        if col is None:
            return
        self.cfg.set("sort_column", col.get_id())
        self.cfg.set("sort_desc", sorter.get_primary_sort_order() == Gtk.SortType.DESCENDING)

    def _apply_sort_from_config(self):
        cid = self.cfg.get("sort_column") or "name"
        col = self.columns.get(cid) or self.columns["name"]
        order = Gtk.SortType.DESCENDING if self.cfg.get("sort_desc") else Gtk.SortType.ASCENDING
        sorter = self.columnview.get_sorter()
        if sorter.get_primary_sort_column() is col and sorter.get_primary_sort_order() == order:
            return
        self.columnview.sort_by_column(col, order)

    def _on_col_width(self, col, pspec, cid):
        w = col.get_fixed_width()
        if w > 20:
            widths = dict(self.cfg.get("column_widths") or {})
            widths[cid] = w
            self.cfg.set("column_widths", widths, notify=False)

    # ================================================================ list / grid factories
    def _make_list_factory(self):
        f = Gtk.SignalListItemFactory()

        def setup(fac, item):
            cell = Cell(spacing=8)
            cell.list_item = item
            cell.image = Gtk.Image(pixel_size=22)
            cell.label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, width_chars=26, max_width_chars=26)
            cell.append(cell.image)
            cell.append(cell.label)
            self._attach_drag(cell)
            item.set_child(cell)

        def bind(fac, item):
            cell = item.get_child()
            info = item.get_item()
            cell.list_item = item
            cell.image.set_from_gicon(info.get_icon())
            cell.label.set_text(info.get_display_name())
            cell.set_tooltip_text(info.get_display_name())
            cell.set_opacity(0.6 if util.is_hidden(info) else 1.0)

        f.connect("setup", setup)
        f.connect("bind", bind)
        f.connect("unbind", self._cell_unbind)
        return f

    def _make_grid_factory(self, size):
        f = Gtk.SignalListItemFactory()

        def setup(fac, item):
            cell = Cell(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            cell.set_size_request(size + 36, -1)
            cell.list_item = item
            cell.image = Gtk.Image(pixel_size=size)
            cell.label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, lines=2,
                                   ellipsize=Pango.EllipsizeMode.MIDDLE,
                                   max_width_chars=max(10, size // 7))
            cell.label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            cell.append(cell.image)
            cell.append(cell.label)
            self._attach_drag(cell)
            item.set_child(cell)

        def bind(fac, item):
            cell = item.get_child()
            info = item.get_item()
            cell.list_item = item
            cell.label.set_text(info.get_display_name())
            cell.set_tooltip_text(info.get_display_name())
            cell.set_opacity(0.6 if util.is_hidden(info) else 1.0)
            cell.image.set_from_gicon(info.get_icon())
            gfile = util.info_file(info)
            if gfile is None or not self.cfg.get("thumbnails") or not thumbnails.supports(info.get_content_type()):
                return
            uri = gfile.get_uri()
            cell.bound_uri = uri

            def got(texture, cell=cell, uri=uri):
                if cell.bound_uri == uri:
                    cell.image.set_from_paintable(texture)

            tex = thumbnails.request(gfile, info, max(size * 2, 128), got)
            if tex is not None:
                cell.image.set_from_paintable(tex)

        f.connect("setup", setup)
        f.connect("bind", bind)
        f.connect("unbind", self._cell_unbind)
        return f

    # ================================================================ view mode
    def _apply_view_mode(self):
        mode = self.cfg.get("view_mode")
        if mode not in dict(VIEW_MODES):
            mode = "details"
        if mode in ICON_SIZES:
            size = ICON_SIZES[mode]
            if getattr(self, "_grid_size", None) != size:
                self._grid_size = size
                self.gridview.set_factory(self._make_grid_factory(size))
            target = "icons"
        else:
            target = mode
        if self.view_stack.get_visible_child_name() != "error":
            self.view_stack.set_visible_child_name(target)
        self._view_target = target

    def active_view(self):
        return {"details": self.columnview, "list": self.listview, "icons": self.gridview}[self._view_target]

    def _apply_single_click(self):
        sc = bool(self.cfg.get("single_click"))
        for v in (self.columnview, self.listview, self.gridview):
            v.set_single_click_activate(sc)

    def focus_view(self):
        self.active_view().grab_focus()

    # ================================================================ navigation
    def navigate(self, gfile, history=True, select_name=None):
        if gfile is None:
            return
        if self.location is not None and gfile.equal(self.location):
            return
        if history and self.location is not None:
            self.back_stack.append(self.location)
            self.fwd_stack.clear()
        self._load(gfile, select_name)

    def _load(self, gfile, select_name=None):
        self._cancel_search()
        self.search_text = ""
        self.search_recursive = False
        self.location = gfile
        self._pending_select = select_name
        self._mount_tried = False
        self._name_keys.clear()
        self._md_state = {"header": None, "footer": None}
        self.header_panel.set_visible(False)
        self.footer_panel.set_visible(False)
        self.columns["location"].set_visible(gfile.get_uri().startswith("trash:"))
        self.columns["location"].set_title("Original Location" if gfile.get_uri().startswith("trash:") else "Location")
        self.filter_model.set_model(self.dirlist)
        self.dirlist.set_file(gfile)
        self._start_watch(gfile)
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self.preview.clear()
        self._apply_view_mode()
        self._update_free_space()
        self.emit("location-changed")

    def reload(self):
        if self.location is None:
            return
        # a fresh list, so Refresh also recovers from the GTK stall described above
        self._replace_dirlist()
        self._md_state = {"header": None, "footer": None}

    # -- directory list and stall watchdog
    def _new_dirlist(self):
        dl = Gtk.DirectoryList.new(ATTRS, None)
        dl.set_monitored(True)
        dl._handlers = [dl.connect("notify::loading", self._on_loading),
                        dl.connect("notify::error", self._on_error),
                        dl.connect("items-changed", self._on_dir_items_changed)]
        return dl

    def _replace_dirlist(self):
        """Swap in a new Gtk.DirectoryList for the current folder, keeping the selection."""
        old = self.dirlist
        for h in old._handlers:
            old.disconnect(h)
        keep = {i.get_name() for i in self.selected_infos()}
        self.dirlist = self._new_dirlist()
        self.dirlist.set_file(self.location)
        if self.filter_model.get_model() is old:  # not while showing recursive search results
            self.filter_model.set_model(self.dirlist)
        old.set_monitored(False)
        old.set_file(None)
        self.dirlist_replacements += 1
        if keep:
            def reselect(dl, pspec):
                if dl.is_loading():
                    return
                dl.disconnect(hid)
                for i in range(self.sort_model.get_n_items()):
                    if self.sort_model.get_item(i).get_name() in keep:
                        self.selection.select_item(i, False)
            hid = self.dirlist.connect("notify::loading", reselect)

    def _start_watch(self, gfile):
        self._stop_watch()
        if not gfile.is_native() or gfile.get_path() is None:
            return  # remote folders: checking the disk would block; trash/recent are virtual
        try:
            self._watch = gfile.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        except GLib.Error:
            return
        self._watch.connect("changed", self._on_watch_event)

    def _stop_watch(self):
        if self._watch is not None:
            self._watch.cancel()
            self._watch = None
        if self._watch_id:
            GLib.source_remove(self._watch_id)
            self._watch_id = 0
        self._watch_names.clear()
        self._watch_all = False
        self._watch_suspect = None

    def _on_watch_event(self, monitor, f, other, event):
        E = Gio.FileMonitorEvent
        if event not in (E.CREATED, E.DELETED, E.RENAMED, E.MOVED_IN, E.MOVED_OUT):
            return
        for g in (f, other):
            if g is None or self._watch_all:
                continue
            parent = g.get_parent()
            if parent is not None and self.location is not None and parent.equal(self.location):
                self._watch_names.add(g.get_basename())
                if len(self._watch_names) > WATCH_MAX_NAMES:
                    self._watch_all = True
                    self._watch_names.clear()
        self._schedule_watch_check()

    def _schedule_watch_check(self):
        if self._watch_id:
            GLib.source_remove(self._watch_id)
        self._watch_id = GLib.timeout_add(WATCH_DELAY_MS, self._watch_check)

    def _watch_check(self):
        self._watch_id = 0
        if self.location is None or self.dirlist.is_loading():
            if self.location is not None:
                self._schedule_watch_check()
            return False
        listed = {self.dirlist.get_item(i).get_name() for i in range(self.dirlist.get_n_items())}
        path = self.location.get_path()
        if self._watch_all:
            try:
                on_disk = set(os.listdir(path))
            except OSError:
                on_disk = listed
            wrong = listed ^ on_disk
        else:
            wrong = {n for n in self._watch_names if (n in listed) != os.path.lexists(os.path.join(path, n))}
        self._watch_names.clear()
        self._watch_all = False
        if not wrong:
            self._watch_suspect = None
        elif self._watch_suspect is None:
            # GTK may just be slow (a big burst of changes): look again before acting
            self._watch_suspect = wrong
            if len(wrong) > WATCH_MAX_NAMES:
                self._watch_all = True
            else:
                self._watch_names |= wrong
            self._schedule_watch_check()
        else:
            self._watch_suspect = None
            self._replace_dirlist()
        return False

    def can_go_back(self):
        return bool(self.back_stack)

    def can_go_forward(self):
        return bool(self.fwd_stack)

    def go_back(self):
        if self.back_stack:
            prev = self.location
            self.fwd_stack.append(self.location)
            target = self.back_stack.pop()
            self._load(target, select_name=self._child_name_toward(target, prev))

    def go_forward(self):
        if self.fwd_stack:
            self.back_stack.append(self.location)
            self._load(self.fwd_stack.pop())

    def go_up(self):
        if self.location is None:
            return
        parent = self.location.get_parent()
        if parent is not None:
            self.navigate(parent, select_name=self.location.get_basename())

    @staticmethod
    def _child_name_toward(parent, descendant):
        if parent is None or descendant is None:
            return None
        rel = parent.get_relative_path(descendant)
        if rel:
            return rel.split(os.sep)[0]
        return None

    def _on_loading(self, dirlist, pspec):
        loading = dirlist.is_loading()
        self.spinner.set_visible(loading and self.sort_model.get_n_items() == 0)
        if not loading:
            if dirlist.get_error() is None and self.view_stack.get_visible_child_name() == "error":
                self.view_stack.set_visible_child_name(self._view_target)
            self._schedule_md_check(0)
            self._try_select_pending()
            self._update_empty()
            self._schedule_status()

    def _on_error(self, dirlist, pspec):
        err = dirlist.get_error()
        if err is None:
            return
        if err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_MOUNTED) and not self._mount_tried:
            self._mount_tried = True
            loc = self.location

            def mounted(ok, error):
                if loc is not self.location:
                    return
                if ok:
                    self.reload()
                else:
                    self._show_error(error.message if error else "Could not mount location")
            util.mount_then(loc, self.get_root(), mounted)
            return
        self._show_error(err.message)

    def _show_error(self, message):
        self.spinner.set_visible(False)
        self.empty_label.set_visible(False)
        self.error_page.set_title("Cannot open this location")
        self.error_page.set_description(message)
        self.view_stack.set_visible_child_name("error")

    def _update_empty(self):
        empty = (self.sort_model.get_n_items() == 0 and not self.dirlist.is_loading()
                 and self.view_stack.get_visible_child_name() != "error")
        if empty and (self.search_text or self.search_recursive):
            self.empty_label.set_text("No matching items" if not self._search_cancel else "Searching…")
        else:
            self.empty_label.set_text("This folder is empty")
        self.empty_label.set_visible(empty)

    def _on_dir_items_changed(self, model, pos, removed, added):
        self._schedule_md_check(250)

    def _on_visible_items_changed(self, model, pos, removed, added):
        if self.spinner.get_visible() and model.get_n_items():
            self.spinner.set_visible(False)
        self._try_select_pending()
        self._update_empty()
        self._schedule_status()

    def select_name_when_ready(self, name):
        self._pending_select = name
        self._try_select_pending()

    def _try_select_pending(self):
        name = self._pending_select
        if not name:
            return
        n = self.sort_model.get_n_items()
        for i in range(n):
            info = self.sort_model.get_item(i)
            if info.get_name() == name:
                self._pending_select = None
                GLib.idle_add(self._scroll_select, i)
                return

    def _scroll_select(self, pos):
        if pos >= self.sort_model.get_n_items():
            return False
        self.selection.select_item(pos, True)
        flags = Gtk.ListScrollFlags.FOCUS | Gtk.ListScrollFlags.SELECT
        view = self.active_view()
        if view is self.columnview:
            view.scroll_to(pos, None, flags, None)
        else:
            view.scroll_to(pos, flags, None)
        return False

    # ================================================================ filter / search
    def _matches(self, name):
        q = self.search_text
        if not q:
            return True
        if any(c in q for c in "*?["):
            return fnmatch.fnmatch(name.casefold(), q.casefold())
        return q.casefold() in name.casefold()

    def _filter_func(self, info, *_):
        if not self.cfg.get("show_hidden") and util.is_hidden(info):
            return False
        if self.search_text and not self.search_recursive:
            return self._matches(info.get_display_name())
        return True

    def set_search(self, text, recursive):
        changed_mode = recursive != self.search_recursive
        self.search_text = text
        self.search_recursive = recursive
        self._cancel_search()
        if recursive and text:
            self.search_store.remove_all()
            self.filter_model.set_model(self.search_store)
            self.columns["location"].set_visible(True)
            self._start_recursive_search(text)
        else:
            if changed_mode or self.filter_model.get_model() is not self.dirlist:
                self.filter_model.set_model(self.dirlist)
            self.columns["location"].set_visible(self.location is not None and
                                                 self.location.get_uri().startswith("trash:"))
        self.filter.changed(Gtk.FilterChange.DIFFERENT)
        self._update_empty()

    def _cancel_search(self):
        if self._search_cancel is not None:
            self._search_cancel.cancel()
            self._search_cancel = None

    def _start_recursive_search(self, query):
        cancel = Gio.Cancellable()
        self._search_cancel = cancel
        root = self.location
        show_hidden = self.cfg.get("show_hidden")
        store = self.search_store
        matches = self._matches

        def push(batch):
            if not cancel.is_cancelled():
                store.splice(store.get_n_items(), 0, batch)
            return False

        def finished():
            if self._search_cancel is cancel:
                self._search_cancel = None
                self._update_empty()
                self._schedule_status()
            return False

        def work():
            batch = []
            count = 0
            stack = [root]
            while stack and not cancel.is_cancelled() and count < SEARCH_LIMIT:
                cur = stack.pop()
                try:
                    enum = cur.enumerate_children("standard::name,standard::display-name,standard::type,standard::is-hidden,standard::is-symlink",
                                                  Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, cancel)
                    children = list(enum)
                except GLib.Error:
                    continue
                subdirs = []
                for ci in children:
                    if cancel.is_cancelled():
                        break
                    name = ci.get_name()
                    hidden = ci.get_is_hidden() or name.startswith(".")
                    if hidden and not show_hidden:
                        continue
                    child = cur.get_child(name)
                    if ci.get_file_type() == Gio.FileType.DIRECTORY and not ci.get_is_symlink():
                        subdirs.append(child)
                    if matches(ci.get_display_name()):
                        try:
                            full = child.query_info(ATTRS, Gio.FileQueryInfoFlags.NONE, cancel)
                        except GLib.Error:
                            continue
                        full.set_attribute_object("standard::file", child)
                        batch.append(full)
                        count += 1
                        if len(batch) >= 40:
                            GLib.idle_add(push, batch)
                            batch = []
                stack.extend(reversed(subdirs))
            if batch:
                GLib.idle_add(push, batch)
            GLib.idle_add(finished)

        threading.Thread(target=work, daemon=True, name="sietch-search").start()

    # ================================================================ selection
    def selected_infos(self):
        bs = self.selection.get_selection()
        return [self.sort_model.get_item(bs.get_nth(i)) for i in range(bs.get_size())]

    def selected_files(self):
        return [util.info_file(i) for i in self.selected_infos()]

    def _on_selection_changed(self, *args):
        infos = self.selected_infos()
        if self.side.get_visible() and self.side.get_visible_child_name() == "preview":
            if len(infos) == 1:
                self.preview.show_file(util.info_file(infos[0]), infos[0])
            else:
                self.preview.clear()
        self._schedule_status()
        self.emit("selection-changed")

    def select_all(self):
        self.selection.select_all()

    # ================================================================ status bar
    def _schedule_status(self):
        if not self._status_id:
            self._status_id = GLib.timeout_add(80, self._update_status)

    def _update_status(self):
        self._status_id = 0
        n = self.sort_model.get_n_items()
        from .slideshow import is_image
        images = sum(1 for i in range(n) if is_image(self.sort_model.get_item(i)))
        if images != self.image_count:
            self.image_count = images
            self.emit("images-changed")
        parts = [f"{n} item{'s' if n != 1 else ''}"]
        if self._search_cancel is not None:
            parts[0] += " found so far…"
        infos = self.selected_infos()
        if infos:
            size = sum(i.get_size() for i in infos if not util.is_dir(i))
            sel = f"{len(infos)} selected"
            if any(not util.is_dir(i) for i in infos):
                sel += f" ({util.format_size(size)})"
            parts.append(sel)
        self.status_left.set_text("   ·   ".join(parts))
        return False

    def _update_free_space(self):
        loc = self.location
        self.status_right.set_text("")

        def done(f, res):
            if f is not self.location:
                return
            try:
                info = f.query_filesystem_info_finish(res)
            except GLib.Error:
                return
            if info.has_attribute("filesystem::free"):
                free = info.get_attribute_uint64("filesystem::free")
                total = info.get_attribute_uint64("filesystem::size")
                text = f"{util.format_size(free)} free"
                if total:
                    text += f" of {util.format_size(total)}"
                self.status_right.set_text(text)

        loc.query_filesystem_info_async("filesystem::free,filesystem::size", GLib.PRIORITY_LOW, None, done)

    # ================================================================ file-operation progress
    def _build_job_progress(self):
        """Status-bar progress for running copies/moves/etc.: what, files done, %, bar, cancel.
        Clicking the text opens the per-operation details in the toolbar."""
        box = Gtk.Box(spacing=8, visible=False)
        box.add_css_class("sietch-job-progress")
        details = Gtk.Button(has_frame=False, tooltip_text="Show file operations")
        details.add_css_class("flat")
        self.job_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=48)
        details.set_child(self.job_label)
        details.connect("clicked", lambda *_: self._show_jobs_popover())
        box.append(details)
        self.job_bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER, width_request=160)
        box.append(self.job_bar)
        self.job_cancel = Gtk.Button(icon_name="process-stop-symbolic", valign=Gtk.Align.CENTER)
        self.job_cancel.add_css_class("flat")
        self.job_cancel.add_css_class("circular")
        self.job_cancel.connect("clicked", lambda *_: util.app().fileops.cancel_all())
        box.append(self.job_cancel)
        self.job_box = box
        ops = util.app().fileops
        self._ops_handler = ops.connect("progress-changed", self._on_job_progress)
        GLib.idle_add(lambda: self._on_job_progress(ops) and False)
        return box

    def _on_job_progress(self, ops):
        summary = ops.summary()
        if summary is None:
            self.job_box.set_visible(False)
            return
        text, fraction, n = summary
        self.job_label.set_text(text)
        self.job_label.get_parent().set_tooltip_text(text + "\nClick for details")
        if fraction < 0:
            self.job_bar.pulse()
        else:
            self.job_bar.set_fraction(fraction)
        self.job_cancel.set_tooltip_text("Cancel" if n == 1 else f"Cancel all {n} operations")
        self.job_box.set_visible(True)

    def _show_jobs_popover(self):
        win = self.get_root()
        btn = getattr(win, "jobs_btn", None)
        if btn is not None and btn.get_visible():
            btn.popup()

    # ================================================================ markdown header/footer
    def _make_md_panel(self, which):
        """Header/footer panel: just the rendered markdown (no file name), with a small
        unlabeled chevron in the corner to collapse/expand it."""
        panel = Gtk.Overlay()
        panel.add_css_class("md-panel")
        panel.add_css_class(f"md-{which}")
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_propagate_natural_height(True)
        sw.set_max_content_height(self.cfg.get("md_max_height"))
        md = MarkdownView(on_link=self._on_md_link)
        md.set_margin_start(16)
        md.set_margin_end(40)
        md.set_margin_top(10)
        md.set_margin_bottom(12)
        sw.set_child(md)
        collapsed_bar = Gtk.Box(height_request=22)
        content = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE, vhomogeneous=False)
        content.add_named(sw, "open")
        content.add_named(collapsed_bar, "closed")
        panel.set_child(content)
        toggle = Gtk.Button(halign=Gtk.Align.END, valign=Gtk.Align.START)
        toggle.add_css_class("flat")
        toggle.add_css_class("circular")
        toggle.add_css_class("md-toggle")
        toggle.set_margin_top(2)
        toggle.set_margin_end(8)
        panel.add_overlay(toggle)
        panel._md = md
        panel._sw = sw
        panel._source_name = ""

        def apply(expanded):
            content.set_visible_child_name("open" if expanded else "closed")
            toggle.set_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")
            toggle.set_tooltip_text(("Collapse " if expanded else "Expand ") +
                                    ("folder header" if which == "header" else "folder footer"))

        def clicked(*_):
            expanded = not self.cfg.get(f"{which}_expanded")
            self.cfg.set(f"{which}_expanded", expanded, notify=False)
            for v in _all_views():
                v._apply_md_expanded(which)

        toggle.connect("clicked", clicked)
        panel._apply = apply
        apply(bool(self.cfg.get(f"{which}_expanded")))
        panel.set_visible(False)
        return panel

    def _apply_md_expanded(self, which):
        panel = self.header_panel if which == "header" else self.footer_panel
        panel._apply(bool(self.cfg.get(f"{which}_expanded")))

    def _schedule_md_check(self, delay):
        if self._md_check_id:
            GLib.source_remove(self._md_check_id)
        self._md_check_id = GLib.timeout_add(delay, self._check_markdown)

    def _check_markdown(self):
        self._md_check_id = 0
        found = {"header": None, "footer": None}
        names = {
            "header": {n.strip().lower() for n in self.cfg.get("header_names") if n.strip()},
            "footer": {n.strip().lower() for n in self.cfg.get("footer_names") if n.strip()},
        }
        n = self.dirlist.get_n_items()
        for i in range(n):
            info = self.dirlist.get_item(i)
            name = info.get_name().lower()
            bare = name[1:] if name.startswith(".") else name
            for which in ("header", "footer"):
                if (name in names[which] or bare in names[which]) and info.get_file_type() == Gio.FileType.REGULAR:
                    # prefer the visible (non-dot) file if both exist
                    if found[which] is None or found[which].get_name().startswith("."):
                        found[which] = info
        for which, panel in (("header", self.header_panel), ("footer", self.footer_panel)):
            info = found[which]
            enabled = self.cfg.get(f"show_{which}")
            if info is None or not enabled:
                panel.set_visible(False)
                self._md_state[which] = None
                continue
            stamp = (info.get_name(), _ts(info.get_modification_date_time()), info.get_size())
            if self._md_state[which] == stamp:
                continue
            self._md_state[which] = stamp
            self._load_md(panel, util.info_file(info), info.get_display_name(), self.location)
        return False

    def _load_md(self, panel, gfile, display_name, location):
        def done(f, res):
            if location is not self.location:
                return
            try:
                ok, data, _ = f.load_contents_finish(res)
            except GLib.Error:
                panel.set_visible(False)
                return
            text = bytes(data[:512 * 1024]).decode("utf-8", "replace")
            panel._source_name = display_name
            panel._md.set_markdown(text, location)
            panel.set_visible(True)

        gfile.load_contents_async(None, done)

    def _on_md_link(self, target):
        """Links clicked in the header, footer or preview."""
        if (isinstance(target, Gio.File) and self.cfg.get("md_links_in_panel")
                and is_markdown_name(target.get_basename())):
            try:
                ftype = target.query_file_type(Gio.FileQueryInfoFlags.NONE, None)
            except GLib.Error:
                ftype = Gio.FileType.UNKNOWN
            if ftype == Gio.FileType.REGULAR:
                self.open_doc(target, MarkdownView.last_fragment)
                return
        self._on_doc_link(target)

    def _on_doc_link(self, target):
        win = self.get_root()
        if isinstance(target, str):
            util.open_uri(target, win)
            return
        try:
            ftype = target.query_file_type(Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error:
            ftype = Gio.FileType.UNKNOWN
        if ftype == Gio.FileType.DIRECTORY:
            self.navigate(target)
        elif ftype == Gio.FileType.UNKNOWN and not target.query_exists(None):
            util.show_error(win, "Link target not found", util.display_path(target))
        else:
            util.launch_default(target, win)

    # ================================================================ document panel
    def doc_open(self):
        return self.side.get_visible() and self.side.get_visible_child_name() == "doc"

    def open_doc(self, gfile, fragment=None):
        """Show a markdown file in the side document panel."""
        was_open = self.doc_open()
        self.doc_panel.open(gfile, fragment)
        self.side.set_visible_child_name("doc")
        if not was_open:
            self.side.set_visible(True)
            GLib.idle_add(self._restore_paned)

    def close_doc(self):
        self.side.set_visible_child_name("preview")
        self.set_preview_visible(self.cfg.get("show_preview"))

    def _side_width_key(self):
        return "doc_width" if self.side.get_visible_child_name() == "doc" else "preview_width"

    # ================================================================ preview
    def set_preview_visible(self, visible):
        if self.side.get_visible_child_name() == "doc":
            if visible:  # Alt+P while reading a document switches back to the preview
                self.side.set_visible_child_name("preview")
            else:
                return
        self.side.set_visible(visible)
        if visible:
            GLib.idle_add(self._restore_paned)
            self._on_selection_changed()

    def _restore_paned(self):
        width = self.paned.get_width()
        if width <= 0:
            return True  # not allocated yet, try again
        self._paned_ready = False
        self.paned.set_position(max(320, width - (self.cfg.get(self._side_width_key()) or 340)))
        GLib.idle_add(self._paned_ready_now)
        return False

    def _paned_ready_now(self):
        self._paned_ready = True
        return False

    def _on_paned_moved(self, paned, pspec):
        if getattr(self, "_paned_ready", False) and self.side.get_visible():
            w = paned.get_width() - paned.get_position()
            if 180 < w < paned.get_width() - 200:
                self.cfg.set(self._side_width_key(), w, notify=False)

    # ================================================================ activation / opening
    def _on_activate(self, view, pos):
        info = self.sort_model.get_item(pos)
        if info is not None:
            self.open_info(info)

    def open_info(self, info, where="here"):
        gfile = util.info_file(info)
        ftype = info.get_file_type()
        if ftype in (Gio.FileType.SHORTCUT, Gio.FileType.MOUNTABLE) and info.get_attribute_string("standard::target-uri"):
            target = Gio.File.new_for_uri(info.get_attribute_string("standard::target-uri"))
            self._open_location(target, where)
        elif ftype == Gio.FileType.MOUNTABLE:
            self._mount_mountable(gfile, where)
        elif util.is_dir(info):
            self._open_location(gfile, where)
        else:
            util.launch_default(gfile, self.get_root())

    def _open_location(self, gfile, where):
        if where == "here":
            self.navigate(gfile)
        else:
            self.emit("open-location", gfile, where)

    def _mount_mountable(self, gfile, where):
        op = Gtk.MountOperation.new(self.get_root())

        def done(f, res):
            try:
                target = f.mount_mountable_finish(res)
                self._open_location(target, where)
            except GLib.Error as e:
                util.show_error(self.get_root(), "Could not open location", e.message)
        gfile.mount_mountable(Gio.MountMountFlags.NONE, op, None, done)

    def open_selected(self, where="here"):
        infos = self.selected_infos()
        if where == "here" and len(infos) > 1:
            dirs = [i for i in infos if util.is_dir(i)]
            for i in infos:
                if not util.is_dir(i):
                    self.open_info(i)
            for i in dirs:
                self.open_info(i, "tab")
            return
        for info in infos:
            self.open_info(info, where)

    # ================================================================ controllers (click, drag, drop)
    def _attach_view_controllers(self, view, scrolled):
        click = Gtk.GestureClick(button=0)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._on_view_pressed, view)
        view.add_controller(click)

        drop = make_drop_target()
        drop.connect("drop", self._on_drop, view)
        scrolled.add_controller(drop)

    def _cell_at(self, view, x, y):
        w = view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and w is not view:
            if isinstance(w, Cell):
                return w if w.list_item is not None and w.list_item.get_item() is not None else None
            if isinstance(w, Gtk.Scrollbar) or w.get_css_name() in ("header", "scrollbar"):
                return "chrome"
            w = w.get_parent()
        return None

    def _on_view_pressed(self, gesture, n_press, x, y, view):
        button = gesture.get_current_button()
        cell = self._cell_at(view, x, y)
        if cell == "chrome":
            return
        state = gesture.get_current_event_state()
        if button == 1:
            if cell is None and not state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
                self.selection.unselect_all()
            return
        if button == 2:
            if cell is not None:
                info = cell.list_item.get_item()
                if util.is_dir(info):
                    gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                    self.open_info(info, "tab")
            return
        if button == 3:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            if cell is not None:
                pos = cell.list_item.get_position()
                if not self.selection.is_selected(pos):
                    self.selection.select_item(pos, True)
                menu = self.get_root().build_item_menu(self)
            else:
                self.selection.unselect_all()
                menu = self.get_root().build_background_menu(self)
            self._popup_menu(menu, view, x, y)

    def _popup_menu(self, menu, widget, x, y):
        pop = Gtk.PopoverMenu.new_from_model(menu)
        pop.set_parent(widget)
        pop.set_has_arrow(False)
        pop.set_halign(Gtk.Align.START)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()

    def popup_context_menu(self):
        """Keyboard-triggered context menu (Menu key / Shift+F10)."""
        view = self.active_view()
        win = self.get_root()
        menu = win.build_item_menu(self) if self.selected_infos() else win.build_background_menu(self)
        self._popup_menu(menu, view, 40, 40)

    def _attach_drag(self, cell):
        src = Gtk.DragSource(actions=Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        src.connect("prepare", self._drag_prepare, cell)
        src.connect("drag-begin", self._drag_begin, cell)
        cell.add_controller(src)

    def _drag_prepare(self, src, x, y, cell):
        if cell.list_item is None or cell.list_item.get_item() is None:
            return None
        pos = cell.list_item.get_position()
        if not self.selection.is_selected(pos):
            self.selection.select_item(pos, True)
        files = [f for f in self.selected_files() if f is not None]
        if not files:
            return None
        self._drag_files = files
        value = GObject.Value(Gdk.FileList, Gdk.FileList.new_from_list(files))
        uris = "\r\n".join(f.get_uri() for f in files) + "\r\n"
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(value),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uris.encode())),
        ])

    def _drag_begin(self, src, drag, cell):
        info = cell.list_item.get_item() if cell.list_item else None
        if info is None:
            return
        theme = Gtk.IconTheme.get_for_display(self.get_display())
        paintable = theme.lookup_by_gicon(info.get_icon(), 48, 1, Gtk.TextDirection.NONE, 0)
        src.set_icon(paintable, 16, 16)

    def _on_drop(self, target, value, x, y, view):
        files = list(value.get_files()) if value is not None else []
        if not files or self.location is None:
            return False
        dest = self.location
        # translate coordinates from the scrolled window to the view
        sw = target.get_widget()
        ok, vx, vy = sw.translate_coordinates(view, x, y)
        cell = self._cell_at(view, vx, vy) if ok else None
        if isinstance(cell, Cell):
            info = cell.list_item.get_item()
            if util.is_dir(info):
                dest = util.info_file(info)
        perform_drop(self.get_root(), target, files, dest)
        return True

    # ================================================================ config
    def _on_config_changed(self, cfg, key):
        if key == "show_hidden":
            self.filter.changed(Gtk.FilterChange.DIFFERENT)
        elif key == "folders_first":
            self.dirs_first.changed(Gtk.SorterChange.DIFFERENT)
        elif key in ("sort_column", "sort_desc"):
            self._apply_sort_from_config()
        elif key == "view_mode":
            self._apply_view_mode()
        elif key == "columns":
            for cid, col in self.columns.items():
                if cid != "location":
                    col.set_visible(self.cfg.column_visible(cid))
        elif key in ("header_names", "footer_names", "show_header", "show_footer"):
            self._md_state = {"header": None, "footer": None}
            self._schedule_md_check(0)
        elif key == "md_max_height":
            for p in (self.header_panel, self.footer_panel):
                p._sw.set_max_content_height(self.cfg.get("md_max_height"))
        elif key == "single_click":
            self._apply_single_click()
        elif key == "show_preview":
            self.set_preview_visible(self.cfg.get("show_preview"))
        elif key in ("date_format", "size_units", "thumbnails"):
            self.reload()

    def _on_destroy(self, *_):
        if self in _VIEWS:
            _VIEWS.remove(self)
        self._cancel_search()
        self._stop_watch()
        if getattr(self, "_ops_handler", 0):
            util.app().fileops.disconnect(self._ops_handler)
            self._ops_handler = 0
        if self._cfg_handler:
            self.cfg.disconnect(self._cfg_handler)
            self._cfg_handler = 0


def drop_action(target=None):
    """The one drag-and-drop rule: a plain drop copies, Shift moves (Ctrl also copies)."""
    state = target.get_current_event_state() if target is not None else 0
    try:  # the event state can miss modifiers during a drag (e.g. on Wayland)
        kb = Gdk.Display.get_default().get_default_seat().get_keyboard()
        if kb is not None:
            state |= kb.get_modifier_state()
    except (AttributeError, TypeError):
        pass
    if state & Gdk.ModifierType.SHIFT_MASK and not state & Gdk.ModifierType.CONTROL_MASK:
        return Gdk.DragAction.MOVE
    return Gdk.DragAction.COPY


def make_drop_target(action_for=None):
    """A file DropTarget whose cursor (copy "+" or move) always matches what the drop does:
    the action chosen during motion is the one perform_drop uses."""
    target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE)

    def motion(t, x, y):
        t._sietch_action = (action_for(t, x, y) if action_for else None) or drop_action(t)
        return t._sietch_action
    target.connect("enter", motion)
    target.connect("motion", motion)
    return target


def perform_drop(window, target, files, dest, action=None):
    """Copy or move dropped files into dest: the action shown during the drag, else drop_action()."""
    files = [f for f in files if f is not None and not f.equal(dest)
             and not (f.get_parent() is not None and f.get_parent().equal(dest))]
    if not files:
        return
    if action is None:
        action = getattr(target, "_sietch_action", None) or drop_action(target)
    util.app().fileops.copy(files, dest, window, move=action == Gdk.DragAction.MOVE)

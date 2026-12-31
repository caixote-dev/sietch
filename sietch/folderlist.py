"""The listing of one folder as a Gio.ListModel of Gio.FileInfo, kept up to date.

Replaces Gtk.DirectoryList, whose monitoring stops for good in GTK 4.18 when a file is
created and renamed before its info query finishes (editors saving, compress, extract),
and which ignores content changes, so a file written to kept its old size and date.

Every change event only marks a name as dirty; the name is then checked against the disk
and its row added, updated in place or removed. Whatever the events were, the list ends up
matching the folder.
"""

from gi.repository import Gio, GLib, GObject

BATCH = 200          # infos per enumerator round
SETTLE_MS = 60       # gather a burst of events before querying the names they touched


class FolderList(Gio.ListStore):
    __gsignals__ = {
        # infos updated in place (same objects, new attributes): rows showing them must rebind
        "infos-changed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    loading = GObject.Property(type=bool, default=False)
    error = GObject.Property(type=object)

    def __init__(self, attributes):
        super().__init__(item_type=Gio.FileInfo)
        self.attributes = attributes
        self.file = None
        self._cancel = None
        self._monitor = None
        self._by_name = {}
        self._dirty = set()
        self._inflight = set()
        self._settle_id = 0
        self._changed = []
        self._changed_id = 0

    # -- Gtk.DirectoryList-like API
    def is_loading(self):
        return self.loading

    def get_error(self):
        return self.error

    def get_file(self):
        return self.file

    def set_file(self, gfile):
        self._stop()
        self.remove_all()
        self._by_name = {}
        self.file = gfile
        self.error = None
        if gfile is None:
            self.loading = False
            return
        self._cancel = Gio.Cancellable()
        try:  # watch before listing, so nothing that happens meanwhile is missed
            self._monitor = gfile.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, self._cancel)
            self._monitor.connect("changed", self._on_changed)
        except GLib.Error:
            self._monitor = None  # e.g. a remote location without change notification
        self.loading = True
        gfile.enumerate_children_async(self.attributes, Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT,
                                       self._cancel, self._on_enumerate, self._cancel)

    def _stop(self):
        if self._cancel is not None:
            self._cancel.cancel()
            self._cancel = None
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        for sid in (self._settle_id, self._changed_id):
            if sid:
                GLib.source_remove(sid)
        self._settle_id = self._changed_id = 0
        self._dirty.clear()
        self._inflight.clear()
        self._changed = []

    # -- initial listing
    def _on_enumerate(self, gfile, result, cancel):
        try:
            enum = gfile.enumerate_children_finish(result)
        except GLib.Error as e:
            self._finish_loading(cancel, e)
            return
        enum.next_files_async(BATCH, GLib.PRIORITY_DEFAULT, cancel, self._on_files, cancel)

    def _on_files(self, enum, result, cancel):
        try:
            infos = enum.next_files_finish(result)
        except GLib.Error as e:
            enum.close_async(GLib.PRIORITY_DEFAULT, None, None, None)
            self._finish_loading(cancel, e)
            return
        if cancel.is_cancelled():
            return
        if not infos:
            enum.close_async(GLib.PRIORITY_DEFAULT, None, None, None)
            self._finish_loading(cancel, None)
            return
        new = []
        for info in infos:
            name = info.get_name()
            if name in self._by_name:
                continue
            info.set_attribute_object("standard::file", self.file.get_child(name))
            self._by_name[name] = info
            new.append(info)
        self.splice(self.get_n_items(), 0, new)
        enum.next_files_async(BATCH, GLib.PRIORITY_DEFAULT, cancel, self._on_files, cancel)

    def _finish_loading(self, cancel, error):
        if cancel.is_cancelled() or cancel is not self._cancel:
            return
        if error is not None:
            self.error = error
        self.loading = False
        self._schedule_settle()  # names that changed while listing

    # -- changes
    def _on_changed(self, monitor, f, other, event):
        for g in (f, other):
            if g is None:
                continue
            parent = g.get_parent()
            if parent is not None and self.file is not None and parent.equal(self.file):
                self._dirty.add(g.get_basename())
        self._schedule_settle()

    def mark_dirty(self, names):
        """Check these names against the disk soon (e.g. after our own file operation)."""
        self._dirty.update(names)
        self._schedule_settle()

    def resync(self):
        """Compare the listed names with the folder and check the ones that differ. For
        folders whose changes are not reported (many remote ones), after our own operations."""
        if self.file is None or self.loading or self._cancel is None:
            return
        cancel = self._cancel
        self.file.enumerate_children_async("standard::name", Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_LOW,
                                           cancel, self._on_resync_enumerate, (cancel, set()))

    def _on_resync_enumerate(self, gfile, result, data):
        try:
            enum = gfile.enumerate_children_finish(result)
        except GLib.Error:
            return
        enum.next_files_async(BATCH, GLib.PRIORITY_LOW, data[0], self._on_resync_files, data)

    def _on_resync_files(self, enum, result, data):
        cancel, found = data
        try:
            infos = enum.next_files_finish(result)
        except GLib.Error:
            infos = None
            if cancel.is_cancelled():
                return
        if infos:
            found.update(i.get_name() for i in infos)
            enum.next_files_async(BATCH, GLib.PRIORITY_LOW, cancel, self._on_resync_files, data)
            return
        enum.close_async(GLib.PRIORITY_LOW, None, None, None)
        if cancel is self._cancel and infos is not None:
            self.mark_dirty(found.symmetric_difference(self._by_name))

    def _schedule_settle(self):
        if not self._settle_id and self._dirty and not self.loading:
            self._settle_id = GLib.timeout_add(SETTLE_MS, self._settle)

    def _settle(self):
        self._settle_id = 0
        if self.loading or self._cancel is None:
            return False
        for name in list(self._dirty - self._inflight):
            self._dirty.discard(name)
            self._inflight.add(name)
            child = self.file.get_child(name)
            child.query_info_async(self.attributes, Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT,
                                   self._cancel, self._on_query, (name, self._cancel))
        return False

    def _on_query(self, child, result, data):
        name, cancel = data
        if cancel.is_cancelled():
            return
        self._inflight.discard(name)
        try:
            fresh = child.query_info_finish(result)
        except GLib.Error:
            fresh = None
            if child.is_native():
                # a broken symlink fails when followed but still exists, and the listing shows it
                try:
                    fresh = child.query_info(self.attributes, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
                except GLib.Error:
                    fresh = None
        old = self._by_name.get(name)
        if fresh is None:
            if old is not None:
                del self._by_name[name]
                found, pos = self.find(old)
                if found:
                    self.remove(pos)
        else:
            fresh.set_attribute_object("standard::file", child)
            if old is None:
                self._by_name[name] = fresh
                self.append(fresh)
            else:
                fresh.copy_into(old)  # in place: keeps the row's selection and position
                self._changed.append(old)
                if not self._changed_id:
                    self._changed_id = GLib.idle_add(self._emit_changed)
        if name in self._dirty:
            self._schedule_settle()  # changed again while we were looking

    def _emit_changed(self):
        self._changed_id = 0
        changed, self._changed = self._changed, []
        if changed:
            self.emit("infos-changed", changed)
        return False

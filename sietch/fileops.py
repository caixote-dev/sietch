"""File operations (copy/move/trash/delete/rename/create) with progress, conflict
resolution, undo and clipboard interoperability (x-special/gnome-copied-files).

Long operations run in worker threads using synchronous GIO calls, so they work
for local files and GVfs locations (SMB, SFTP, ...) alike.
"""

import threading
import time

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from . import util

NOFOLLOW = Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS
Q = Gio.FileQueryInfoFlags.NONE
# Progress counts each file as its bytes plus this much: creating many small files is slow
# per file, so a bar based on bytes alone sits near 100% while they are still being copied.
FILE_COST = 128 * 1024


class Job(GObject.Object):
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "finished": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, title):
        super().__init__()
        self.title = title
        self.status = "Preparing…"
        self.fraction = -1.0
        self.count = None          # (done, total) items, when known
        self.started = time.monotonic()
        self.cancellable = Gio.Cancellable()
        self.errors = []
        self.done = False
        self._last_emit = 0

    def update(self, status=None, fraction=None, force=False, count=None):
        """Thread-safe progress update (throttled). count is (done, total) items."""
        now = time.monotonic()
        if not force and now - self._last_emit < 0.1:
            if status is not None:
                self.status = status
            if fraction is not None:
                self.fraction = fraction
            if count is not None:
                self.count = count
            return
        self._last_emit = now

        def apply():
            if status is not None:
                self.status = status
            if fraction is not None:
                self.fraction = fraction
            if count is not None:
                self.count = count
            self.emit("changed")
            return False
        GLib.idle_add(apply)

    def cancel(self):
        self.cancellable.cancel()


class Conflict:
    REPLACE, SKIP, KEEP_BOTH, CANCEL = "replace", "skip", "keep", "cancel"


class FileOps(GObject.Object):
    __gsignals__ = {
        "job-added": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "job-removed": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "undo-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "progress-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),  # any job changed
        # an operation finished: open folders re-check their listing, as change
        # notification is missing for many remote folders
        "finished": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    SHOW_AFTER = 0.4  # seconds; quicker jobs never flash a progress bar

    def __init__(self):
        super().__init__()
        self.jobs = []
        self.undo_stack = []
        self.clip_files = []
        self.clip_cut = False

    # ------------------------------------------------------------ job plumbing
    def _run(self, title, window, worker, on_done=None):
        job = Job(title)
        self.jobs.append(job)
        job.connect("changed", lambda j: self.emit("progress-changed"))
        self.emit("job-added", job)
        GLib.timeout_add(int(self.SHOW_AFTER * 1000) + 20,
                         lambda: (not job.done and self.emit("progress-changed")) and False)

        def thread_main():
            result = None
            try:
                result = worker(job)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    job.errors.append(e.message)
            except Exception as e:  # pragma: no cover - defensive
                job.errors.append(str(e))
            GLib.idle_add(finish, result)

        def finish(result):
            job.done = True
            self.jobs.remove(job)
            job.emit("finished")
            self.emit("job-removed", job)
            self.emit("progress-changed")
            self.emit("finished")
            if job.errors:
                body = "\n".join(job.errors[:8])
                if len(job.errors) > 8:
                    body += f"\n…and {len(job.errors) - 8} more"
                util.show_error(_alive(window), f"{title}: some items failed", body)
            if on_done:
                on_done(result)
            return False

        threading.Thread(target=thread_main, daemon=True, name="sietch-job").start()
        return job

    def summary(self):
        """What the status bar shows for the running jobs, or None:
        (text, fraction or -1 to pulse, number of jobs)."""
        now = time.monotonic()
        jobs = [j for j in self.jobs if not j.done and now - j.started >= self.SHOW_AFTER]
        if not jobs:
            return None
        if len(jobs) == 1:
            j = jobs[0]
            parts = [j.title]
            if j.count is not None and j.count[1]:
                parts.append(f"{j.count[0]} of {j.count[1]} file{'s' if j.count[1] != 1 else ''}")
            elif j.status:
                parts.append(j.status)
            fraction = j.fraction
        else:
            parts = [f"{len(jobs)} operations"]
            counts = [j.count for j in jobs if j.count is not None and j.count[1]]
            if counts:
                done, total = sum(c[0] for c in counts), sum(c[1] for c in counts)
                parts.append(f"{done} of {total} files")
            known = [j.fraction for j in jobs if j.fraction >= 0]
            fraction = sum(known) / len(jobs) if known else -1.0
        if fraction >= 0:
            parts.append(f"{int(fraction * 100)}%")
        return " · ".join(parts), fraction, len(jobs)

    def cancel_all(self):
        for j in list(self.jobs):
            j.cancel()

    def _push_undo(self, record, window, message):
        if record:
            self.undo_stack.append(record)
            del self.undo_stack[:-50]
            self.emit("undo-changed")
        win = _alive(window)
        if win is not None and message and hasattr(win, "show_toast"):
            win.show_toast(message, undo=bool(record))

    def _ask_conflict(self, job, window, src, dest, state):
        """Called from worker thread: blocks until the user decides."""
        if state.get("all"):
            return state["all"]
        event = threading.Event()
        answer = {}

        def show():
            win = _alive(window)
            dlg = Adw.AlertDialog.new(
                "File already exists",
                f"“{dest.get_basename()}” already exists in “{util.pretty_name(dest.get_parent())}”.",
            )
            dlg.add_response(Conflict.CANCEL, "Cancel")
            dlg.add_response(Conflict.SKIP, "Skip")
            dlg.add_response(Conflict.KEEP_BOTH, "Keep Both")
            dlg.add_response(Conflict.REPLACE, "Replace")
            dlg.set_response_appearance(Conflict.REPLACE, Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response(Conflict.KEEP_BOTH)
            dlg.set_close_response(Conflict.CANCEL)
            check = Gtk.CheckButton(label="Do this for all conflicts")
            dlg.set_extra_child(check)

            def resp(d, r):
                answer["r"] = r
                answer["all"] = check.get_active()
                event.set()
            dlg.connect("response", resp)
            dlg.present(win)
            return False

        GLib.idle_add(show)
        while not event.wait(0.2):
            if job.cancellable.is_cancelled():
                return Conflict.CANCEL
        r = answer.get("r", Conflict.CANCEL)
        if r == Conflict.CANCEL:
            job.cancel()
        elif answer.get("all"):
            state["all"] = r
        return r

    # ------------------------------------------------------------ copy / move
    def copy(self, sources, dest_dir, window, move=False):
        sources = [s for s in sources if s is not None]
        if not sources:
            return
        verb = "Moving" if move else "Copying"
        title = f"{verb} {len(sources)} item{'s' if len(sources) != 1 else ''}"

        def worker(job):
            state = {}
            record = []
            total = files = 0
            counted = not move or not util.same_filesystem(sources[0], dest_dir)
            if counted:
                job.update(status="Counting…", force=True)
                for s in sources:
                    size, n = _tree_count(s, job.cancellable)
                    total += size
                    files += n
            else:
                files = len(sources)  # same-disk move: each item is a quick rename
            progress = {"done": 0, "total": max(total + files * FILE_COST, 1), "files": 0, "nfiles": files, "counted": counted}
            job.update(fraction=0.0, count=(0, files), force=True)
            for i, src in enumerate(sources):
                if job.cancellable.is_cancelled():
                    break
                if not counted:
                    job.update(fraction=i / len(sources), count=(i, files))
                dest = dest_dir.get_child(src.get_basename())
                if src.equal(dest):
                    if move:
                        continue
                    dest = _copy_name(dest_dir, src.get_basename())
                if dest.has_prefix(src) or dest.equal(src):
                    job.errors.append(f"Cannot put “{src.get_basename()}” inside itself.")
                    continue
                job.update(status=src.get_basename())
                try:
                    if move:
                        res = self._move_one(job, window, src, dest, state, progress)
                        if res is not None:
                            record.append(res)
                    else:
                        created = self._copy_rec(job, window, src, dest, state, progress)
                        if created is not None:
                            record.append(created)
                except GLib.Error as e:
                    if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                        break
                    job.errors.append(f"{src.get_basename()}: {e.message}")
            if not counted:
                job.update(fraction=1.0, count=(files, files), force=True)
            return ("move", record) if move else ("copy", record)

        def done(result):
            kind, record = result if result else (None, [])
            if record:
                n = len(record)
                msg = f"{'Moved' if move else 'Copied'} {n} item{'s' if n != 1 else ''}"
                self._push_undo((kind, record), window, msg)

        return self._run(title, window, worker, done)

    def _move_one(self, job, window, src, dest, state, progress):
        if dest.query_exists(job.cancellable):
            src_dir = _is_dir(src)
            if src_dir and _is_dir(dest):
                # merge directories: move children, then remove empty source
                self._merge_move(job, window, src, dest, state, progress)
                return None
            choice = self._ask_conflict(job, window, src, dest, state)
            if choice in (Conflict.SKIP, Conflict.CANCEL):
                return None
            if choice == Conflict.KEEP_BOTH:
                dest = util.unique_child(dest.get_parent(), dest.get_basename())
            elif choice == Conflict.REPLACE and _is_dir(dest):
                _delete_rec(dest, job.cancellable)
        flags = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.ALL_METADATA
        if dest.query_exists(None):
            flags |= Gio.FileCopyFlags.OVERWRITE
        size = 0
        if progress.get("counted"):  # moving to another disk copies the bytes: report them
            try:
                info = src.query_info("standard::type,standard::size", NOFOLLOW, job.cancellable)
                size = info.get_size() if info.get_file_type() != Gio.FileType.DIRECTORY else 0
            except GLib.Error:
                pass
        base = progress["done"]

        def on_progress(current, total, *_):
            if progress.get("counted"):
                job.update(fraction=min(1.0, (base + current) / progress["total"]))
        try:
            src.move(dest, flags, job.cancellable, on_progress, None)
            if progress.get("counted") and not _is_dir(dest):
                progress["done"] += size + FILE_COST
                progress["files"] += 1
                job.update(fraction=min(1.0, progress["done"] / progress["total"]),
                           count=(progress["files"], progress["nfiles"]))
            return (src, dest)
        except GLib.Error as e:
            if not (e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.WOULD_RECURSE)
                    or e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED)
                    or e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.WOULD_MERGE)):
                raise
        # cross-device directory move: copy then delete
        self._copy_rec(job, window, src, dest, state, progress)
        if not job.cancellable.is_cancelled():
            _delete_rec(src, job.cancellable)
        return (src, dest)

    def _merge_move(self, job, window, src, dest, state, progress):
        for child in _children(src, job.cancellable):
            self._move_one(job, window, child, dest.get_child(child.get_basename()), state, progress)
        try:
            src.delete(job.cancellable)
        except GLib.Error:
            pass

    def _copy_rec(self, job, window, src, dest, state, progress):
        """Copy src to dest. Returns dest if a new top-level item was created."""
        if job.cancellable.is_cancelled():
            return None
        info = src.query_info("standard::type,standard::size,standard::is-symlink", NOFOLLOW, job.cancellable)
        is_directory = info.get_file_type() == Gio.FileType.DIRECTORY and not info.get_is_symlink()
        created = dest
        if dest.query_exists(job.cancellable):
            if is_directory and _is_dir(dest):
                created = None  # merging into existing folder
            else:
                choice = self._ask_conflict(job, window, src, dest, state)
                if choice in (Conflict.SKIP, Conflict.CANCEL):
                    return None
                if choice == Conflict.KEEP_BOTH:
                    dest = util.unique_child(dest.get_parent(), dest.get_basename())
                    created = dest
                elif choice == Conflict.REPLACE and _is_dir(dest) != is_directory:
                    _delete_rec(dest, job.cancellable)
        if is_directory:
            if not dest.query_exists(None):
                dest.make_directory(job.cancellable)
            for child in _children(src, job.cancellable):
                try:
                    self._copy_rec(job, window, child, dest.get_child(child.get_basename()), state, progress)
                except GLib.Error as e:
                    if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                        raise
                    job.errors.append(f"{child.get_basename()}: {e.message}")
            return created
        base = progress["done"]

        def on_progress(current, total, *_):
            job.update(fraction=min(1.0, (base + current) / progress["total"]))

        flags = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.ALL_METADATA | Gio.FileCopyFlags.OVERWRITE
        try:
            src.copy(dest, flags, job.cancellable, on_progress, None)
        except GLib.Error as e:
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED) or "metadata" in e.message.lower():
                src.copy(dest, Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.OVERWRITE,
                         job.cancellable, on_progress, None)
            else:
                raise
        progress["done"] += info.get_size() + FILE_COST
        progress["files"] = progress.get("files", 0) + 1
        job.update(fraction=min(1.0, progress["done"] / progress["total"]),
                   count=(progress["files"], progress.get("nfiles", 0)))
        return created

    # ------------------------------------------------------------ trash / delete
    def trash(self, files, window):
        files = list(files)
        if not files:
            return

        def worker(job):
            trashed, failed = [], []
            for i, f in enumerate(files):
                if job.cancellable.is_cancelled():
                    break
                job.update(status=f.get_basename(), fraction=i / len(files), count=(i, len(files)))
                path = f.get_path()
                try:
                    f.trash(job.cancellable)
                    trashed.append(path or f.get_uri())
                except GLib.Error as e:
                    if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                        break
                    failed.append((f, e.message))
            return trashed, failed

        def done(result):
            trashed, failed = result or ([], [])
            if trashed:
                n = len(trashed)
                self._push_undo(("trash", trashed), window,
                                f"Moved {n} item{'s' if n != 1 else ''} to Trash")
            if failed:
                self._offer_delete(failed, window)

        self._run(f"Moving {len(files)} item{'s' if len(files) != 1 else ''} to Trash", window, worker, done)

    def _offer_delete(self, failed, window):
        names = "\n".join(f"• {f.get_basename()}: {msg}" for f, msg in failed[:6])
        dlg = Adw.AlertDialog.new("Cannot move to Trash",
                                  f"{names}\n\nDelete these items permanently instead?")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete Permanently")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda d, r: r == "delete" and self._delete_now([f for f, _ in failed], window))
        dlg.present(_alive(window))

    def delete(self, files, window):
        files = list(files)
        if not files:
            return
        n = len(files)
        what = f"“{files[0].get_basename()}”" if n == 1 else f"{n} items"
        dlg = Adw.AlertDialog.new(f"Permanently delete {what}?",
                                  "Deleted items cannot be restored.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda d, r: r == "delete" and self._delete_now(files, window))
        dlg.present(_alive(window))

    def _delete_now(self, files, window):
        def worker(job):
            for i, f in enumerate(files):
                if job.cancellable.is_cancelled():
                    break
                job.update(status=f.get_basename(), fraction=i / len(files), count=(i, len(files)))
                try:
                    _delete_rec(f, job.cancellable)
                except GLib.Error as e:
                    if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                        break
                    job.errors.append(f"{f.get_basename()}: {e.message}")

        self._run(f"Deleting {len(files)} item{'s' if len(files) != 1 else ''}", window, worker)

    def empty_trash(self, window):
        dlg = Adw.AlertDialog.new("Empty Trash?", "All items in the Trash will be permanently deleted.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("empty", "Empty Trash")
        dlg.set_response_appearance("empty", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_close_response("cancel")

        def resp(d, r):
            if r != "empty":
                return
            trash = Gio.File.new_for_uri("trash:///")

            def worker(job):
                for child in _children(trash, job.cancellable):
                    try:
                        child.delete(job.cancellable)  # trash backend deletes recursively
                    except GLib.Error as e:
                        job.errors.append(f"{child.get_basename()}: {e.message}")
            self._run("Emptying Trash", window, worker)
        dlg.connect("response", resp)
        dlg.present(_alive(window))

    def restore(self, trash_files, window):
        """Restore items from trash:/// to their original location."""
        def worker(job):
            restored = []
            for f in trash_files:
                try:
                    info = f.query_info("trash::orig-path", Q, None)
                    orig = info.get_attribute_byte_string("trash::orig-path")
                    if not orig:
                        continue
                    dest = Gio.File.new_for_path(orig)
                    parent = dest.get_parent()
                    if parent and not parent.query_exists(None):
                        parent.make_directory_with_parents(None)
                    if dest.query_exists(None):
                        dest = util.unique_child(parent, dest.get_basename())
                    f.move(dest, Gio.FileCopyFlags.NONE, job.cancellable, None)
                    restored.append(dest)
                except GLib.Error as e:
                    job.errors.append(f"{f.get_basename()}: {e.message}")
            return restored

        self._run("Restoring from Trash", window, worker,
                  lambda r: r and _alive(window) and _alive(window).show_toast(
                      f"Restored {len(r)} item{'s' if len(r) != 1 else ''}"))

    # ------------------------------------------------------------ create / rename
    def rename(self, gfile, new_name, window):
        try:
            new_file = gfile.set_display_name(new_name, None)
        except GLib.Error as e:
            util.show_error(window, "Rename failed", e.message)
            return None
        self._push_undo(("rename", new_file, gfile.get_basename()), window, None)
        self.emit("finished")
        return new_file

    def new_folder(self, parent, name, window):
        target = parent.get_child(name)
        try:
            target.make_directory(None)
        except GLib.Error as e:
            util.show_error(window, "Could not create folder", e.message)
            return None
        self._push_undo(("create", target), window, None)
        self.emit("finished")
        return target

    def new_file(self, parent, name, window, template=None):
        target = parent.get_child(name)
        try:
            if template is not None:
                template.copy(target, Gio.FileCopyFlags.NONE, None, None, None)
            else:
                target.create(Gio.FileCreateFlags.NONE, None).close(None)
        except GLib.Error as e:
            util.show_error(window, "Could not create file", e.message)
            return None
        self._push_undo(("create", target), window, None)
        self.emit("finished")
        return target

    # ------------------------------------------------------------ undo
    def can_undo(self):
        return bool(self.undo_stack)

    def undo(self, window):
        if not self.undo_stack:
            return
        record = self.undo_stack.pop()
        self.emit("undo-changed")
        self._undo(record, window)
        self.emit("finished")  # the quick undos run here; the others emit again when done

    def _undo(self, record, window):
        kind = record[0]
        if kind == "rename":
            _, new_file, old_name = record
            try:
                new_file.set_display_name(old_name, None)
                _alive(window) and _alive(window).show_toast("Rename undone")
            except GLib.Error as e:
                util.show_error(window, "Undo failed", e.message)
        elif kind == "create":
            try:
                record[1].trash(None)
                _alive(window) and _alive(window).show_toast(f"“{record[1].get_basename()}” moved to Trash")
            except GLib.Error as e:
                util.show_error(window, "Undo failed", e.message)
        elif kind == "copy":
            def worker(job):
                for f in record[1]:
                    try:
                        f.trash(job.cancellable)
                    except GLib.Error as e:
                        job.errors.append(f"{f.get_basename()}: {e.message}")
            self._run("Undoing copy", window, worker,
                      lambda r: _alive(window) and _alive(window).show_toast("Copy undone (copies moved to Trash)"))
        elif kind == "move":
            def worker(job):
                for orig, new in reversed(record[1]):
                    try:
                        new.move(orig, Gio.FileCopyFlags.NOFOLLOW_SYMLINKS, job.cancellable, None)
                    except GLib.Error as e:
                        job.errors.append(f"{new.get_basename()}: {e.message}")
            self._run("Undoing move", window, worker,
                      lambda r: _alive(window) and _alive(window).show_toast("Move undone"))
        elif kind == "trash":
            originals = set(record[1])

            def worker(job):
                trash = Gio.File.new_for_uri("trash:///")
                best = {}
                e = trash.enumerate_children("standard::name,trash::orig-path,trash::deletion-date", Q, None)
                for info in e:
                    orig = info.get_attribute_byte_string("trash::orig-path")
                    if orig in originals:
                        date = info.get_attribute_string("trash::deletion-date") or ""
                        if orig not in best or date > best[orig][0]:
                            best[orig] = (date, trash.get_child(info.get_name()))
                for orig, (_, tf) in best.items():
                    dest = Gio.File.new_for_path(orig)
                    try:
                        if dest.query_exists(None):
                            dest = util.unique_child(dest.get_parent(), dest.get_basename())
                        tf.move(dest, Gio.FileCopyFlags.NONE, job.cancellable, None)
                    except GLib.Error as err:
                        job.errors.append(f"{dest.get_basename()}: {err.message}")
            self._run("Restoring from Trash", window, worker,
                      lambda r: _alive(window) and _alive(window).show_toast("Restored from Trash"))

    # ------------------------------------------------------------ clipboard
    def set_clipboard(self, display, files, cut):
        self.clip_files = list(files)
        self.clip_cut = cut
        uris = [f.get_uri() for f in files]
        gnome = ("cut" if cut else "copy") + "\n" + "\n".join(uris)
        uri_list = "\r\n".join(uris) + "\r\n"
        plain = "\n".join(f.get_path() or f.get_uri() for f in files)
        provider = Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_bytes("x-special/gnome-copied-files", GLib.Bytes.new(gnome.encode())),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uri_list.encode())),
            Gdk.ContentProvider.new_for_bytes("text/plain;charset=utf-8", GLib.Bytes.new(plain.encode())),
        ])
        display.get_clipboard().set_content(provider)

    def read_clipboard(self, display, callback):
        """callback(files, cut)"""
        clipboard = display.get_clipboard()
        if clipboard.is_local() and self.clip_files:
            callback(list(self.clip_files), self.clip_cut)
            return
        formats = clipboard.get_formats()
        mimes = [m for m in ("x-special/gnome-copied-files", "text/uri-list") if formats.contain_mime_type(m)]
        if not mimes:
            callback([], False)
            return

        def on_read(cb, res):
            try:
                stream, mime = cb.read_finish(res)
            except GLib.Error:
                callback([], False)
                return
            out = Gio.MemoryOutputStream.new_resizable()

            def spliced(o, r):
                try:
                    o.splice_finish(r)
                except GLib.Error:
                    callback([], False)
                    return
                data = o.steal_as_bytes().get_data().decode("utf-8", "replace")
                lines = [l.strip() for l in data.replace("\r", "").split("\n") if l.strip()]
                cut = False
                if mime == "x-special/gnome-copied-files" and lines and lines[0] in ("cut", "copy"):
                    cut = lines[0] == "cut"
                    lines = lines[1:]
                files = [Gio.File.new_for_uri(l) for l in lines if not l.startswith("#")]
                callback(files, cut)
            out.splice_async(stream, Gio.OutputStreamSpliceFlags.CLOSE_SOURCE | Gio.OutputStreamSpliceFlags.CLOSE_TARGET,
                             GLib.PRIORITY_DEFAULT, None, spliced)

        clipboard.read_async(mimes, GLib.PRIORITY_DEFAULT, None, on_read)

    def paste(self, display, dest_dir, window):
        def got(files, cut):
            if not files:
                return
            self.copy(files, dest_dir, window, move=cut)
            if cut:
                self.clip_files = []
                display.get_clipboard().set_content(None)
        self.read_clipboard(display, got)


# ---------------------------------------------------------------- helpers

def _alive(window):
    if window is None:
        return None
    try:
        return window if window.get_visible() else None
    except Exception:
        return None


def _is_dir(f):
    try:
        return f.query_file_type(NOFOLLOW, None) == Gio.FileType.DIRECTORY
    except GLib.Error:
        return False


def _children(f, cancellable):
    out = []
    enum = f.enumerate_children("standard::name", NOFOLLOW, cancellable)
    while True:
        info = enum.next_file(cancellable)
        if info is None:
            break
        out.append(f.get_child(info.get_name()))
    enum.close(None)
    return out


def _tree_count(f, cancellable):
    """(bytes, files) under f; a folder itself is not counted as a file."""
    try:
        info = f.query_info("standard::type,standard::size,standard::is-symlink", NOFOLLOW, cancellable)
    except GLib.Error:
        return 0, 0
    if info.get_file_type() != Gio.FileType.DIRECTORY or info.get_is_symlink():
        return info.get_size(), 1
    size = n = 0
    try:
        enum = f.enumerate_children("standard::name,standard::type,standard::size,standard::is-symlink",
                                    NOFOLLOW, cancellable)
        for ci in enum:
            if cancellable.is_cancelled():
                break
            if ci.get_file_type() == Gio.FileType.DIRECTORY and not ci.get_is_symlink():
                s2, n2 = _tree_count(f.get_child(ci.get_name()), cancellable)
                size += s2
                n += n2
            else:
                size += ci.get_size()
                n += 1
    except GLib.Error:
        pass
    return size, n


def tree_stats(f, cancellable):
    """Return (bytes, files, folders) for f recursively."""
    size = files = folders = 0
    stack = [f]
    while stack:
        if cancellable and cancellable.is_cancelled():
            break
        cur = stack.pop()
        try:
            enum = cur.enumerate_children("standard::name,standard::type,standard::size,standard::is-symlink",
                                          NOFOLLOW, cancellable)
            for ci in enum:
                if ci.get_file_type() == Gio.FileType.DIRECTORY and not ci.get_is_symlink():
                    folders += 1
                    stack.append(cur.get_child(ci.get_name()))
                else:
                    files += 1
                    size += ci.get_size()
        except GLib.Error:
            continue
    return size, files, folders


def _delete_rec(f, cancellable):
    info = f.query_info("standard::type,standard::is-symlink", NOFOLLOW, cancellable)
    if info.get_file_type() == Gio.FileType.DIRECTORY and not info.get_is_symlink():
        for child in _children(f, cancellable):
            _delete_rec(child, cancellable)
    f.delete(cancellable)


def _copy_name(parent, name):
    stem, ext = util.split_ext(name)
    candidate = parent.get_child(f"{stem} (copy){ext}")
    i = 2
    while candidate.query_exists(None):
        candidate = parent.get_child(f"{stem} (copy {i}){ext}")
        i += 1
    return candidate

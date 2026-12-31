#!/usr/bin/env python3
"""End-to-end smoke test. Runs Sietch against a throwaway folder and config,
drives it from code, and checks the results.

    GDK_BACKEND=broadway python3 tests/smoke_test.py      # or under any display
"""

import os
import shutil
import sys
import tempfile
import traceback
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_base = os.path.join(os.path.expanduser("~"), ".cache")  # not tmpfs, so Trash works
os.makedirs(_base, exist_ok=True)
TMP = tempfile.mkdtemp(prefix="sietch-test-", dir=_base)
os.environ["SIETCH_CONFIG_DIR"] = os.path.join(TMP, "cfg")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from sietch.app import SietchApp  # noqa: E402
from sietch import util  # noqa: E402

WORK = os.path.join(TMP, "work")
os.makedirs(os.path.join(WORK, "sub", "deep"))
os.makedirs(os.path.join(WORK, ".hidden_dir"))
with open(os.path.join(WORK, ".readme.MD"), "w") as fh:
    fh.write("# Header Title\n\nHello **world**\n")
with open(os.path.join(WORK, "footer.md"), "w") as fh:
    fh.write("footer text")
with open(os.path.join(WORK, "help.md"), "w") as fh:
    fh.write("# Help\n\nSee [usage](sub/usage.md#install-steps).\n")
with open(os.path.join(WORK, "sub", "usage.md"), "w") as fh:
    fh.write("# Usage\n\n" + "filler\n\n" * 80 + "## Install steps\n\nDo it.\n\n" + "more\n\n" * 80)
with open(os.path.join(WORK, "a.txt"), "w") as fh:
    fh.write("alpha")
with open(os.path.join(WORK, "sub", "deep", "needle.txt"), "w") as fh:
    fh.write("x")
with zipfile.ZipFile(os.path.join(WORK, "pack.zip"), "w") as zf:
    zf.writestr("pack/inner.txt", "inner")

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name, flush=True)


def wait(seconds):
    """Spin the main loop for a while."""
    ctx = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + int(seconds * 1e6)
    while GLib.get_monotonic_time() < end:
        ctx.iteration(False)
        GLib.usleep(5000)


def names(view):
    return [view.sort_model.get_item(i).get_name() for i in range(view.sort_model.get_n_items())]


def select(view, name):
    for i in range(view.sort_model.get_n_items()):
        if view.sort_model.get_item(i).get_name() == name:
            view.selection.select_item(i, True)
            return True
    return False


def _menu_labels(menu):
    out = []
    for i in range(menu.get_n_items()):
        label = menu.get_item_attribute_value(i, "label", GLib.VariantType.new("s"))
        if label is not None:
            out.append(label.get_string())
        for link in ("section", "submenu"):
            sub = menu.get_item_link(i, link)
            if sub is not None:
                out.extend(_menu_labels(sub))
    return out


def _walk(widget):
    stack = [widget]
    while stack:
        w = stack.pop()
        yield w
        child = w.get_first_child()
        while child:
            stack.append(child)
            child = child.get_next_sibling()


def _all_text(widget):
    out = []
    stack = [widget]
    while stack:
        w = stack.pop()
        if isinstance(w, Gtk.Label):
            out.append(w.get_text())
        child = w.get_first_child()
        while child:
            stack.append(child)
            child = child.get_next_sibling()
    return " ".join(out)


def run_tests(app):
    try:
        win = app.get_windows()[0]
        view = win.current()
        wait(1.5)
        cfg = app.config

        n = names(view)
        check("lists files", "a.txt" in n and "sub" in n)
        check("hidden files hidden by default", ".hidden_dir" not in n)
        check("folders first", n.index("sub") < n.index("a.txt"))
        check("header readme found (hidden, case-insensitive)", view.header_panel.get_visible())
        check("footer found", view.footer_panel.get_visible())
        check("header shows no file name", "readme" not in _all_text(view.header_panel).lower())

        win.activate_action("win.show-hidden", None)
        wait(0.3)
        check("show hidden toggles via action", cfg.get("show_hidden") and ".hidden_dir" in names(view))
        win.activate_action("win.show-hidden", None)
        wait(0.3)

        win.activate_action("win.show-preview", None)
        wait(0.3)
        check("preview pane toggles", view.side.get_visible() and cfg.get("show_preview"))
        select(view, "a.txt")
        wait(0.5)
        check("preview shows text", view.preview.stack.get_visible_child_name() == "text")
        win.activate_action("win.show-preview", None)

        # sort
        cfg.set("sort_column", "size")
        cfg.set("sort_desc", True)
        wait(0.3)
        col = view.columnview.get_sorter().get_primary_sort_column()
        check("sort by size via config", col is not None and col.get_id() == "size")
        cfg.set("sort_column", "name")
        cfg.set("sort_desc", False)

        # view modes
        for mode in ("list", "icons", "large", "details"):
            win.activate_action("win.view-mode", GLib.Variant("s", mode))
            wait(0.2)
        check("view modes switch", view.view_stack.get_visible_child_name() == "details")

        # filter search
        win.search.set_text("a.t")
        wait(0.5)
        check("filter search", names(view) == ["a.txt"])
        win.recursive_btn.set_active(True)
        win.search.set_text("needle")
        wait(1.5)
        check("recursive search", names(view) == ["needle.txt"])
        win.search.set_text("")
        win.recursive_btn.set_active(False)
        wait(0.5)
        check("search cleared", "sub" in names(view))

        # new folder / file
        loc = view.location
        app.fileops.new_folder(loc, "Made", win)
        app.fileops.new_file(loc, "made.txt", win)
        wait(0.8)
        check("new folder + file", "Made" in names(view) and "made.txt" in names(view))

        # copy, conflict-free paste into same folder makes "(copy)"
        app.fileops.copy([loc.get_child("a.txt")], loc, win)
        wait(1.0)
        check("copy into same folder", "a (copy).txt" in names(view))

        # move + undo
        app.fileops.copy([loc.get_child("made.txt")], loc.get_child("Made"), win, move=True)
        wait(1.0)
        check("move", os.path.exists(os.path.join(WORK, "Made", "made.txt")))
        app.fileops.undo(win)
        wait(1.0)
        check("undo move", os.path.exists(os.path.join(WORK, "made.txt")))

        # rename + undo
        app.fileops.rename(loc.get_child("made.txt"), "renamed.txt", win)
        wait(0.3)
        check("rename", os.path.exists(os.path.join(WORK, "renamed.txt")))
        app.fileops.undo(win)
        wait(0.3)
        check("undo rename", os.path.exists(os.path.join(WORK, "made.txt")))

        # trash + undo (only if trash works here)
        app.fileops.trash([loc.get_child("made.txt")], win)
        wait(1.0)
        trashed = not os.path.exists(os.path.join(WORK, "made.txt"))
        check("trash", trashed)
        if trashed:
            app.fileops.undo(win)
            wait(1.5)
            check("undo trash", os.path.exists(os.path.join(WORK, "made.txt")))

        # copy to / move to
        from gi.repository import Adw
        with open(os.path.join(WORK, "ct.txt"), "w") as fh:
            fh.write("ct")
        for _ in range(50):
            wait(0.1)
            if "ct.txt" in names(view):
                break
        view.selection.unselect_all()
        select(view, "ct.txt")
        labels = _menu_labels(win.build_item_menu(view))
        check("context menu has Copy To / Move To", "Copy To" in labels and "Move To" in labels
              and labels.count("Choose Folder…") == 2)
        sub_uri = Gio.File.new_for_path(os.path.join(WORK, "sub")).get_uri()
        win.activate_action("win.copy-to", GLib.Variant("s", sub_uri))
        wait(1.0)
        check("copy to folder", os.path.exists(os.path.join(WORK, "sub", "ct.txt"))
              and os.path.exists(os.path.join(WORK, "ct.txt")))
        check("destination remembered", cfg.get("recent_destinations")[0] == sub_uri)
        deep_uri = Gio.File.new_for_path(os.path.join(WORK, "sub", "deep")).get_uri()
        view.selection.unselect_all()
        select(view, "ct.txt")
        win.activate_action("win.move-to", GLib.Variant("s", deep_uri))
        wait(1.0)
        check("move to folder", os.path.exists(os.path.join(WORK, "sub", "deep", "ct.txt"))
              and not os.path.exists(os.path.join(WORK, "ct.txt")))
        view.selection.unselect_all()
        select(view, "a.txt")
        check("recent destinations offered", any("deep" in label for label in _menu_labels(win.build_item_menu(view))))
        view.selection.unselect_all()
        select(view, "sub")
        win._transfer(view.selected_files(), Gio.File.new_for_path(os.path.join(WORK, "sub", "deep")), True)
        wait(0.5)
        check("refuses moving a folder into itself", os.path.isdir(os.path.join(WORK, "sub", "deep")))
        split = next((w for w in _walk(win) if isinstance(w, Adw.SplitButton)), None)
        check("new tab button offers New Window",
              split is not None and "New Window" in _menu_labels(split.get_menu_model()))
        n_windows = len(app.get_windows())
        win.activate_action("win.new-window", None)
        wait(0.8)
        check("new window opens", len(app.get_windows()) == n_windows + 1)
        for w in app.get_windows():
            if w is not win:
                w.close()
        wait(0.3)

        # drag and drop: a plain drop copies, Shift moves, and the cursor says the same
        from gi.repository import Gdk
        from sietch.folderview import drop_action, make_drop_target, perform_drop
        with open(os.path.join(WORK, "dnd.txt"), "w") as fh:
            fh.write("d")
        check("plain drop action is copy", drop_action() == Gdk.DragAction.COPY)
        t = make_drop_target()
        shown = t.emit("motion", 5.0, 5.0)
        check("drop cursor shows copy", shown == Gdk.DragAction.COPY)
        perform_drop(win, t, [Gio.File.new_for_path(os.path.join(WORK, "dnd.txt"))],
                     Gio.File.new_for_path(os.path.join(WORK, "sub")))
        wait(1.0)
        check("plain drop copies on the same disk", os.path.exists(os.path.join(WORK, "sub", "dnd.txt"))
              and os.path.exists(os.path.join(WORK, "dnd.txt")))
        t._sietch_action = Gdk.DragAction.MOVE  # as if Shift was held during the drag
        perform_drop(win, t, [Gio.File.new_for_path(os.path.join(WORK, "dnd.txt"))],
                     Gio.File.new_for_path(os.path.join(WORK, "sub", "deep")))
        wait(1.0)
        check("shift drop moves", os.path.exists(os.path.join(WORK, "sub", "deep", "dnd.txt"))
              and not os.path.exists(os.path.join(WORK, "dnd.txt")))

        # status-bar progress for file operations
        from sietch.fileops import Job
        ops = app.fileops
        check("no progress shown when idle", ops.summary() is None and not view.job_box.get_visible())
        j = Job("Copying 3 items")
        j.started -= 5
        j.fraction, j.count = 0.42, (12, 40)
        ops.jobs.append(j)
        ops.emit("progress-changed")
        check("progress text: what, files done, percent",
              ops.summary()[0] == "Copying 3 items · 12 of 40 files · 42%")
        check("progress bar in the status bar", view.job_box.get_visible()
              and abs(view.job_bar.get_fraction() - 0.42) < 1e-6)
        fresh = Job("Moving 1 item")
        ops.jobs.append(fresh)
        check("quick jobs are not shown", ops.summary()[2] == 1)
        ops.jobs.remove(fresh)
        ops.jobs.remove(j)
        ops.emit("progress-changed")
        check("progress hidden when done", not view.job_box.get_visible())

        # archive extract
        from sietch import archive
        archive.extract(app.fileops, [loc.get_child("pack.zip")], win)
        wait(1.0)
        check("extract zip (single folder flattened)", os.path.exists(os.path.join(WORK, "pack", "inner.txt")))
        archive.compress(app.fileops, [loc.get_child("sub")], loc.get_child("sub.tar.gz"), "tar.gz", win)
        wait(1.0)
        check("compress tar.gz", os.path.exists(os.path.join(WORK, "sub.tar.gz")))

        # a folder without change notification (as many remote ones) still shows our own operations
        view.dirlist._monitor.cancel()
        app.fileops.new_folder(loc, "unwatched", win)
        wait(0.5)
        check("own operation shows without change notification", "unwatched" in names(view))
        view.reload()
        wait(0.5)

        # a folder created and renamed at once froze Gtk.DirectoryList (GTK 4.18); FolderList copes
        before = view.dirlist_replacements
        os.makedirs(os.path.join(WORK, "quick"))
        os.rename(os.path.join(WORK, "quick"), os.path.join(WORK, "quick2"))
        with open(os.path.join(WORK, "after-stall.txt"), "w") as fh:
            fh.write("x")
        for _ in range(80):
            wait(0.1)
            if "after-stall.txt" in names(view) and "quick2" in names(view):
                break
        check("listing recovers from GTK directory-list stall",
              "after-stall.txt" in names(view) and "quick2" in names(view))
        print(f"   (directory list replaced {view.dirlist_replacements - before} time(s))")
        with open(os.path.join(WORK, "after-recovery.txt"), "w") as fh:
            fh.write("x")
        for _ in range(30):
            wait(0.1)
            if "after-recovery.txt" in names(view):
                break
        check("new list keeps watching", "after-recovery.txt" in names(view))
        for n in ("after-stall.txt", "after-recovery.txt"):
            os.remove(os.path.join(WORK, n))
        os.rmdir(os.path.join(WORK, "quick2"))
        wait(0.5)

        # navigation & tabs
        view.navigate(loc.get_child("sub"))
        wait(0.5)
        check("navigate", view.location.get_basename() == "sub" and "deep" in names(view))
        check("header hidden in folder without readme", not view.header_panel.get_visible())
        view.go_back()
        wait(0.5)
        check("back", view.location.equal(loc))
        view.go_up()
        wait(0.3)
        check("up", view.location.equal(loc.get_parent()))
        view.go_back()
        wait(0.3)
        win.activate_action("win.new-tab", None)
        wait(0.5)
        check("new tab", win.tab_view.get_n_pages() == 2)
        win.activate_action("win.close-tab", None)
        wait(0.3)
        check("close tab", win.tab_view.get_n_pages() == 1)
        win.activate_action("win.reopen-tab", None)
        wait(0.3)
        check("reopen tab", win.tab_view.get_n_pages() == 2)

        # configurable names
        cfg.set("header_names", ["footer.md"])
        wait(0.5)
        check("configurable header name", view.header_panel.get_visible() and
              view.header_panel._source_name == "footer.md")
        cfg.set("header_names", ["readme.md"])

        # header/footer background colors
        cfg.set("header_bg", "none")
        cfg.set("footer_bg", "rgba(255,0,0,0.25)")
        wait(0.2)
        css = app._dynamic_css.to_string()
        check("header bg none -> transparent", ".md-header" in css and "rgba(0,0,0,0)" in css)
        check("footer bg custom color", ".md-footer" in css and "rgba(255,0,0,0.25)" in css)
        cfg.set("header_bg", "default")
        cfg.set("footer_bg", "default")
        wait(0.2)
        check("bg default clears override", ".md-" not in app._dynamic_css.to_string())

        # clipboard roundtrip (local)
        app.fileops.set_clipboard(win.get_display(), [loc.get_child("a.txt")], False)
        got = []
        app.fileops.read_clipboard(win.get_display(), lambda files, cut: got.append((files, cut)))
        wait(0.3)
        check("clipboard", got and got[0][0][0].get_basename() == "a.txt" and not got[0][1])

        # menus build without error
        select(view, "a.txt")
        win.build_item_menu(view)
        view.selection.unselect_all()
        win.build_background_menu(view)
        check("context menus build", True)

        # Quick Access as a menu
        cfg.set("places_mode", "menu")
        wait(0.3)
        sb = win.sidebar
        check("places menu mode moves list into popover",
              sb.menu_popover.get_child() is sb.places_sw and win.places_btn.get_visible())
        cfg.set("places_mode", "panel")
        wait(0.3)
        check("places panel mode restores sidebar",
              sb.places_sw.get_parent() is sb.paned and not win.places_btn.get_visible())

        # permissions: octal display and editing
        from sietch import dialogs
        target = os.path.join(WORK, "a.txt")
        os.chmod(target, 0o644)
        content, cancel = dialogs.build_properties(win, [Gio.File.new_for_path(target)])
        entries = [w for w in _walk(content) if isinstance(w, Gtk.Entry)]
        texts = _all_text(content)
        check("octal shown", entries and entries[0].get_text() == "644" and "4+2+0 = 6" in texts)
        entries[0].set_text("750")
        entries[0].emit("activate")
        wait(0.2)
        check("octal edit applies chmod", (os.stat(target).st_mode & 0o777) == 0o750
              and "4+0+1 = 5" in _all_text(content))
        cancel.cancel()

        # custom commands: placeholder expansion and running
        from sietch import commands
        inv = commands.build_invocations("echo %f", ["/a b/x.txt", "/y.txt"], "/d")
        check("command %f runs per file, spaces safe", inv == [["echo", "/a b/x.txt"], ["echo", "/y.txt"]])
        inv = commands.build_invocations("tar -czf %d/out.tgz %F", ["/p1", "/p2"], "/d")
        check("command %F + %d", inv == [["tar", "-czf", "/d/out.tgz", "/p1", "/p2"]])
        check("command appends paths without placeholder",
              commands.build_invocations("ls -l", ["/p"], "/d") == [["ls", "-l", "/p"]])
        marker = os.path.join(WORK, "cmd-ran.txt")
        cfg.set("custom_commands", [
            {"name": "Touch marker", "command": f"sh -c 'cat \"$1\" > {marker}' _ %f", "types": "files",
             "selection": "single", "extensions": "txt", "output": "silent", "background": False},
            {"name": "Folders only", "command": "true", "types": "folders", "selection": "any",
             "extensions": "", "output": "silent", "background": True},
        ])
        win.tab_view.set_selected_page(win.tab_view.get_page(view))  # earlier steps opened other tabs
        view.selection.unselect_all()
        select(view, "a.txt")
        wait(0.2)
        labels = _menu_labels(win.build_item_menu(view))
        check("command shown for matching file", "Touch marker" in labels and "Folders only" not in labels)
        check("command offered on background", "Folders only" in _menu_labels(win.build_background_menu(view)))
        win.activate_action("win.run-command", GLib.Variant("i", 0))
        wait(1.0)
        check("command runs on selection", os.path.exists(marker) and open(marker).read() == "alpha")

        # templates folder
        tdir = os.path.join(TMP, "tmpl")
        os.makedirs(os.path.join(tdir, "Office"))
        with open(os.path.join(tdir, "Letter.md"), "w") as fh:
            fh.write("# Dear ...")
        open(os.path.join(tdir, "Office", "Sheet.csv"), "w").close()
        cfg.set("templates_dir", tdir)
        labels = [l for l, _ in commands.template_files()]
        check("templates listed incl. subfolders", labels == ["Letter", "Office/Sheet"])
        check("templates in New menu", "Letter" in _menu_labels(win._new_menu()))
        app.fileops.new_file(loc, "from-tmpl.md", win, Gio.File.new_for_path(os.path.join(tdir, "Letter.md")))
        wait(0.3)
        check("new file from template copies content",
              open(os.path.join(WORK, "from-tmpl.md")).read() == "# Dear ...")

        # slideshow
        from gi.repository import GdkPixbuf
        imgdir = os.path.join(WORK, "pics")
        os.makedirs(imgdir)
        for i, color in enumerate((0xff0000ff, 0x00ff00ff, 0x0000ffff)):
            pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 64, 48)
            pb.fill(color)
            pb.savev(os.path.join(imgdir, f"img{i}.png"), "png", [], [])
        open(os.path.join(imgdir, "notes.txt"), "w").close()
        view.navigate(Gio.File.new_for_path(imgdir))
        wait(1.0)
        check("image count", view.image_count == 3)
        check("slideshow button shown", win.slideshow_btn.get_visible() and win.lookup_action("slideshow").get_enabled())
        select(view, "img1.png")
        wait(0.2)
        check("slideshow in item menu", "View as Slideshow" in _menu_labels(win.build_item_menu(view)))
        win.activate_action("win.slideshow", None)
        wait(1.0)
        show = win._last_slideshow
        check("slideshow starts at selected image", show is not None and show.index == 1
              and show.picture.get_paintable() is not None)
        show.next()
        wait(0.5)
        check("slideshow next", show.index == 2 and show.count_label.get_text() == "3 / 3")
        show.next()
        check("slideshow stops at end without loop", show.index == 2)
        show.loop_btn.set_active(True)
        show.next()
        wait(0.3)
        check("slideshow loops", show.index == 0)
        show.close()
        view.selection.unselect_all()
        select(view, "img0.png")
        view.selection.select_item(2, False)  # img2 too (folder sorted: img0,img1,img2,notes)
        wait(0.2)
        win.activate_action("win.slideshow", None)
        wait(0.5)
        show = win._last_slideshow
        check("slideshow of selection only", show is not None and len(show.files) == 2)
        check("slideshow fullscreens on the Sietch window's monitor",
              show._monitor() == win.get_display().get_monitor_at_surface(win.get_surface()))
        show.close()

        # images without a local path (Trash behaves like a network share here)
        from gi.repository import GdkPixbuf as _Pb
        trash_names = []
        for i in range(2):
            name = f"sietch-trash-test-{os.getpid()}-{i}.png"
            path = os.path.join(WORK, name)
            pb = _Pb.Pixbuf.new(_Pb.Colorspace.RGB, False, 8, 40, 30)
            pb.fill(0x336699ff)
            pb.savev(path, "png", [], [])
            Gio.File.new_for_path(path).trash(None)
            trash_names.append(name)
        view.navigate(Gio.File.new_for_uri("trash:///"))
        wait(1.5)
        mine = [view.sort_model.get_item(i) for i in range(view.sort_model.get_n_items())
                if view.sort_model.get_item(i).get_display_name() in trash_names]
        check("trashed test images listed", len(mine) == 2)
        no_path = all(util.info_file(i).get_path() is None for i in mine)
        view.selection.unselect_all()
        for i in range(view.sort_model.get_n_items()):
            if view.sort_model.get_item(i).get_display_name() in trash_names:
                view.selection.select_item(i, False)
        wait(0.3)
        win.activate_action("win.slideshow", None)
        wait(1.5)
        show = win._last_slideshow
        check(f"slideshow loads images without a local path (no path: {no_path})",
              show is not None and len(show.files) == 2 and show.picture.get_paintable() is not None)
        show.close()
        tex, w, h = None, 0, 0
        try:
            from sietch.thumbnails import load_scaled
            pbx, w, h = load_scaled(util.info_file(mine[0]), 20, 20)
        except Exception as e:
            print("load_scaled error", e)
        check("stream loader scales and reports original size", (w, h) == (40, 30) and pbx.get_width() == 20)
        for info in mine:
            try:
                util.info_file(info).delete(None)
            except GLib.Error:
                pass
        view.navigate(loc)
        wait(0.5)
        check("no slideshow without images", view.image_count == 0 and not win.slideshow_btn.get_visible())

        # callouts
        from sietch.markdown import parse_blocks
        b = parse_blocks("> [!WARNING]\n> careful\n\n> [!tip] Custom\n> x\n\n> [!NOPE]\n> y\n\n> plain")
        check("callout parsed", b[0][0] == "callout" and b[0][1] == "warning" and b[0][3][0] == ("para", "careful"))
        check("callout custom title, any case", b[1][:3] == ("callout", "tip", "Custom"))
        check("unknown callout and plain quote stay quotes", b[2][0] == "quote" and b[3][0] == "quote")
        view.preview.md.set_markdown("> [!NOTE]\n> body")
        check("callout renders title", "Note" in _all_text(view.preview.md) and "[!NOTE]" not in _all_text(view.preview.md))

        # print file list (exported straight to PDF, no dialog)
        from sietch import printlist
        view.navigate(Gio.File.new_for_path(WORK))
        wait(0.5)
        for _ in range(100):
            if not view.dirlist.is_loading():
                break
            wait(0.1)
        rows, _ = printlist.collect_rows(view, False)
        check("print list follows the view", [r.info.get_name() for r in rows] == names(view))
        rows, _ = printlist.collect_rows(view, True)
        deep = [r for r in rows if r.info.get_name() == "needle.txt"]
        check("print list walks subfolders", deep and deep[0].depth == 2)
        rows, truncated = printlist.collect_rows(view, True, limit=3)
        check("print list row limit", len(rows) == 3 and truncated)
        pdf = os.path.join(TMP, "list.pdf")
        printlist._include_subfolders = True
        res = printlist.print_folder(win, view, export_path=pdf)
        printlist._include_subfolders = False
        with open(pdf, "rb") as fh:
            head = fh.read(5)
        check("print list exports a PDF", res == Gtk.PrintOperationResult.APPLY and head == b"%PDF-")
        printlist.print_folder(win, view)
        wait(1.5)
        pdlg = [w for w in Gtk.Window.list_toplevels() if isinstance(w, Gtk.PrintUnixDialog)]
        check("print dialog opens inside Sietch (not the portal) with the File List tab",
              pdlg and any(isinstance(w, Gtk.CheckButton) and w.get_label() == "Include subfolders"
                           for w in _walk(pdlg[0])))
        for d in pdlg:
            d.destroy()
        check("print entry in background menu", "Print File List…" in _menu_labels(win.build_background_menu(view)))

        # document panel
        view.navigate(Gio.File.new_for_path(WORK))
        wait(0.5)
        view.selection.unselect_all()
        select(view, "help.md")
        check("context menu offers document panel",
              "Open in Document Panel" in _menu_labels(win.build_item_menu(view)))
        view.preview.md.set_markdown("[help](help.md)", Gio.File.new_for_path(WORK))
        link = next(w for w in _walk(view.preview.md) if isinstance(w, Gtk.Label) and "help" in w.get_text())
        link.emit("activate-link", "help.md")
        wait(0.5)
        check("md link opens in document panel", view.doc_open()
              and view.doc_panel.current().get_basename() == "help.md")
        dlink = next(w for w in _walk(view.doc_panel.md) if isinstance(w, Gtk.Label) and "usage" in w.get_text())
        dlink.emit("activate-link", "sub/usage.md#install-steps")
        wait(0.8)
        check("link inside panel navigates panel", view.doc_panel.current().get_basename() == "usage.md"
              and view.doc_panel.back_btn.get_sensitive())
        check("fragment scrolls to heading", view.doc_panel.sw.get_vadjustment().get_value() > 100)
        view.doc_panel.go(-1)
        wait(0.5)
        check("panel back button", view.doc_panel.current().get_basename() == "help.md")
        view.close_doc()
        wait(0.2)
        check("closing panel hides side area", not view.doc_open() and not view.side.get_visible())

        # split view
        main = win.main_view()
        main.navigate(Gio.File.new_for_path(WORK))
        wait(0.5)
        win.activate_action("win.split-view", None)
        wait(0.8)
        second = win.second
        check("split opens a second pane in the same folder",
              second is not None and second.location.equal(main.location) and win.current() is second)
        second.navigate(Gio.File.new_for_path(os.path.join(WORK, "sub")))
        wait(0.6)
        check("address bar follows active pane", win.get_title().startswith("sub"))
        win.activate_action("win.focus-other-pane", None)
        wait(0.3)
        check("F6 switches to the other pane", win.current() is main)
        with open(os.path.join(WORK, "split.txt"), "w") as fh:
            fh.write("s")
        wait(0.8)
        select(main, "split.txt")
        wait(0.2)
        check("item menu offers copy to other pane", "Copy to Other Pane" in _menu_labels(win.build_item_menu(main)))
        win.activate_action("win.move-to-other", None)
        wait(1.5)
        check("move to other pane", os.path.exists(os.path.join(WORK, "sub", "split.txt"))
              and not os.path.exists(os.path.join(WORK, "split.txt")))
        # dropping on the other pane's file list (through its own drop handler)
        from gi.repository import Gdk
        sw = second.view_stack.get_child_by_name(second._view_target)
        drop_t = next(c for c in sw.observe_controllers() if isinstance(c, Gtk.DropTarget))
        with open(os.path.join(WORK, "dragged.txt"), "w") as fh:
            fh.write("d")
        ok = second._on_drop(drop_t, Gdk.FileList.new_from_list([Gio.File.new_for_path(
            os.path.join(WORK, "dragged.txt"))]), 5.0, 400.0, second.active_view())
        wait(1.5)
        check("drop on the other pane copies", ok and os.path.exists(os.path.join(WORK, "sub", "dragged.txt")))
        check("other pane lists the dropped file", "dragged.txt" in names(second))
        # a file written to after it was listed shows its new size
        with open(os.path.join(WORK, "sub", "dragged.txt"), "a") as fh:
            fh.write("x" * 4999)
        wait(1.5)
        sizes = {second.dirlist.get_item(i).get_name(): second.dirlist.get_item(i).get_size()
                 for i in range(second.dirlist.get_n_items())}
        check("pane shows the new size of a changed file", sizes.get("dragged.txt") == 5000)
        check("session keeps the split", (win.split_location() or "").endswith("/sub"))
        win.activate_action("win.split-view", None)
        wait(0.3)
        check("split closes", win.second is None and not win.second_pane.get_visible() and win.current() is main)

        # Run: offered for executable programs and scripts, not for plain files
        script = os.path.join(WORK, "hello.sh")
        with open(script, "w") as fh:
            fh.write("#!/bin/sh\npwd > ran.txt\n")
        os.chmod(script, 0o755)
        wait(0.8)
        main.selection.unselect_all()
        select(main, "hello.sh")
        check("item menu offers Run for a script", "Run" in _menu_labels(win.build_item_menu(main)))
        win.activate_action("win.run", None)
        wait(1.0)
        ran = os.path.join(WORK, "ran.txt")
        check("Run starts the script in its folder", os.path.exists(ran) and open(ran).read().strip() == WORK)
        main.selection.unselect_all()
        select(main, "a.txt")
        check("no Run for a plain file", "Run" not in _menu_labels(win.build_item_menu(main)))

        # sidebar has entries
        check("sidebar rows", win.sidebar.places.get_first_child() is not None)
    except Exception:
        traceback.print_exc()
        check("no exception", False)
    finally:
        app.quit_all()
    return False


def main():
    app = SietchApp()
    app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("startup", lambda a: GLib.timeout_add(800, run_tests, a))
    app.config.set("restore_session", False)
    app.config.set("session", [])
    app.run([sys.argv[0], WORK])
    shutil.rmtree(TMP, ignore_errors=True)
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed or not results else 0


if __name__ == "__main__":
    sys.exit(main())

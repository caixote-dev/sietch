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
        check("preview pane toggles", view.preview.get_visible() and cfg.get("show_preview"))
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

        # archive extract
        from sietch import archive
        archive.extract(app.fileops, [loc.get_child("pack.zip")], win)
        wait(1.0)
        check("extract zip (single folder flattened)", os.path.exists(os.path.join(WORK, "pack", "inner.txt")))
        archive.compress(app.fileops, [loc.get_child("sub")], loc.get_child("sub.tar.gz"), "tar.gz", win)
        wait(1.0)
        check("compress tar.gz", os.path.exists(os.path.join(WORK, "sub.tar.gz")))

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

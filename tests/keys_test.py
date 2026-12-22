#!/usr/bin/env python3
"""Keyboard shortcuts with real key presses (X11 + XTest), which the smoke test cannot do.

    xvfb-run -a env GDK_BACKEND=x11 python3 tests/keys_test.py

Needs Xvfb (package xvfb) and libxtst6. Uses a temporary folder under ~/.cache.
"""
import ctypes, os, sys, tempfile, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SIETCH_CONFIG_DIR"] = tempfile.mkdtemp()
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk, Gdk
from sietch.app import SietchApp
WORK = tempfile.mkdtemp(dir=os.path.expanduser("~/.cache"), prefix="sietch-key-")
os.makedirs(os.path.join(WORK, "sub"))
for n in ("a.txt", "b.txt", "victim.txt"):
    open(os.path.join(WORK, n), "w").write("x")
x11 = ctypes.CDLL("libX11.so.6"); xtst = ctypes.CDLL("libXtst.so.6")
x11.XOpenDisplay.restype = ctypes.c_void_p; x11.XStringToKeysym.restype = ctypes.c_ulong
dpy = ctypes.c_void_p(x11.XOpenDisplay(None))
def kc(name): return x11.XKeysymToKeycode(dpy, x11.XStringToKeysym(name.encode()))
def press(name, mods=()):
    for m in mods: xtst.XTestFakeKeyEvent(dpy, kc(m), True, 0)
    xtst.XTestFakeKeyEvent(dpy, kc(name), True, 0); xtst.XTestFakeKeyEvent(dpy, kc(name), False, 0)
    for m in reversed(mods): xtst.XTestFakeKeyEvent(dpy, kc(m), False, 0)
    x11.XFlush(dpy)
def wait(t):
    ctx = GLib.MainContext.default(); end = GLib.get_monotonic_time() + int(t * 1e6)
    while GLib.get_monotonic_time() < end: ctx.iteration(False); GLib.usleep(5000)
def sel(v, name):
    v.selection.unselect_all()
    for i in range(v.sort_model.get_n_items()):
        if v.sort_model.get_item(i).get_name() == name: v.selection.select_item(i, True)
results = []
def check(label, ok): results.append(ok); print(("PASS " if ok else "FAIL ") + label)
def run(app):
    win = app.get_windows()[0]; wait(1.5)
    xtst.XTestFakeMotionEvent(dpy, -1, 300, 300, 0); x11.XFlush(dpy)
    v = win.current()
    sel(v, "a.txt"); v.focus_view(); wait(0.3)
    press("a", ["Control_L"]); wait(0.4)
    check("Ctrl+A selects all files", len(v.selected_infos()) == 4)
    sel(v, "a.txt"); v.focus_view(); wait(0.3)
    press("c", ["Control_L"]); wait(0.4)
    clip = win.get_clipboard().get_formats().to_string()
    check("Ctrl+C copies the file", "gnome-copied-files" in clip or "uri-list" in clip)
    sel(v, "victim.txt"); v.focus_view(); wait(0.3)
    press("Delete"); wait(1.5)
    check("Delete moves the file to Trash", not os.path.exists(os.path.join(WORK, "victim.txt")))
    press("z", ["Control_L"]); wait(1.5)
    check("Ctrl+Z restores it", os.path.exists(os.path.join(WORK, "victim.txt")))
    v.navigate(Gio.File.new_for_path(os.path.join(WORK, "sub"))); wait(0.8); v.focus_view(); wait(0.3)
    press("BackSpace"); wait(0.8)
    check("BackSpace goes back", v.location.get_path() == WORK)
    v.focus_view(); wait(0.3)
    press("v"); press("i"); wait(0.6)
    check("typing still filters (type-to-search)", win.search.get_text() == "vi")
    press("BackSpace"); wait(0.4)
    check("BackSpace while filtering edits the filter", win.search.get_text() == "v" and v.location.get_path() == WORK)
    press("Escape"); wait(0.3)
    # inside a text field, Delete and BackSpace edit text and never touch files
    sel(v, "a.txt")
    win.search.set_text("abc"); win.search.grab_focus(); wait(0.3)
    win.search.set_position(0); press("Delete"); wait(0.4)
    check("Delete in the search box deletes a character", win.search.get_text() == "bc"
          and os.path.exists(os.path.join(WORK, "a.txt")))
    win.search.set_position(-1); press("BackSpace"); wait(0.4)
    check("BackSpace in the search box deletes a character", win.search.get_text() == "b"
          and v.location.get_path() == WORK)
    win.search.set_text(""); wait(0.5)
    sel(v, "a.txt"); v.focus_view(); wait(0.3)
    win.activate_action("win.rename", None); wait(0.8)
    d = win.get_visible_dialog()
    entry = d.get_focus() if d is not None else None
    if entry is not None:
        entry.set_position(0); press("Delete"); wait(0.4)
    check("Delete in the rename dialog edits the name", entry is not None and entry.get_text() == ".txt"
          and os.path.exists(os.path.join(WORK, "a.txt")))
    if d is not None: d.force_close()
    wait(0.3)
    print(f"{sum(results)}/{len(results)} passed")
    app.exitcode = 0 if all(results) else 1
    app.quit_all()
app = SietchApp()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
app.config.set("restore_session", False)
app.connect("startup", lambda a: GLib.timeout_add(500, run, a))
app.exitcode = 1
try:
    app.run([sys.argv[0], WORK])
finally:
    shutil.rmtree(WORK, ignore_errors=True)
sys.exit(app.exitcode)

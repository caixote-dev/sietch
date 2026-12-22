#!/usr/bin/env python3
"""Render Sietch in several states to PNG files (for visual checks).

    python3 tests/screenshots.py FOLDER OUTDIR
"""

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("SIETCH_CONFIG_DIR", tempfile.mkdtemp(prefix="sietch-shots-"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from sietch.app import SietchApp  # noqa: E402

FOLDER, OUT = sys.argv[1], sys.argv[2]
os.makedirs(OUT, exist_ok=True)


def wait(seconds):
    ctx = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + int(seconds * 1e6)
    while GLib.get_monotonic_time() < end:
        ctx.iteration(False)
        GLib.usleep(5000)


def snap(widget, name):
    w, h = widget.get_width(), widget.get_height()
    paintable = Gtk.WidgetPaintable.new(widget)
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, w, h)
    node = snapshot.to_node()
    if node is None:
        print("nothing to render for", name)
        return
    tex = widget.get_native().get_renderer().render_texture(node, None)
    path = os.path.join(OUT, name + ".png")
    tex.save_to_png(path)
    print("wrote", path)


def select(view, name):
    for i in range(view.sort_model.get_n_items()):
        if view.sort_model.get_item(i).get_name() == name:
            view.selection.select_item(i, True)


def run(app):
    win = app.get_windows()[0]
    win.set_default_size(1280, 820)
    view = win.current()
    wait(1.5)
    snap(win, "01-details-header-footer")
    app.config.set("show_preview", True)
    select(view, "blue.png")
    wait(1.0)
    snap(win, "02-preview-image")
    pdfs = [view.sort_model.get_item(i).get_name() for i in range(view.sort_model.get_n_items())
            if view.sort_model.get_item(i).get_name().endswith(".pdf")]
    if pdfs:
        select(view, pdfs[0])
        wait(2.5)
        snap(win, "03-preview-pdf")
    app.config.set("show_preview", False)
    app.config.set("view_mode", "icons")
    wait(2.0)
    snap(win, "04-icons")
    app.config.set("view_mode", "list")
    wait(0.5)
    snap(win, "05-list")
    app.config.set("view_mode", "details")
    win.search.set_text("o")
    wait(0.8)
    snap(win, "06-filter")
    win.search.set_text("")
    win.add_tab(Gio.File.new_for_path(GLib.get_home_dir()))
    wait(1.0)
    snap(win, "07-tabs-home")
    app.config.set("header_bg", "rgba(46,194,126,0.18)")
    app.config.set("footer_bg", "none")
    win.tab_view.set_selected_page(win.tab_view.get_nth_page(0))
    wait(0.6)
    snap(win, "08-custom-header-bg")
    from sietch import dialogs
    dialogs.show_preferences(win)
    wait(0.5)
    dlg = win.get_visible_dialog()
    if dlg is not None:
        # switch to the "Header & Footer" page
        for name in ("Header & Footer",):
            for page in _find(dlg, gi.repository.Adw.PreferencesPage):
                if page.get_title() == name:
                    dlg.set_visible_page(page)
        wait(0.5)
        snap(win, "09-preferences-header-footer")
    app.quit_all()
    return False


def _find(widget, cls):
    out, stack = [], [widget]
    while stack:
        w = stack.pop()
        if isinstance(w, cls):
            out.append(w)
        c = w.get_first_child()
        while c:
            stack.append(c)
            c = c.get_next_sibling()
    return out


app = SietchApp()
app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
app.config.set("restore_session", False)
app.connect("startup", lambda a: GLib.timeout_add(500, run, a))
app.run([sys.argv[0], FOLDER])

#!/usr/bin/env python3
"""Render the README screenshot (docs/screenshot.png) from a made-up home folder.

    python3 tests/readme_screenshot.py [OUTPUT.png]

Nothing from your own system appears: HOME, XDG folders, config, thumbnails and
recent files all point into a temporary demo home, the sidebar gets an empty
device list, and every visible label is checked against your real user name and
home path before the image is written.
"""

import math
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "screenshot.png"))
REAL_HOME = os.path.expanduser("~")
REAL_USER = os.path.basename(REAL_HOME)

# ------------------------------------------------------------------ demo home (before GLib loads)
BASE = tempfile.mkdtemp(prefix="sietch-demo-")
HOME = os.path.join(BASE, "home")
for d in ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos", "Templates",
          ".config", ".cache", ".local/share"):
    os.makedirs(os.path.join(HOME, d), exist_ok=True)
with open(os.path.join(HOME, ".config", "user-dirs.dirs"), "w") as fh:
    for key, name in (("DESKTOP", "Desktop"), ("DOCUMENTS", "Documents"), ("DOWNLOAD", "Downloads"),
                      ("MUSIC", "Music"), ("PICTURES", "Pictures"), ("VIDEOS", "Videos"),
                      ("TEMPLATES", "Templates")):
        fh.write(f'XDG_{key}_DIR="$HOME/{name}"\n')
os.environ.update(HOME=HOME, XDG_CONFIG_HOME=os.path.join(HOME, ".config"),
                  XDG_CACHE_HOME=os.path.join(HOME, ".cache"),
                  XDG_DATA_HOME=os.path.join(HOME, ".local", "share"),
                  SIETCH_CONFIG_DIR=os.path.join(HOME, ".config", "sietch"))

sys.path.insert(0, ROOT)
import cairo  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib, Gtk  # noqa: E402


class _NoDevices:
    """Stands in for Gio.VolumeMonitor so real drives and shares never show."""
    def get_volumes(self):
        return []

    def get_mounts(self):
        return []

    def connect(self, *args):
        return 0


Gio.VolumeMonitor.get = staticmethod(lambda: _NoDevices())

from sietch.app import SietchApp  # noqa: E402

# ------------------------------------------------------------------ sample content
TRIP = os.path.join(HOME, "Documents", "Trip to Lisbon")
PHOTOS = os.path.join(TRIP, "Photos")


def scene(path, sky_top, sky_bottom, sun, hills, water, sun_y=0.42, w=1200, h=800):
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    c = cairo.Context(s)
    g = cairo.LinearGradient(0, 0, 0, h * 0.62)
    g.add_color_stop_rgb(0, *sky_top)
    g.add_color_stop_rgb(1, *sky_bottom)
    c.set_source(g)
    c.paint()
    c.set_source_rgba(*sun, 0.95)
    c.arc(w * 0.68, h * sun_y, h * 0.09, 0, 2 * math.pi)
    c.fill()
    for i, col in enumerate(hills):
        c.set_source_rgb(*col)
        base = h * (0.55 + i * 0.05)
        c.move_to(0, h)
        for x in range(0, w + 20, 20):
            c.line_to(x, base - math.sin(x / (140 + i * 60) + i * 2) * h * 0.04
                      - math.sin(x / 47 + i) * h * 0.01)
        c.line_to(w, h)
        c.close_path()
        c.fill()
    g = cairo.LinearGradient(0, h * 0.72, 0, h)
    g.add_color_stop_rgb(0, *water[0])
    g.add_color_stop_rgb(1, *water[1])
    c.set_source(g)
    c.rectangle(0, h * 0.72, w, h * 0.28)
    c.fill()
    c.set_source_rgba(*sun, 0.35)
    for k in range(8):
        y = h * 0.75 + k * h * 0.028
        half = w * (0.06 - k * 0.005)
        c.rectangle(w * 0.68 - half, y, half * 2, 3)
        c.fill()
    s.write_to_png(path)


def town(path, w=1200, h=800):
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    c = cairo.Context(s)
    g = cairo.LinearGradient(0, 0, 0, h)
    g.add_color_stop_rgb(0, 0.55, 0.78, 0.95)
    g.add_color_stop_rgb(1, 0.93, 0.95, 0.98)
    c.set_source(g)
    c.paint()
    colors = [(0.96, 0.80, 0.45), (0.92, 0.55, 0.45), (0.98, 0.93, 0.85), (0.55, 0.75, 0.85),
              (0.95, 0.70, 0.55), (0.85, 0.88, 0.70)]
    x, i = -20, 0
    while x < w:
        bw = 110 + (i * 37) % 70
        top = h * (0.30 + ((i * 53) % 25) / 100)
        c.set_source_rgb(*colors[i % len(colors)])
        c.rectangle(x, top, bw, h - top)
        c.fill()
        c.set_source_rgb(0.72, 0.33, 0.24)
        c.move_to(x - 8, top)
        c.line_to(x + bw / 2, top - 45)
        c.line_to(x + bw + 8, top)
        c.close_path()
        c.fill()
        c.set_source_rgba(0.2, 0.3, 0.4, 0.55)
        for wy in range(int(top + 30), h - 60, 70):
            for wx in range(int(x + 18), int(x + bw - 30), 38):
                c.rectangle(wx, wy, 18, 32)
                c.fill()
        x += bw + 6
        i += 1
    c.set_source_rgb(0.98, 0.80, 0.15)          # a yellow tram
    c.rectangle(w * 0.30, h * 0.70, w * 0.32, h * 0.18)
    c.fill()
    c.set_source_rgba(0.15, 0.2, 0.3, 0.8)
    for k in range(5):
        c.rectangle(w * 0.32 + k * w * 0.058, h * 0.73, w * 0.045, h * 0.06)
        c.fill()
    c.set_source_rgb(0.25, 0.25, 0.28)
    c.rectangle(0, h * 0.88, w, h * 0.12)
    c.fill()
    s.write_to_png(path)


def itinerary_pdf(path):
    s = cairo.PDFSurface(path, 595, 842)
    c = cairo.Context(s)
    c.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    c.set_font_size(28)
    c.move_to(60, 100)
    c.show_text("Lisbon — Itinerary")
    c.select_font_face("Sans")
    c.set_font_size(13)
    days = ["Day 1  Alfama, castle, sunset at the viewpoint", "Day 2  Belém, tower and pastries",
            "Day 3  Sintra palaces (train from Rossio)", "Day 4  LX Factory and the river walk",
            "Day 5  Cascais beach, flight home at 21:40"]
    for n, line in enumerate(days):
        c.move_to(60, 160 + n * 34)
        c.show_text(line)
    s.finish()


def make_content():
    os.makedirs(PHOTOS)
    os.makedirs(os.path.join(TRIP, "Tickets"))
    scene(os.path.join(PHOTOS, "alfama-sunset.png"), (0.98, 0.55, 0.35), (0.99, 0.85, 0.55),
          (1.0, 0.95, 0.7), [(0.55, 0.30, 0.35), (0.35, 0.18, 0.25)], [(0.45, 0.25, 0.35), (0.2, 0.1, 0.2)])
    scene(os.path.join(PHOTOS, "belem-river.png"), (0.30, 0.60, 0.90), (0.75, 0.88, 0.98),
          (1.0, 1.0, 0.92), [(0.45, 0.62, 0.45), (0.30, 0.48, 0.35)], [(0.20, 0.50, 0.70), (0.08, 0.25, 0.45)],
          sun_y=0.22)
    scene(os.path.join(PHOTOS, "cascais-beach.png"), (0.10, 0.45, 0.75), (0.65, 0.85, 0.95),
          (1.0, 0.98, 0.85), [(0.88, 0.78, 0.55), (0.80, 0.68, 0.45)], [(0.10, 0.55, 0.65), (0.05, 0.30, 0.45)],
          sun_y=0.18)
    town(os.path.join(PHOTOS, "tram-28.png"))
    scene(os.path.join(PHOTOS, "sintra-hills.png"), (0.55, 0.65, 0.80), (0.88, 0.90, 0.92),
          (1.0, 1.0, 1.0), [(0.40, 0.55, 0.40), (0.22, 0.38, 0.28)], [(0.30, 0.42, 0.40), (0.15, 0.25, 0.22)],
          sun_y=0.30)
    itinerary_pdf(os.path.join(TRIP, "itinerary.pdf"))
    shutil.copy(os.path.join(PHOTOS, "tram-28.png"), os.path.join(TRIP, "cover.png"))
    with open(os.path.join(TRIP, "readme.md"), "w") as fh:
        fh.write("# Trip to Lisbon\n\n"
                 "Five days in **May**. Flights and the apartment are booked; "
                 "train tickets for Sintra are in `Tickets/`.\n\n"
                 "- [x] Book apartment in Alfama\n"
                 "- [x] Print boarding passes\n"
                 "- [ ] Reserve a table for fado night\n")
    with open(os.path.join(TRIP, "footer.md"), "w") as fh:
        fh.write("Shared with the travel group · photos go in *Photos/*\n")
    with open(os.path.join(TRIP, "packing-list.md"), "w") as fh:
        fh.write("# Packing\n\n- Walking shoes\n- Sunscreen\n- Travel adapter\n")
    with open(os.path.join(TRIP, "budget.csv"), "w") as fh:
        fh.write("item,eur\nflights,240\napartment,410\nfood,300\ntrains,35\n")
    with open(os.path.join(TRIP, "Tickets", "sintra-train.txt"), "w") as fh:
        fh.write("Rossio → Sintra, 09:11\n")
    # stable, plausible dates
    for n, name in enumerate(sorted(os.listdir(TRIP))):
        t = 1746000000 + n * 86400 * 3
        os.utime(os.path.join(TRIP, name), (t, t))
    for n, name in enumerate(sorted(os.listdir(PHOTOS))):
        t = 1747300000 + n * 7200
        os.utime(os.path.join(PHOTOS, name), (t, t))
    os.makedirs(os.path.join(HOME, "Documents", "Garden Plans"))


# ------------------------------------------------------------------ render helpers
def wait(seconds):
    ctx = GLib.MainContext.default()
    end = GLib.get_monotonic_time() + int(seconds * 1e6)
    while GLib.get_monotonic_time() < end:
        ctx.iteration(False)
        GLib.usleep(5000)


def visible_text(widget, acc):
    for getter in ("get_label", "get_text", "get_title", "get_subtitle", "get_tooltip_text"):
        fn = getattr(widget, getter, None)
        if fn is None:
            continue
        try:
            value = fn()
        except TypeError:
            continue
        if isinstance(value, str) and value:
            acc.append(value)
    child = widget.get_first_child()
    while child is not None:
        visible_text(child, acc)
        child = child.get_next_sibling()
    return acc


def snap(widget, path):
    for _ in range(30):
        if widget.get_width() > 0:
            paintable = Gtk.WidgetPaintable.new(widget)
            snapshot = Gtk.Snapshot()
            paintable.snapshot(snapshot, widget.get_width(), widget.get_height())
            node = snapshot.to_node()
            if node is not None:
                tex = widget.get_native().get_renderer().render_texture(node, None)
                tex.save_to_png(path)
                return True
        widget.queue_draw()
        wait(0.2)
    return False


def run(app):
    win = app.get_windows()[0]
    win.set_default_size(1024, 740)
    wait(2.0)
    view = win.current()
    # no screen is attached, so animations never advance: show the preview without its fade
    view.preview.stack.set_transition_type(Gtk.StackTransitionType.NONE)
    view.navigate(Gio.File.new_for_path(PHOTOS))
    wait(0.8)
    view.navigate(Gio.File.new_for_path(TRIP))
    wait(2.5)
    for i in range(view.sort_model.get_n_items()):
        if view.sort_model.get_item(i).get_name() == "cover.png":
            view.selection.select_item(i, True)
    wait(2.5)

    # the free-space figure describes the real disk: replace it with a made-up one
    def scrub_free_space(widget):
        if isinstance(widget, Gtk.Label) and " free of " in widget.get_text():
            widget.set_text("214 GB free of 476 GB")
        child = widget.get_first_child()
        while child is not None:
            scrub_free_space(child)
            child = child.get_next_sibling()
    scrub_free_space(win)
    wait(0.3)

    texts = visible_text(win, [])
    # demo-home paths (tooltips) are made up; anything else pointing at the real system is not allowed
    scrubbed = [t.replace(BASE, "") for t in texts]
    bad = [t for t in scrubbed if REAL_HOME in t or REAL_USER.lower() in t.lower()
           or "claude" in t.lower() or "/tmp" in t or (" free of " in t and t != "214 GB free of 476 GB")]
    if bad:
        print("REFUSING to save: personal text visible:", sorted(set(bad))[:10])
        app.exitcode = 1
    else:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        print("wrote" if snap(win, OUT) else "FAILED to render", OUT)
    app.quit_all()


def main():
    make_content()
    cfg_dir = os.environ["SIETCH_CONFIG_DIR"]
    os.makedirs(cfg_dir, exist_ok=True)
    app = SietchApp()
    app.exitcode = 0
    app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
    cfg = app.config
    cfg.set("restore_session", False)
    cfg.set("view_mode", "details")
    cfg.set("show_preview", True)
    cfg.set("preview_width", 240)
    cfg.set("pinned", [Gio.File.new_for_path(TRIP).get_uri()])
    app.connect("startup", lambda a: GLib.timeout_add(400, run, a))
    try:
        app.run([sys.argv[0], HOME])
    finally:
        shutil.rmtree(BASE, ignore_errors=True)
    return app.exitcode


if __name__ == "__main__":
    sys.exit(main())

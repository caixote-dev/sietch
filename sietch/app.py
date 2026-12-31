"""Sietch application object: single instance, windows, session, accelerators."""

import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, util  # noqa: E402
from .config import Config  # noqa: E402
from .fileops import FileOps  # noqa: E402

ACCELS = {
    "win.new-tab": ["<Control>t"],
    "win.close-tab": ["<Control>w"],
    "win.reopen-tab": ["<Control><Shift>t"],
    "win.new-window": ["<Control>n"],
    "win.location": ["<Control>l", "<Alt>d"],
    "win.search": ["<Control>f", "<Control>e"],
    "win.back": ["<Alt>Left", "XF86Back"],
    "win.forward": ["<Alt>Right", "XF86Forward"],
    "win.up": ["<Alt>Up"],
    "win.refresh": ["F5", "<Control>r"],
    "win.show-hidden": ["<Control>h"],
    "win.show-preview": ["<Alt>p"],
    "win.view-mode::details": ["<Control>1"],
    "win.view-mode::list": ["<Control>2"],
    "win.view-mode::icons": ["<Control>3"],
    "win.view-mode::large": ["<Control>4"],
    "win.new-folder": ["<Control><Shift>n"],
    "win.new-file": ["<Control><Alt>n"],
    "win.terminal": ["<Control><Alt>t"],
    "win.preferences": ["<Control>comma"],
    "win.print": ["<Control>p"],
    "win.open-places": ["F4"],
    "win.slideshow": ["F11"],
    "win.split-view": ["F3"],
    "win.focus-other-pane": ["F6"],
    "win.copy-to-other": ["<Control><Shift>F5"],
    "win.move-to-other": ["<Control><Shift>F6"],
    "app.quit": ["<Control>q"],
}


class SietchApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=util.APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.version = __version__
        self.config = Config()
        self.fileops = FileOps()
        self._session_id = 0
        self._closing_last = False
        GLib.set_application_name("Sietch")

    def do_startup(self):
        Adw.Application.do_startup(self)
        self._load_css()
        self._add_icon_path()
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit_all())
        self.add_action(quit_action)
        for action, accels in ACCELS.items():
            self.set_accels_for_action(action, accels)

    def do_activate(self):
        if self.get_windows():
            self.get_windows()[0].present()
            return
        session = self.config.get("session") if self.config.get("restore_session") else []
        restored = False
        for entry in session or []:
            locs = [Gio.File.new_for_uri(u) for u in entry.get("tabs", []) if u]
            locs = [f for f in locs if f.get_path() is None or os.path.exists(f.get_path())]
            if locs:
                split = entry.get("split")
                if split:
                    sf = Gio.File.new_for_uri(split)
                    split = sf if sf.get_path() is None or os.path.exists(sf.get_path()) else None
                self.new_window(locs, entry.get("active", 0), split or None)
                restored = True
        if not restored:
            self.new_window()

    def do_open(self, files, n_files, hint):
        win = self.get_active_window()
        if win is not None and hint == "tab":
            for f in files:
                win.add_tab(f)
            win.present()
            return
        self.new_window(list(files))

    def new_window(self, locations=None, active=0, split=None):
        from .window import SietchWindow
        win = SietchWindow(self, locations, active, split)
        win.present()
        return win

    # ------------------------------------------------------------ session
    def save_session_soon(self):
        if self._session_id:
            GLib.source_remove(self._session_id)
        self._session_id = GLib.timeout_add(500, self._save_session)

    def _save_session(self, exclude=None):
        self._session_id = 0
        session = []
        for win in self.get_windows():
            if win is exclude or not hasattr(win, "tab_locations"):
                continue
            tabs, active = win.tab_locations()
            if tabs:
                entry = {"tabs": tabs, "active": active}
                split = win.split_location() if hasattr(win, "split_location") else None
                if split:
                    entry["split"] = split
                session.append(entry)
        if session:
            self.config.set("session", session, notify=False)
        return False

    def window_closing(self, win):
        others = [w for w in self.get_windows() if w is not win and hasattr(w, "tab_locations")]
        if others:
            self._save_session(exclude=win)
        elif not self._closing_last:
            self._save_session()
        self.config.flush()

    def quit_all(self):
        self._save_session()
        self._closing_last = True
        self.config.flush()
        for win in list(self.get_windows()):
            win.close()
        self.quit()

    # ------------------------------------------------------------ resources
    def _load_css(self):
        display = Gdk.Display.get_default()
        provider = Gtk.CssProvider()
        provider.load_from_path(os.path.join(os.path.dirname(__file__), "style.css"))
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # user-chosen colors (header/footer backgrounds) override the stylesheet
        self._dynamic_css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(display, self._dynamic_css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self._apply_dynamic_css()
        self.config.connect("changed", lambda c, key: key in ("header_bg", "footer_bg") and self._apply_dynamic_css())

    def _apply_dynamic_css(self):
        rules = []
        for which in ("header", "footer"):
            value = (self.config.get(f"{which}_bg") or "default").strip()
            if value == "default":
                continue
            if value == "none":
                value = "transparent"
            else:
                rgba = Gdk.RGBA()
                if not rgba.parse(value):
                    continue
                value = rgba.to_string()
            rules.append(f".md-panel.md-{which} {{ background: {value}; }}")
        self._dynamic_css.load_from_string("\n".join(rules))

    def _add_icon_path(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for candidate in (os.path.join(here, "..", "data", "icons"), os.path.join(here, "icons")):
            if os.path.isdir(candidate):
                Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(candidate)


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if any(a in ("-v", "--version") for a in argv[1:]):
        print(f"Sietch {__version__}")
        return 0
    if any(a in ("-h", "--help") for a in argv[1:]):
        print("Usage: sietch [--new-tab] [PATH|URI ...]\n\n"
              "  --new-tab   open the locations as tabs in the existing window")
        return 0
    app = SietchApp()
    if "--new-tab" in argv:
        argv.remove("--new-tab")
        files = [Gio.File.new_for_commandline_arg(a) for a in argv[1:]]
        if files:
            app.register(None)
            app.open(files, "tab")
            if app.get_is_remote():
                return 0
            return app.run([argv[0]])  # primary instance: window already created, just run
    return app.run(argv)

"""Full-screen image slideshow.

Keys: Left/Right (or Page Up/Down, mouse wheel) previous/next, Space play/pause,
Home/End first/last, F/F11 toggle full screen, Escape close.
Controls appear when the mouse moves and fade out after a few seconds.
"""

import threading

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import thumbnails, util

INTERVALS = [2, 3, 5, 8, 10, 15, 30]


def is_image(info):
    ct = info.get_content_type() or ""
    if not ct.startswith("image/") or util.is_dir(info):
        return False
    return util.info_file(info) is not None


class Slideshow(Adw.Window):
    def __init__(self, parent, files, start=0):
        super().__init__(transient_for=parent, modal=False, title="Slideshow")
        self.add_css_class("sietch-slideshow")
        self.cfg = util.config()
        self.files = files
        self.index = max(0, min(start, len(files) - 1))
        self.playing = False
        self._timer = 0
        self._hide_timer = 0
        self._token = 0
        self._cache = {}          # index -> texture (current and neighbours)
        self._cancellable = Gio.Cancellable()
        self.set_default_size(1100, 760)

        overlay = Gtk.Overlay()
        self.set_content(overlay)
        self.picture = Gtk.Picture(can_shrink=True, hexpand=True, vexpand=True)
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        overlay.set_child(self.picture)

        self.spinner = Adw.Spinner(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                   width_request=48, height_request=48, can_target=False)
        overlay.add_overlay(self.spinner)
        self.error_label = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, visible=False,
                                     wrap=True, can_target=False)
        self.error_label.add_css_class("title-3")
        overlay.add_overlay(self.error_label)

        # top bar: name + counter + close
        self.top = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                valign=Gtk.Align.START, reveal_child=True)
        top_box = Gtk.Box(spacing=12)
        top_box.add_css_class("slideshow-bar")
        self.name_label = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.name_label.add_css_class("heading")
        self.count_label = Gtk.Label()
        self.count_label.add_css_class("numeric")
        close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Close (Esc)")
        close.add_css_class("circular")
        close.add_css_class("osd")
        close.connect("clicked", lambda *_: self.close())
        top_box.append(self.name_label)
        top_box.append(self.count_label)
        top_box.append(close)
        self.top.set_child(top_box)
        overlay.add_overlay(self.top)

        # bottom controls
        self.bottom = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE,
                                   valign=Gtk.Align.END, halign=Gtk.Align.CENTER, reveal_child=True)
        ctl = Gtk.Box(spacing=6)
        ctl.add_css_class("slideshow-controls")
        ctl.add_css_class("osd")
        ctl.add_css_class("toolbar")

        def btn(icon, tip, cb):
            b = Gtk.Button(icon_name=icon, tooltip_text=tip)
            b.add_css_class("flat")
            b.add_css_class("circular")
            b.connect("clicked", lambda *_: cb())
            ctl.append(b)
            return b

        btn("go-first-symbolic", "First (Home)", lambda: self.show(0))
        btn("go-previous-symbolic", "Previous (Left)", self.prev)
        self.play_btn = btn("media-playback-start-symbolic", "Play / Pause (Space)", self.toggle_play)
        btn("go-next-symbolic", "Next (Right)", self.next)
        btn("go-last-symbolic", "Last (End)", lambda: self.show(len(self.files) - 1))
        ctl.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.interval = Gtk.DropDown.new_from_strings([f"{s} s" for s in INTERVALS])
        self.interval.set_tooltip_text("Time per image")
        current = self.cfg.get("slideshow_interval") or 5
        self.interval.set_selected(INTERVALS.index(current) if current in INTERVALS else 2)
        self.interval.connect("notify::selected", self._on_interval)
        ctl.append(self.interval)
        self.loop_btn = Gtk.ToggleButton(icon_name="media-playlist-repeat-symbolic", tooltip_text="Loop",
                                         active=bool(self.cfg.get("slideshow_loop")))
        self.loop_btn.add_css_class("flat")
        self.loop_btn.add_css_class("circular")
        self.loop_btn.connect("toggled", lambda b: self.cfg.set("slideshow_loop", b.get_active(), notify=False))
        ctl.append(self.loop_btn)
        self.fs_btn = btn("view-fullscreen-symbolic", "Full screen (F)", self.toggle_fullscreen)
        self.bottom.set_child(ctl)
        self.bottom.set_margin_bottom(24)
        overlay.add_overlay(self.bottom)

        # input
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", lambda *_: self._show_controls())
        self.add_controller(motion)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL |
                                           Gtk.EventControllerScrollFlags.DISCRETE)
        scroll.connect("scroll", lambda c, dx, dy: (self.next() if dy > 0 else self.prev()) or True)
        self.add_controller(scroll)
        click = Gtk.GestureClick()
        click.connect("released", self._on_click)
        self.picture.add_controller(click)

        self.connect("close-request", self._on_close)
        self.connect("notify::fullscreened", self._on_fullscreen_changed)

    # ------------------------------------------------------------ navigation
    def _go_fullscreen(self):
        monitor = self._monitor()
        if monitor is not None:
            self.fullscreen_on_monitor(monitor)
        else:
            self.fullscreen()

    def start(self, fullscreen=True, play=False):
        # pick the monitor before mapping: otherwise the compositor chooses one (often another screen)
        if fullscreen:
            self._go_fullscreen()
        self.present()
        self.show(self.index)
        if play:
            self.toggle_play()
        self._show_controls()

    def show(self, index):
        if not self.files:
            return
        self.index = max(0, min(index, len(self.files) - 1))
        f = self.files[self.index]
        self.name_label.set_text(f.get_basename())
        self.count_label.set_text(f"{self.index + 1} / {len(self.files)}")
        self.error_label.set_visible(False)
        self._token += 1
        token = self._token
        tex = self._cache.get(self.index)
        if tex is not None:
            self.picture.set_paintable(tex)
            self.spinner.set_visible(False)
        else:
            self.spinner.set_visible(True)
            self._load(self.index, token, display=True)
        # preload neighbours, drop everything else
        for n in (self.index + 1, self.index - 1):
            if 0 <= n < len(self.files) and n not in self._cache:
                self._load(n, token, display=False)
        for k in list(self._cache):
            if abs(k - self.index) > 1:
                del self._cache[k]
        self._restart_timer()

    def next(self):
        if self.index + 1 < len(self.files):
            self.show(self.index + 1)
        elif self.loop_btn.get_active():
            self.show(0)
        elif self.playing:
            self.toggle_play()

    def prev(self):
        if self.index > 0:
            self.show(self.index - 1)
        elif self.loop_btn.get_active():
            self.show(len(self.files) - 1)

    def toggle_play(self):
        self.playing = not self.playing
        self.play_btn.set_icon_name("media-playback-pause-symbolic" if self.playing
                                    else "media-playback-start-symbolic")
        if self.playing and self.index == len(self.files) - 1 and not self.loop_btn.get_active():
            self.show(0)
        self._restart_timer()

    def toggle_fullscreen(self):
        if self.is_fullscreen():
            self.unfullscreen()
        else:
            self._go_fullscreen()

    def _restart_timer(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if self.playing:
            seconds = INTERVALS[self.interval.get_selected()]
            self._timer = GLib.timeout_add_seconds(seconds, self._tick)

    def _tick(self):
        self._timer = 0
        self.next()
        return False

    def _on_interval(self, dd, pspec):
        self.cfg.set("slideshow_interval", INTERVALS[dd.get_selected()], notify=False)
        self._restart_timer()

    # ------------------------------------------------------------ loading
    def _monitor(self):
        """The monitor the Sietch window is on (falls back to the slideshow's own)."""
        display = self.get_display()
        for win in (self.get_transient_for(), self):
            surface = win.get_surface() if win is not None else None
            if surface is not None:
                monitor = display.get_monitor_at_surface(surface)
                if monitor is not None:
                    return monitor
        return None

    def _target_size(self):
        monitor = self._monitor()
        if monitor is None:
            return 1920, 1080
        geo = monitor.get_geometry()
        scale = monitor.get_scale_factor()
        return max(geo.width * scale, 640), max(geo.height * scale, 480)

    def _load(self, index, token, display):
        gfile = self.files[index]
        w, h = self._target_size()
        cancellable = self._cancellable

        def work():
            try:
                pb, _, _ = thumbnails.load_scaled(gfile, w, h, cancellable)
                err = None
            except GLib.Error as e:
                pb, err = None, e.message
            GLib.idle_add(done, pb, err)

        def done(pb, err):
            if pb is not None:
                tex = Gdk.Texture.new_for_pixbuf(pb)
                if abs(index - self.index) <= 1:
                    self._cache[index] = tex
                if index == self.index:
                    self.picture.set_paintable(tex)
                    self.spinner.set_visible(False)
            elif index == self.index:
                self.spinner.set_visible(False)
                self.picture.set_paintable(None)
                self.error_label.set_text(f"Cannot show this image\n{err or ''}")
                self.error_label.set_visible(True)
            return False

        threading.Thread(target=work, daemon=True, name="sietch-slide").start()

    # ------------------------------------------------------------ input / chrome
    def _on_key(self, ctrl, keyval, keycode, state):
        k = Gdk
        if keyval in (k.KEY_Right, k.KEY_Page_Down, k.KEY_Down, k.KEY_n):
            self.next()
        elif keyval in (k.KEY_Left, k.KEY_Page_Up, k.KEY_Up, k.KEY_p, k.KEY_BackSpace):
            self.prev()
        elif keyval == k.KEY_space:
            self.toggle_play()
        elif keyval == k.KEY_Home:
            self.show(0)
        elif keyval == k.KEY_End:
            self.show(len(self.files) - 1)
        elif keyval in (k.KEY_f, k.KEY_F, k.KEY_F11):
            self.toggle_fullscreen()
        elif keyval in (k.KEY_Escape, k.KEY_q):
            self.close()
        else:
            return False
        self._show_controls()
        return True

    def _on_click(self, gesture, n, x, y):
        width = self.picture.get_width()
        if n == 2:
            self.toggle_fullscreen()
        elif x < width * 0.3:
            self.prev()
        elif x > width * 0.7:
            self.next()
        else:
            self.toggle_play()
        self._show_controls()

    def _show_controls(self):
        self.top.set_reveal_child(True)
        self.bottom.set_reveal_child(True)
        self.set_cursor(None)
        if self._hide_timer:
            GLib.source_remove(self._hide_timer)
        self._hide_timer = GLib.timeout_add_seconds(3, self._hide_controls)

    def _hide_controls(self):
        self._hide_timer = 0
        self.top.set_reveal_child(False)
        self.bottom.set_reveal_child(False)
        self.set_cursor(Gdk.Cursor.new_from_name("none", None))
        return False

    def _on_fullscreen_changed(self, *_):
        self.fs_btn.set_icon_name("view-restore-symbolic" if self.is_fullscreen() else "view-fullscreen-symbolic")

    def _on_close(self, *_):
        for t in (self._timer, self._hide_timer):
            if t:
                GLib.source_remove(t)
        self._timer = self._hide_timer = 0
        self._token += 1
        self._cancellable.cancel()
        return False


def start_for_view(window, view):
    """Slideshow of the selected images (if 2+ are selected) or of all images in the folder,
    in the current sort order, starting at the selected image."""
    selected = [i for i in view.selected_infos() if is_image(i)]
    if len(selected) >= 2:
        infos = selected
        start = 0
    else:
        infos = [view.sort_model.get_item(i) for i in range(view.sort_model.get_n_items())]
        infos = [i for i in infos if is_image(i)]
        start = 0
        if len(selected) == 1:
            name = selected[0].get_name()
            start = next((n for n, i in enumerate(infos) if i.get_name() == name), 0)
    if not infos:
        util.show_error(window, "No images here", "This folder has no images to show.")
        return None
    show = Slideshow(window, [util.info_file(i) for i in infos], start)
    show.start(fullscreen=True)
    return show

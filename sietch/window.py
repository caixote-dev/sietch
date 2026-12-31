"""Main Sietch window: tabs, toolbars, sidebar, actions and keyboard shortcuts."""

import os

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import archive, commands, dialogs, printlist, slideshow, util
from .addressbar import AddressBar
from .folderview import COLUMNS, VIEW_MODES, FolderView, _all_views, drop_action
from .markdown import is_markdown_name
from .sidebar import Sidebar

SORT_CHOICES = [("name", "Name"), ("size", "Size"), ("type", "Type"), ("modified", "Date Modified"),
                ("created", "Date Created")]


class SietchWindow(Adw.ApplicationWindow):
    def __init__(self, app, locations=None, active=0, split=None):
        super().__init__(application=app)
        self.cfg = app.config
        self.fileops = app.fileops
        self._view_handlers = {}
        self._closed_tabs = []
        self._search_handler = 0
        self._search_timeout = 0
        self.second = None          # the second file pane while the window is split
        self._second_active = False
        w, h = self.cfg.get("window_size")
        self.set_default_size(w, h)
        self.set_title("Sietch")
        self.set_icon_name(util.APP_ID)

        self._build_ui()
        self._build_actions()
        self._build_shortcuts()

        self._cfg_handler = self.cfg.connect("changed", self._on_cfg_changed)
        self._jobs_handlers = [self.fileops.connect("job-added", self._on_job_added),
                               self.fileops.connect("job-removed", self._on_job_removed),
                               self.fileops.connect("undo-changed", lambda *_: self._update_actions())]
        self.connect("close-request", self._on_close_request)

        if locations is None:
            locations = [Gio.File.new_for_path(GLib.get_home_dir())]
        for loc in locations:
            self.add_tab(loc, select=False)
        if self.tab_view.get_n_pages():
            self.tab_view.set_selected_page(self.tab_view.get_nth_page(min(active, self.tab_view.get_n_pages() - 1)))
        if split:
            self.set_split(True, split, focus=False)
        self._on_selected_page_changed()

    # ================================================================ UI
    def _build_ui(self):
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        toolbar_view = Adw.ToolbarView()
        toolbar_view.set_top_bar_style(Adw.ToolbarStyle.RAISED)
        self.toasts.set_child(toolbar_view)

        # --- tab view
        self.tab_view = Adw.TabView()
        self.tab_view.connect("notify::selected-page", lambda *_: self._on_selected_page_changed())
        self.tab_view.connect("page-attached", self._on_page_attached)
        self.tab_view.connect("page-detached", self._on_page_detached)
        self.tab_view.connect("close-page", self._on_close_page)
        self.tab_view.connect("create-window", self._on_create_window)
        self.tab_view.connect("notify::n-pages", self._on_n_pages)
        self.tab_view.connect("setup-menu", self._on_tab_setup_menu)
        self.tab_view.set_menu_model(self._tab_menu())

        # --- header with tabs
        header = Adw.HeaderBar()
        header.add_css_class("sietch-header")
        self.tab_bar = Adw.TabBar(view=self.tab_view, autohide=False, expand_tabs=False, hexpand=True)
        self.tab_bar.set_extra_drag_preload(True)
        self.tab_bar.setup_extra_drop_target(Gdk.DragAction.COPY | Gdk.DragAction.MOVE, [Gdk.FileList])
        self.tab_bar.connect("extra-drag-drop", self._on_tab_drop)
        self.tab_bar.connect("extra-drag-value", lambda *_: drop_action())  # cursor for tab drops
        header.set_title_widget(self.tab_bar)
        new_menu = Gio.Menu()
        new_menu.append("New Tab", "win.new-tab")
        new_menu.append("New Window", "win.new-window")
        new_tab_btn = Adw.SplitButton(icon_name="tab-new-symbolic", tooltip_text="New Tab (Ctrl+T)",
                                      action_name="win.new-tab", menu_model=new_menu,
                                      dropdown_tooltip="New tab or window")
        header.pack_start(new_tab_btn)
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=self._main_menu(),
                                  tooltip_text="Main Menu", primary=True)
        header.pack_end(menu_btn)
        toolbar_view.add_top_bar(header)

        # --- navigation bar: back / forward / up / refresh, address, search
        nav = Gtk.Box(spacing=6)
        nav.add_css_class("toolbar")
        nav.add_css_class("sietch-nav")
        self.places_btn = Gtk.MenuButton(icon_name="user-bookmarks-symbolic", tooltip_text="Quick Access (F4)")
        self.places_btn.add_css_class("flat")
        nav.append(self.places_btn)
        for icon, action, tip in (("go-previous-symbolic", "win.back", "Back (Alt+Left)"),
                                  ("go-next-symbolic", "win.forward", "Forward (Alt+Right)"),
                                  ("go-up-symbolic", "win.up", "Up (Alt+Up)"),
                                  ("view-refresh-symbolic", "win.refresh", "Refresh (F5)")):
            b = Gtk.Button(icon_name=icon, action_name=action, tooltip_text=tip)
            b.add_css_class("flat")
            nav.append(b)
        self.address = AddressBar()
        self.address.connect("navigate", lambda a, f: self.current() and self.current().navigate(f))
        self.address.connect("navigate-tab", lambda a, f: self.add_tab(f))
        nav.append(self.address)

        search_box = Gtk.Box()
        search_box.add_css_class("linked")
        self.search = Gtk.SearchEntry(placeholder_text="Search", width_chars=22)
        self.search.set_search_delay(200)
        self._search_handler = self.search.connect("search-changed", self._on_search_changed)
        self.search.connect("stop-search", self._on_stop_search)
        self.search.connect("activate", lambda *_: self.focus_current_view())
        search_box.append(self.search)
        self.recursive_btn = Gtk.ToggleButton(icon_name="folder-saved-search-symbolic",
                                              tooltip_text="Include subfolders in search")
        self.recursive_btn.connect("toggled", self._on_search_changed)
        search_box.append(self.recursive_btn)
        nav.append(search_box)
        toolbar_view.add_top_bar(nav)

        # --- command bar
        cmd = Gtk.Box(spacing=2)
        cmd.add_css_class("toolbar")
        cmd.add_css_class("sietch-commands")
        new_btn = Gtk.MenuButton(tooltip_text="Create new folder or file")
        new_btn.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="New"))
        new_btn.set_create_popup_func(lambda b: b.set_menu_model(self._new_menu()))
        new_btn.add_css_class("flat")
        cmd.append(new_btn)
        cmd.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for icon, action, tip in (("edit-cut-symbolic", "win.cut", "Cut (Ctrl+X)"),
                                  ("edit-copy-symbolic", "win.copy", "Copy (Ctrl+C)"),
                                  ("edit-paste-symbolic", "win.paste", "Paste (Ctrl+V)"),
                                  ("document-edit-symbolic", "win.rename", "Rename (F2)"),
                                  ("user-trash-symbolic", "win.trash", "Move to Trash (Delete)")):
            b = Gtk.Button(icon_name=icon, action_name=action, tooltip_text=tip)
            b.add_css_class("flat")
            cmd.append(b)
        cmd.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        sort_btn = Gtk.MenuButton(menu_model=self._sort_menu(), tooltip_text="Sort")
        sort_btn.set_child(Adw.ButtonContent(icon_name="view-sort-ascending-symbolic", label="Sort"))
        sort_btn.add_css_class("flat")
        cmd.append(sort_btn)
        view_btn = Gtk.MenuButton(menu_model=self._view_menu(), tooltip_text="View options")
        view_btn.set_child(Adw.ButtonContent(icon_name="view-grid-symbolic", label="View"))
        view_btn.add_css_class("flat")
        cmd.append(view_btn)
        print_btn = Gtk.Button(icon_name="document-print-symbolic", action_name="win.print",
                               tooltip_text="Print the file list, or save it as PDF (Ctrl+P)")
        print_btn.add_css_class("flat")
        cmd.append(print_btn)
        self.slideshow_btn = Gtk.Button(action_name="win.slideshow", tooltip_text="Slideshow of the images here (F11)",
                                        visible=False)
        self.slideshow_btn.set_child(Adw.ButtonContent(icon_name="media-playback-start-symbolic", label="Slideshow"))
        self.slideshow_btn.add_css_class("flat")
        cmd.append(self.slideshow_btn)
        cmd.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for icon, action, tip in (("edit-undo-symbolic", "win.undo", "Undo (Ctrl+Z)"),
                                  ("utilities-terminal-symbolic", "win.terminal", "Open in Terminal (Ctrl+Alt+T)"),
                                  ("document-properties-symbolic", "win.properties", "Properties (Alt+Enter)")):
            b = Gtk.Button(icon_name=icon, action_name=action, tooltip_text=tip)
            b.add_css_class("flat")
            cmd.append(b)
        spacer = Gtk.Box(hexpand=True)
        cmd.append(spacer)
        hidden_btn = Gtk.ToggleButton(icon_name="view-reveal-symbolic", action_name="win.show-hidden",
                                      tooltip_text="Show hidden files (Ctrl+H)")
        hidden_btn.add_css_class("flat")
        cmd.append(hidden_btn)
        preview_btn = Gtk.ToggleButton(icon_name="view-dual-symbolic", action_name="win.show-preview",
                                       tooltip_text="Preview pane (Alt+P)")
        preview_btn.add_css_class("flat")
        cmd.append(preview_btn)
        split_btn = Gtk.ToggleButton(icon_name="view-paged-symbolic", action_name="win.split-view",
                                     tooltip_text="Split into two file panes (F3)")
        split_btn.add_css_class("flat")
        cmd.append(split_btn)
        self.jobs_btn = Gtk.MenuButton(icon_name="emblem-synchronizing-symbolic", tooltip_text="File operations",
                                       visible=False)
        self.jobs_btn.add_css_class("flat")
        self.jobs_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.jobs_list.set_margin_top(8)
        self.jobs_list.set_margin_bottom(8)
        self.jobs_list.set_margin_start(8)
        self.jobs_list.set_margin_end(8)
        self.jobs_list.set_size_request(320, -1)
        pop = Gtk.Popover(child=self.jobs_list)
        self.jobs_btn.set_popover(pop)
        cmd.append(self.jobs_btn)
        toolbar_view.add_top_bar(cmd)

        # --- body
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.paned.set_shrink_start_child(False)
        self.paned.set_resize_start_child(False)
        self.sidebar = Sidebar(self)
        self.sidebar.set_size_request(180, -1)
        self.sidebar.connect("open-location", self._on_sidebar_open)
        self.places_btn.set_popover(self.sidebar.menu_popover)
        self.places_btn.set_visible(self.cfg.get("places_mode") == "menu")
        self.paned.set_start_child(self.sidebar)

        # main pane (tabs) and, when split, a second file pane beside it
        self.main_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.main_pane.add_css_class("sietch-pane")
        self.main_pane.append(self.tab_view)
        self.tab_view.set_vexpand(True)
        self.second_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, visible=False)
        self.second_pane.add_css_class("sietch-pane")
        self.split_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.split_paned.set_start_child(self.main_pane)
        self.split_paned.set_end_child(self.second_pane)
        self.split_paned.set_shrink_start_child(False)
        self.split_paned.set_shrink_end_child(False)
        for pane, second in ((self.main_pane, False), (self.second_pane, True)):
            focus = Gtk.EventControllerFocus()
            focus.connect("enter", lambda c, s=second: self._set_active_pane(s))
            pane.add_controller(focus)
            click = Gtk.GestureClick(button=0)
            click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            click.connect("pressed", lambda g, n, x, y, s=second: self._set_active_pane(s))
            pane.add_controller(click)
        self.paned.set_end_child(self.split_paned)
        self.paned.set_position(self.cfg.get("sidebar_width") or 250)
        self.paned.connect("notify::position",
                           lambda p, _: self.cfg.set("sidebar_width", p.get_position(), notify=False))
        toolbar_view.set_content(self.paned)

        self.search.set_key_capture_widget(self.split_paned)

    # ---------------------------------------------------------------- menus
    def _main_menu(self):
        m = Gio.Menu()
        s1 = Gio.Menu()
        s1.append("New Window", "win.new-window")
        s1.append("New Tab", "win.new-tab")
        s1.append("Reopen Closed Tab", "win.reopen-tab")
        s1.append("Connect to Server…", "win.connect-server")
        m.append_section(None, s1)
        s2 = Gio.Menu()
        s2.append("Show Hidden Files", "win.show-hidden")
        s2.append("Show Preview Pane", "win.show-preview")
        s2.append("Split View", "win.split-view")
        s2.append("Swap Panes", "win.swap-panes")
        m.append_section(None, s2)
        sp = Gio.Menu()
        sp.append("Print File List…", "win.print")
        m.append_section(None, sp)
        s3 = Gio.Menu()
        s3.append("Preferences", "win.preferences")
        s3.append("Keyboard Shortcuts", "win.shortcuts")
        s3.append("About Sietch", "win.about")
        s3.append("Quit", "app.quit")
        m.append_section(None, s3)
        return m

    def _new_menu(self):
        m = Gio.Menu()
        s = Gio.Menu()
        s.append("New Folder", "win.new-folder")
        s.append("New File", "win.new-file")
        m.append_section(None, s)
        tmpl = self._templates_menu()
        if tmpl is not None:
            m.append_section("Templates", tmpl)
        return m

    def _templates_menu(self):
        files = commands.template_files(limit=40)
        if not files:
            return None
        m = Gio.Menu()
        for label, path in files:
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value("win.new-from-template", GLib.Variant("s", path))
            m.append_item(item)
        return m

    def _sort_menu(self):
        m = Gio.Menu()
        s = Gio.Menu()
        for cid, title in SORT_CHOICES:
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("win.sort-by", GLib.Variant("s", cid))
            s.append_item(item)
        m.append_section(None, s)
        o = Gio.Menu()
        for val, title in (("asc", "Ascending"), ("desc", "Descending")):
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("win.sort-order", GLib.Variant("s", val))
            o.append_item(item)
        m.append_section(None, o)
        f = Gio.Menu()
        f.append("Folders First", "win.folders-first")
        m.append_section(None, f)
        return m

    def _view_menu(self):
        m = Gio.Menu()
        s = Gio.Menu()
        for mode, title in VIEW_MODES:
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("win.view-mode", GLib.Variant("s", mode))
            s.append_item(item)
        m.append_section(None, s)
        cols = Gio.Menu()
        for cid, title in COLUMNS:
            if cid in ("name", "location"):
                continue
            cols.append(title, f"win.col-{cid}")
        show = Gio.Menu()
        show.append_submenu("Columns", cols)
        show.append("Hidden Files", "win.show-hidden")
        show.append("Preview Pane", "win.show-preview")
        show.append("Split View", "win.split-view")
        show.append("Swap Panes", "win.swap-panes")
        show.append("Quick Access as Menu", "win.places-menu")
        m.append_section(None, show)
        return m

    def _tab_menu(self):
        m = Gio.Menu()
        m.append("Duplicate Tab", "win.tab-duplicate")
        m.append("Move to New Window", "win.tab-detach")
        s = Gio.Menu()
        s.append("Close Other Tabs", "win.tab-close-others")
        s.append("Close Tab", "win.tab-close")
        m.append_section(None, s)
        return m

    def build_item_menu(self, view):
        infos = view.selected_infos()
        m = Gio.Menu()
        if not infos:
            return self.build_background_menu(view)
        single = len(infos) == 1
        all_dirs = all(util.is_dir(i) for i in infos)
        in_trash = view.location is not None and view.location.get_uri().startswith("trash:")

        s = Gio.Menu()
        s.append("Open", "win.open")
        if not in_trash and all(util.is_runnable(i) for i in infos):
            s.append("Run", "win.run")
            s.append("Run in Terminal", "win.run-terminal")
        if all_dirs:
            s.append("Open in New Tab", "win.open-tab")
            s.append("Open in New Window", "win.open-window")
        if single and not util.is_dir(infos[0]) and is_markdown_name(infos[0].get_name()):
            s.append("Open in Document Panel", "win.open-doc")
        if single and not util.is_dir(infos[0]):
            ow = self._open_with_menu(infos[0])
            if ow is not None:
                s.append_submenu("Open With", ow)
        m.append_section(None, s)

        if view.image_count and any(slideshow.is_image(i) for i in infos):
            ss = Gio.Menu()
            ss.append("View as Slideshow", "win.slideshow")
            m.append_section(None, ss)

        cmds = self._commands_menu(infos)
        if cmds is not None:
            m.append_section(None, cmds)

        if in_trash:
            t = Gio.Menu()
            t.append("Restore", "win.restore")
            t.append("Delete Permanently", "win.delete")
            m.append_section(None, t)
            return m

        e = Gio.Menu()
        e.append("Cut", "win.cut")
        e.append("Copy", "win.copy")
        if single and all_dirs:
            e.append("Paste Into Folder", "win.paste-into")
        e.append("Copy Path", "win.copy-path")
        m.append_section(None, e)
        ct = Gio.Menu()
        other = self.other_view(view)
        if other is not None and other.location is not None and view.location is not None \
                and not other.location.equal(view.location):
            ct.append("Copy to Other Pane", "win.copy-to-other")
            ct.append("Move to Other Pane", "win.move-to-other")
        ct.append_submenu("Copy To", self._destinations_menu("win.copy-to", view))
        ct.append_submenu("Move To", self._destinations_menu("win.move-to", view))
        m.append_section(None, ct)

        f = Gio.Menu()
        if single:
            f.append("Rename…", "win.rename")
        f.append("Move to Trash", "win.trash")
        f.append("Delete Permanently", "win.delete")
        m.append_section(None, f)

        x = Gio.Menu()
        if single and all_dirs:
            uri = util.info_file(infos[0]).get_uri()
            if uri in self.cfg.get("pinned"):
                x.append("Unpin from Quick Access", "win.unpin")
            else:
                x.append("Pin to Quick Access", "win.pin")
        if all(util.is_archive(i.get_name()) for i in infos):
            x.append("Extract Here", "win.extract")
        x.append("Compress…", "win.compress")
        if single and all_dirs:
            x.append("Open in Terminal", "win.terminal-selected")
        m.append_section(None, x)

        p = Gio.Menu()
        p.append("Properties", "win.properties")
        m.append_section(None, p)
        return m

    def build_background_menu(self, view):
        m = Gio.Menu()
        in_trash = view.location is not None and view.location.get_uri().startswith("trash:")
        if in_trash:
            s = Gio.Menu()
            s.append("Empty Trash", "win.empty-trash")
            s.append("Refresh", "win.refresh")
            m.append_section(None, s)
            return m
        s = Gio.Menu()
        s.append("New Folder…", "win.new-folder")
        s.append("New File…", "win.new-file")
        tmpl = self._templates_menu()
        if tmpl is not None:
            s.append_submenu("New from Template", tmpl)
        m.append_section(None, s)
        e = Gio.Menu()
        e.append("Paste", "win.paste")
        e.append("Select All", "win.select-all")
        m.append_section(None, e)
        if view.image_count:
            ss = Gio.Menu()
            ss.append(f"Slideshow ({view.image_count} image{'s' if view.image_count != 1 else ''})", "win.slideshow")
            m.append_section(None, ss)
        v = Gio.Menu()
        v.append_submenu("Sort By", self._sort_menu())
        v.append_submenu("View", self._view_menu())
        v.append("Show Hidden Files", "win.show-hidden")
        v.append("Refresh", "win.refresh")
        m.append_section(None, v)
        bg_cmds = self._commands_menu(None, background=True)
        if bg_cmds is not None:
            m.append_section(None, bg_cmds)
        x = Gio.Menu()
        if view.location is not None and view.location.get_path():
            x.append("Open in Terminal", "win.terminal")
        if view.location is not None:
            if view.location.get_uri() in self.cfg.get("pinned"):
                x.append("Unpin Folder from Quick Access", "win.unpin-current")
            else:
                x.append("Pin Folder to Quick Access", "win.pin-current")
        x.append("Print File List…", "win.print")
        x.append("Properties", "win.properties-current")
        m.append_section(None, x)
        return m

    def _commands_menu(self, infos, background=False):
        """Menu section with the user's custom commands that fit the selection."""
        v = self.current()
        if background:
            if v is None or v.location is None or not v.location.get_path():
                return None
            info = self._folder_info(v.location)
            infos = [info] if info is not None else []
        m = Gio.Menu()
        for idx, cmd in enumerate(self.cfg.get("custom_commands") or []):
            if not cmd.get("name") or not cmd.get("command"):
                continue
            if background and not cmd.get("background"):
                continue
            if not commands.applies(cmd, infos):
                continue
            item = Gio.MenuItem.new(cmd["name"], None)
            action = "win.run-command-folder" if background else "win.run-command"
            item.set_action_and_target_value(action, GLib.Variant("i", idx))
            m.append_item(item)
        return m if m.get_n_items() else None

    @staticmethod
    def _folder_info(gfile):
        try:
            info = gfile.query_info("standard::name,standard::type,standard::display-name",
                                    Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error:
            return None
        info.set_attribute_object("standard::file", gfile)
        return info

    def _run_command(self, idx, background=False):
        cmds = self.cfg.get("custom_commands") or []
        v = self.current()
        if not (0 <= idx < len(cmds)) or v is None:
            return
        if background:
            info = self._folder_info(v.location)
            infos = [info] if info is not None else []
        else:
            infos = v.selected_infos()
        if not commands.applies(cmds[idx], infos):
            return
        folder = v.location.get_path() if v.location else None
        commands.run(cmds[idx], infos, folder, self)

    def _destinations_menu(self, action, view):
        """Copy To / Move To submenu: Choose Folder…, then recent destinations,
        folders open in other tabs, Home and the pinned folders."""
        m = Gio.Menu()
        choose = Gio.MenuItem.new("Choose Folder…", None)
        choose.set_action_and_target_value(action, GLib.Variant("s", ""))
        m.append_item(choose)
        here = view.location.get_uri() if view.location else None
        sections = [
            ("Recent", list(self.cfg.get("recent_destinations") or [])),
            ("Open Tabs", [v.location.get_uri() for v in _all_views() if v.location is not None]),
            ("Quick Access", [Gio.File.new_for_path(GLib.get_home_dir()).get_uri()] + list(self.cfg.get("pinned"))),
        ]
        home = GLib.get_home_dir()

        def short(path):
            return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path

        seen = {here}
        for title, uris in sections:
            sec = Gio.Menu()
            for uri in uris:
                if uri in seen or not uri.startswith(("file:", "smb:", "sftp:", "ftp:", "dav", "nfs:")):
                    continue
                seen.add(uri)
                f = Gio.File.new_for_uri(uri)
                label = f.get_basename() if f.get_path() != home else "Home"
                parent = f.get_parent()
                if parent is not None and f.get_path() != home:
                    label += f"  ({short(util.display_path(parent))})"
                item = Gio.MenuItem.new(label, None)
                item.set_action_and_target_value(action, GLib.Variant("s", uri))
                sec.append_item(item)
                if sec.get_n_items() >= 8:
                    break
            if sec.get_n_items():
                m.append_section(title, sec)
        return m

    def _copy_to(self, uri, move):
        files = self._sel_files()
        if not files:
            return
        if uri:
            self._transfer(files, Gio.File.new_for_uri(uri), move)
            return
        v = self.current()
        fd = Gtk.FileDialog(title=("Move" if move else "Copy") + f" {len(files)} item{'s' if len(files) != 1 else ''} to…",
                            accept_label="Move Here" if move else "Copy Here", modal=True)
        if v and v.location:
            fd.set_initial_folder(v.location)

        def done(d, res):
            try:
                dest = d.select_folder_finish(res)
            except GLib.Error:
                return  # cancelled
            if dest is not None:
                self._transfer(files, dest, move)
        fd.select_folder(self, None, done)

    def _transfer(self, files, dest, move):
        for f in files:
            if dest.equal(f) or dest.has_prefix(f):
                util.show_error(self, "Cannot copy a folder into itself" if not move else "Cannot move a folder into itself",
                                f"“{f.get_basename()}” contains the destination folder.")
                return
        if move and all(f.get_parent() is not None and f.get_parent().equal(dest) for f in files):
            return  # already there
        recent = [u for u in (self.cfg.get("recent_destinations") or []) if u != dest.get_uri()]
        self.cfg.set("recent_destinations", [dest.get_uri()] + recent[:4])
        self.fileops.copy(files, dest, self, move=move)

    def _open_with_menu(self, info):
        ct = info.get_content_type()
        if not ct:
            return None
        apps = Gio.AppInfo.get_recommended_for_type(ct) or []
        seen = {a.get_id() for a in apps}
        for a in Gio.AppInfo.get_all_for_type(ct) or []:
            if a.get_id() not in seen:
                apps.append(a)
                seen.add(a.get_id())
        if not apps:
            return None
        m = Gio.Menu()
        for a in apps[:15]:
            item = Gio.MenuItem.new(a.get_display_name(), None)
            item.set_action_and_target_value("win.open-with", GLib.Variant("s", a.get_id()))
            m.append_item(item)
        return m

    # ================================================================ actions
    def _build_actions(self):
        simple = {
            "new-tab": lambda: self.add_tab(self.current().location if self.current() else None),
            "new-window": lambda: util.app().new_window([self.current().location] if self.current() else None),
            "close-tab": self._close_current_tab,
            "swap-panes": self._swap_panes,
            "focus-other-pane": self._focus_other_pane,
            "copy-to-other": lambda: self._copy_to_other(False),
            "move-to-other": lambda: self._copy_to_other(True),
            "reopen-tab": self._reopen_tab,
            "back": lambda: self._cv("go_back"),
            "forward": lambda: self._cv("go_forward"),
            "up": lambda: self._cv("go_up"),
            "refresh": lambda: self._cv("reload"),
            "location": lambda: self.address.edit(),
            "search": self._focus_search,
            "open": lambda: self._cv("open_selected", "here"),
            "open-tab": lambda: self._cv("open_selected", "tab"),
            "open-window": lambda: self._cv("open_selected", "window"),
            "open-doc": lambda: self._sel_files() and self._cv("open_doc", self._sel_files()[0]),
            "run": lambda: self._run_selected(False),
            "run-terminal": lambda: self._run_selected(True),
            "cut": lambda: self._clip(True),
            "copy": lambda: self._clip(False),
            "paste": self._paste,
            "paste-into": self._paste_into,
            "rename": self._rename,
            "trash": self._trash,
            "delete": self._delete,
            "copy-path": self._copy_path,
            "pin": lambda: self._pin([f.get_uri() for f in self._sel_files()], True),
            "unpin": lambda: self._pin([f.get_uri() for f in self._sel_files()], False),
            "pin-current": lambda: self.current() and self._pin([self.current().location.get_uri()], True),
            "unpin-current": lambda: self.current() and self._pin([self.current().location.get_uri()], False),
            "extract": lambda: archive.extract(self.fileops, self._sel_files(), self),
            "compress": lambda: dialogs.compress(self, self.fileops, self._sel_files()),
            "terminal": self._terminal,
            "terminal-selected": self._terminal_selected,
            "properties": self._properties,
            "properties-current": lambda: self.current() and self.show_properties([self.current().location]),
            "new-folder": self._new_folder,
            "new-file": lambda: self._new_file(None),
            "select-all": lambda: self._cv("select_all"),
            "restore": lambda: self.fileops.restore(self._sel_files(), self),
            "empty-trash": lambda: self.fileops.empty_trash(self),
            "undo": lambda: self.fileops.undo(self),
            "connect-server": lambda: dialogs.connect_server(self, lambda f: self._open(f, "here")),
            "preferences": lambda: dialogs.show_preferences(self),
            "about": self._about,
            "shortcuts": self._shortcuts_dialog,
            "context-menu": lambda: self._cv("popup_context_menu"),
            "slideshow": self._slideshow,
            "print": lambda: printlist.print_folder(self, self.current()),
            "tab-duplicate": self._tab_duplicate,
            "tab-detach": self._tab_detach,
            "tab-close": self._tab_close_menu,
            "tab-close-others": self._tab_close_others,
        }
        for name, cb in simple.items():
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda act, param, cb=cb: cb())
            self.add_action(a)

        for name, cb in (("run-command", lambda i: self._run_command(i)),
                         ("run-command-folder", lambda i: self._run_command(i, background=True))):
            a = Gio.SimpleAction.new(name, GLib.VariantType.new("i"))
            a.connect("activate", lambda act, param, cb=cb: cb(param.get_int32()))
            self.add_action(a)
        for name, cb in (("open-with", self._open_with), ("new-from-template", self._new_from_template),
                         ("copy-to", lambda u: self._copy_to(u, False)), ("move-to", lambda u: self._copy_to(u, True))):
            a = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            a.connect("activate", lambda act, param, cb=cb: cb(param.get_string()))
            self.add_action(a)

        def bool_action(name, key):
            a = Gio.SimpleAction.new_stateful(name, None, GLib.Variant("b", bool(self.cfg.get(key))))
            a.connect("activate", lambda act, p: self.cfg.set(key, not self.cfg.get(key)))
            self.add_action(a)

        bool_action("show-hidden", "show_hidden")
        bool_action("show-preview", "show_preview")
        bool_action("folders-first", "folders_first")
        a = Gio.SimpleAction.new_stateful("places-menu", None,
                                          GLib.Variant("b", self.cfg.get("places_mode") == "menu"))
        a.connect("activate", lambda act, p: self.cfg.set(
            "places_mode", "panel" if self.cfg.get("places_mode") == "menu" else "menu"))
        self.add_action(a)
        a = Gio.SimpleAction.new_stateful("split-view", None, GLib.Variant("b", False))
        a.connect("activate", lambda act, p: self.set_split(self.second is None))
        self.add_action(a)
        a = Gio.SimpleAction.new("open-places", None)
        a.connect("activate", lambda *_: self.places_btn.get_visible() and self.places_btn.popup())
        self.add_action(a)

        a = Gio.SimpleAction.new_stateful("view-mode", GLib.VariantType.new("s"),
                                          GLib.Variant("s", self.cfg.get("view_mode")))
        a.connect("activate", lambda act, p: self.cfg.set("view_mode", p.get_string()))
        self.add_action(a)
        a = Gio.SimpleAction.new_stateful("sort-by", GLib.VariantType.new("s"),
                                          GLib.Variant("s", self.cfg.get("sort_column")))
        a.connect("activate", lambda act, p: self.cfg.set("sort_column", p.get_string()))
        self.add_action(a)
        a = Gio.SimpleAction.new_stateful("sort-order", GLib.VariantType.new("s"),
                                          GLib.Variant("s", "desc" if self.cfg.get("sort_desc") else "asc"))
        a.connect("activate", lambda act, p: self.cfg.set("sort_desc", p.get_string() == "desc"))
        self.add_action(a)
        for cid, _ in COLUMNS:
            if cid in ("name", "location"):
                continue
            a = Gio.SimpleAction.new_stateful(f"col-{cid}", None, GLib.Variant("b", self.cfg.column_visible(cid)))
            a.connect("activate", lambda act, p, c=cid: self.cfg.set_column_visible(c, not self.cfg.column_visible(c)))
            self.add_action(a)

    def _build_shortcuts(self):
        """File shortcuts that must not steal keys from text entries."""
        ctrl = Gtk.ShortcutController()
        ctrl.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        for accel, action in (("<Control>c", "copy"), ("<Control>x", "cut"), ("<Control>v", "paste"),
                              ("<Control>a", "select-all"), ("<Control>z", "undo"), ("Delete", "trash"),
                              ("KP_Delete", "trash"), ("<Shift>Delete", "delete"), ("F2", "rename"),
                              ("BackSpace", "back"), ("<Alt>Return", "properties"), ("Menu", "context-menu"),
                              ("<Shift>F10", "context-menu"), ("<Control><Shift>c", "copy-path"),
                              ("<Control>Return", "open-tab"), ("<Shift>Return", "open-window")):
            trigger = Gtk.ShortcutTrigger.parse_string(accel)
            cb = Gtk.CallbackAction.new(lambda w, args, name=action: self._guarded(name))
            ctrl.add_shortcut(Gtk.Shortcut.new(trigger, cb))
        self.add_controller(ctrl)

        # Type-to-search makes the search box capture keys before they reach the file list, and it
        # treats Delete and BackSpace as text editing even when the box is empty. Handle those first.
        early = Gtk.EventControllerKey()
        early.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        early.connect("key-pressed", self._on_early_key)
        self.add_controller(early)

    def _on_early_key(self, ctrl, keyval, keycode, state):
        mods = state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK |
                        Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.SHIFT_MASK)
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete):
            if mods == 0:
                return self._guarded("trash")
            if mods == Gdk.ModifierType.SHIFT_MASK:
                return self._guarded("delete")
        elif keyval == Gdk.KEY_BackSpace and mods == 0 and not self.search.get_text():
            # with a filter typed, BackSpace keeps editing it
            return self._guarded("back")
        return False

    def _guarded(self, name):
        focus = self.get_focus()
        if isinstance(focus, (Gtk.Text, Gtk.TextView, Gtk.Editable)):
            return False
        if isinstance(focus, Gtk.Label) and focus.get_selectable():
            return False
        self.activate_action(f"win.{name}", None)
        return True

    def _update_actions(self):
        v = self.current()
        sel = v.selected_infos() if v else []

        def en(name, value):
            act = self.lookup_action(name)
            if act is not None:
                act.set_enabled(bool(value))
        en("back", v and v.can_go_back())
        en("forward", v and v.can_go_forward())
        en("up", v and v.location is not None and v.location.get_parent() is not None)
        for name in ("cut", "copy", "trash", "delete", "copy-path", "open", "compress"):
            en(name, sel)
        en("rename", len(sel) == 1)
        en("undo", self.fileops.can_undo())
        en("terminal", v and v.location is not None and v.location.get_path())
        en("reopen-tab", self._closed_tabs)
        other = self.other_view(v) if v else None
        movable = bool(sel and other is not None and other.location is not None and v.location is not None
                       and not other.location.equal(v.location))
        en("copy-to-other", movable)
        en("move-to-other", movable)
        en("swap-panes", self.second is not None)
        en("focus-other-pane", self.second is not None)

    def _cv(self, method, *args):
        v = self.current()
        if v is not None:
            getattr(v, method)(*args)

    def _sel_files(self):
        v = self.current()
        return [f for f in v.selected_files() if f is not None] if v else []

    # ---------------------------------------------------------------- action implementations
    def _slideshow(self):
        v = self.current()
        if v is not None and v.image_count:
            self._last_slideshow = slideshow.start_for_view(self, v)

    def _update_slideshow(self):
        v = self.current()
        n = v.image_count if v is not None else 0
        self.slideshow_btn.set_visible(n > 0)
        sel_images = len([i for i in v.selected_infos() if slideshow.is_image(i)]) if v else 0
        self.slideshow_btn.set_tooltip_text(
            f"Slideshow of the {sel_images} selected images (F11)" if sel_images >= 2
            else f"Slideshow of the {n} image{'s' if n != 1 else ''} here (F11)")
        act = self.lookup_action("slideshow")
        if act is not None:
            act.set_enabled(n > 0)

    def _focus_search(self):
        self.search.grab_focus()
        self.search.select_region(0, -1)

    def _clip(self, cut):
        files = self._sel_files()
        if files:
            self.fileops.set_clipboard(self.get_display(), files, cut)
            n = len(files)
            self.show_toast(f"{n} item{'s' if n != 1 else ''} {'cut' if cut else 'copied'}", timeout=2)

    def _paste(self):
        v = self.current()
        if v and v.location:
            self.fileops.paste(self.get_display(), v.location, self)

    def _paste_into(self):
        files = self._sel_files()
        if len(files) == 1:
            self.fileops.paste(self.get_display(), files[0], self)

    def _rename(self):
        v = self.current()
        infos = v.selected_infos() if v else []
        if len(infos) != 1:
            return
        info = infos[0]
        f = util.info_file(info)
        is_dir = util.is_dir(info)

        def do(name):
            new = self.fileops.rename(f, name, self)
            if new is not None:
                v.select_name_when_ready(new.get_basename())
        dialogs.ask_name(self, "Rename", info.get_display_name(), do, parent_dir=f.get_parent(),
                         select_stem=not is_dir, action_label="Rename", rename=True)

    def _trash(self):
        v = self.current()
        if v and v.location and v.location.get_uri().startswith("trash:"):
            self._delete()
            return
        files = self._sel_files()
        if files:
            self.fileops.trash(files, self)

    def _delete(self):
        files = self._sel_files()
        if files:
            self.fileops.delete(files, self)

    def _copy_path(self):
        files = self._sel_files()
        if not files and self.current():
            files = [self.current().location]
        text = "\n".join(f.get_path() or f.get_uri() for f in files)
        self.get_display().get_clipboard().set(text)
        self.show_toast("Path copied", timeout=2)

    def _pin(self, uris, pin):
        pinned = list(self.cfg.get("pinned"))
        for u in uris:
            if pin and u not in pinned:
                pinned.append(u)
            elif not pin and u in pinned:
                pinned.remove(u)
        self.cfg.set("pinned", pinned)

    def _run_selected(self, in_terminal):
        v = self.current()
        infos = v.selected_infos() if v else []
        if not infos or not all(util.is_runnable(i) for i in infos):
            return  # also guards the shortcut-less action against stale selections
        for info in infos:
            util.run_program(util.info_file(info).get_path(), self, in_terminal)

    def _terminal(self):
        v = self.current()
        if v and v.location and v.location.get_path():
            util.open_terminal(v.location.get_path(), self)

    def _terminal_selected(self):
        files = self._sel_files()
        if files and files[0].get_path():
            util.open_terminal(files[0].get_path(), self)

    def _properties(self):
        files = self._sel_files()
        if not files and self.current():
            files = [self.current().location]
        self.show_properties(files)

    def show_properties(self, files):
        dialogs.show_properties(self, files)

    def _new_folder(self):
        v = self.current()
        if not v or not v.location:
            return
        initial = util.unique_child(v.location, "New Folder").get_basename()

        def do(name):
            if self.fileops.new_folder(v.location, name, self) is not None:
                v.select_name_when_ready(name)
        dialogs.ask_name(self, "New Folder", initial, do, parent_dir=v.location, select_stem=False)

    def _new_file(self, template):
        v = self.current()
        if not v or not v.location:
            return
        loc = v.location

        def do(name, template_path):
            tmpl = Gio.File.new_for_path(template_path) if template_path else None
            if self.fileops.new_file(loc, name, self, tmpl) is not None:
                v.select_name_when_ready(name)
        dialogs.new_file_dialog(self, loc, commands.template_files(),
                                template.get_path() if template else None, do)

    def _new_from_template(self, path):
        self._new_file(Gio.File.new_for_path(path))

    def _open_with(self, app_id):
        files = self._sel_files()
        app = next((a for a in Gio.AppInfo.get_all() if a.get_id() == app_id), None)
        if app is None or not files:
            return
        try:
            ctx = self.get_display().get_app_launch_context()
            app.launch(files, ctx)
        except GLib.Error as e:
            util.show_error(self, "Could not open file", e.message)

    def _about(self):
        about = Adw.AboutDialog(
            application_name="Sietch", application_icon=util.APP_ID, version=util.app().version,
            developer_name="Sietch contributors",
            comments="A fast, friendly file explorer with tabs, previews and folder readmes.",
            license_type=Gtk.License.MIT_X11)
        about.present(self)

    def _shortcuts_dialog(self):
        groups = [
            ("Tabs & Windows", [("Ctrl+T", "New tab"), ("Ctrl+W", "Close tab"), ("Ctrl+Shift+T", "Reopen closed tab"),
                                ("Ctrl+N", "New window"), ("Ctrl+Tab / Ctrl+PgDn", "Next tab"),
                                ("Middle-click folder", "Open in new tab"), ("Ctrl+Enter", "Open selection in new tab")]),
            ("Split View", [("F3", "Split into two file panes / close the second"),
                            ("F6", "Switch to the other pane"), ("Ctrl+Shift+F5", "Copy selection to the other pane"),
                            ("Ctrl+Shift+F6", "Move selection to the other pane")]),
            ("Navigation", [("Alt+Left / Backspace", "Back"), ("Alt+Right", "Forward"), ("Alt+Up", "Parent folder"),
                            ("Ctrl+L", "Edit address"), ("Ctrl+F", "Search"), ("F5 / Ctrl+R", "Refresh")]),
            ("Files", [("Ctrl+Shift+N", "New folder"), ("Ctrl+Alt+N", "New file"), ("F2", "Rename"),
                       ("Ctrl+C / X / V", "Copy / Cut / Paste"), ("Delete", "Move to Trash"),
                       ("Shift+Delete", "Delete permanently"), ("Ctrl+Z", "Undo"), ("Ctrl+A", "Select all"),
                       ("Ctrl+Shift+C", "Copy path"), ("Alt+Enter", "Properties"), ("Ctrl+Alt+T", "Open terminal here")]),
            ("View", [("Ctrl+1 … 4", "Details / List / Icons / Large icons"), ("Ctrl+H", "Show hidden files"),
                      ("Alt+P", "Preview pane"), ("F11", "Slideshow of the images here"), ("F4", "Quick Access menu (menu mode)"),
                      ("Ctrl+P", "Print the file list / save as PDF"), ("Ctrl+,", "Preferences")]),
        ]
        dlg = Adw.Dialog(title="Keyboard Shortcuts", content_width=520, content_height=620)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        for title, rows in groups:
            g = Adw.PreferencesGroup(title=title)
            for keys, desc in rows:
                r = Adw.ActionRow(title=desc)
                lbl = Gtk.Label(label=keys)
                lbl.add_css_class("dim-label")
                r.add_suffix(lbl)
                g.add(r)
            page.add(g)
        tv.set_content(page)
        dlg.set_child(tv)
        dlg.present(self)

    # ================================================================ tabs
    def current(self):
        if self.second is not None and self._second_active:
            return self.second
        return self.main_view()

    def main_view(self):
        page = self.tab_view.get_selected_page()
        return page.get_child() if page is not None else None

    def other_view(self, view):
        """The view in the other pane, or None when the window is not split."""
        if self.second is None:
            return None
        return self.main_view() if view is self.second else self.second

    # ================================================================ split view
    def set_split(self, split, location=None, focus=True):
        if split == (self.second is not None):
            return
        if split:
            if location is None:
                cur = self.main_view()
                location = cur.location if cur is not None else None
            if location is None:
                location = Gio.File.new_for_path(GLib.get_home_dir())
            self.second = FolderView(location)
            self.second.set_vexpand(True)
            self._connect_view(self.second)
            self.second_pane.append(self.second)
            self.second_pane.set_visible(True)
            self.add_css_class("sietch-split")
            GLib.idle_add(self._center_split)
            if focus:
                self._set_active_pane(True)
                GLib.idle_add(lambda: self.second is not None and self.second.focus_view() and False)
            else:
                self._set_active_pane(False)
        else:
            view, self.second = self.second, None
            self._second_active = False
            for h in self._view_handlers.pop(view, []):
                view.disconnect(h)
            self.second_pane.remove(view)
            view._on_destroy()
            self.second_pane.set_visible(False)
            self.remove_css_class("sietch-split")
            self.main_pane.remove_css_class("active")
            self._on_selected_page_changed()
        act = self.lookup_action("split-view")
        if act is not None:
            act.set_state(GLib.Variant("b", split))
        util.app().save_session_soon()

    def _center_split(self):
        width = self.split_paned.get_width()
        if width <= 0:
            return self.second is not None  # not allocated yet
        self.split_paned.set_position(width // 2)
        return False

    def _set_active_pane(self, second):
        second = bool(second) and self.second is not None
        changed = second != self._second_active
        self._second_active = second
        self.main_pane.set_css_classes(["sietch-pane"] + (["active"] if self.second is not None and not second else []))
        self.second_pane.set_css_classes(["sietch-pane"] + (["active"] if second else []))
        if changed:
            self._refresh_for_current()

    def _focus_other_pane(self):
        if self.second is None:
            return
        self._set_active_pane(not self._second_active)
        self.focus_current_view()

    def _swap_panes(self):
        main = self.main_view()
        if self.second is None or main is None or main.location is None or self.second.location is None:
            return
        a, b = main.location, self.second.location
        main.navigate(b)
        self.second.navigate(a)

    def _copy_to_other(self, move):
        v = self.current()
        other = self.other_view(v) if v else None
        files = self._sel_files()
        if other is None or other.location is None or not files:
            return
        self._transfer(files, other.location, move)

    def split_location(self):
        if self.second is not None and self.second.location is not None:
            return self.second.location.get_uri()
        return None

    def focus_current_view(self):
        v = self.current()
        if v is not None:
            v.focus_view()

    def add_tab(self, location=None, select=True, position=None):
        if location is None:
            location = Gio.File.new_for_path(GLib.get_home_dir())
        view = FolderView(location)
        if position is None:
            cur = self.tab_view.get_selected_page()
            page = self.tab_view.add_page(view, cur) if cur is not None else self.tab_view.append(view)
        else:
            page = self.tab_view.insert(view, position)
        self._update_tab(view)
        if select:
            self.tab_view.set_selected_page(page)
        return view

    def _on_page_attached(self, tabview, page, position):
        view = page.get_child()
        self._connect_view(view)
        self._update_tab(view)
        util.app().save_session_soon()

    def _connect_view(self, view):
        self._view_handlers[view] = [
            view.connect("location-changed", self._on_view_location_changed),
            view.connect("selection-changed", lambda v: v is self.current() and (self._update_actions(),
                                                                                 self._update_slideshow())),
            view.connect("open-location", lambda v, f, where: self._open(f, where)),
            view.connect("images-changed", lambda v: v is self.current() and self._update_slideshow()),
        ]

    def _on_page_detached(self, tabview, page, position):
        view = page.get_child()
        for h in self._view_handlers.pop(view, []):
            view.disconnect(h)
        util.app().save_session_soon()

    def _on_close_page(self, tabview, page):
        view = page.get_child()
        if view.location is not None:
            self._closed_tabs.append(view.location)
            del self._closed_tabs[:-20]
        tabview.close_page_finish(page, True)
        self._update_actions()
        return True

    def _on_n_pages(self, tabview, pspec):
        if tabview.get_n_pages() == 0:
            self.close()

    def _on_create_window(self, tabview):
        win = util.app().new_window(locations=[])
        return win.tab_view

    def _close_current_tab(self):
        if self.second is not None and self._second_active:
            self.set_split(False)
            return
        page = self.tab_view.get_selected_page()
        if page is not None:
            self.tab_view.close_page(page)

    def _reopen_tab(self):
        if self._closed_tabs:
            self.add_tab(self._closed_tabs.pop())

    def _menu_page(self):
        return getattr(self, "_menu_target", None) or self.tab_view.get_selected_page()

    def _on_tab_setup_menu(self, tabview, page):
        self._menu_target = page

    def _tab_duplicate(self):
        page = self._menu_page()
        if page:
            self.add_tab(page.get_child().location)

    def _tab_detach(self):
        page = self._menu_page()
        if page and self.tab_view.get_n_pages() > 1:
            win = util.app().new_window(locations=[])
            self.tab_view.transfer_page(page, win.tab_view, 0)

    def _tab_close_menu(self):
        page = self._menu_page()
        if page:
            self.tab_view.close_page(page)

    def _tab_close_others(self):
        page = self._menu_page()
        if page:
            self.tab_view.close_other_pages(page)

    def _on_tab_drop(self, tabbar, page, value):
        files = list(value.get_files()) if value is not None else []
        view = page.get_child()
        if files and view.location is not None:
            from .folderview import perform_drop
            perform_drop(self, None, files, view.location, drop_action())
            return True
        return False

    def _update_tab(self, view):
        if view is self.second or view.get_parent() is None:
            return
        page = self.tab_view.get_page(view)
        if page is None or view.location is None:
            return
        name = util.pretty_name(view.location)
        page.set_title(name)
        page.set_tooltip(util.display_path(view.location))
        page.set_icon(Gio.ThemedIcon.new(self._location_icon(view.location)))

    @staticmethod
    def _location_icon(gfile):
        uri = gfile.get_uri()
        if uri.startswith("trash:"):
            return "user-trash-symbolic"
        if uri.startswith("network:"):
            return "network-workgroup-symbolic"
        if gfile.get_path() == GLib.get_home_dir():
            return "user-home-symbolic"
        if gfile.get_path() is None:
            return "folder-remote-symbolic"
        return "folder-symbolic"

    def _on_selected_page_changed(self):
        self._menu_target = None
        if self.second is not None and self._second_active and self.main_view() is not None:
            self._set_active_pane(False)  # switching tabs works on the main pane
            return
        self._refresh_for_current()

    def _refresh_for_current(self):
        v = self.current()
        if v is None:
            return
        self.address.set_location(v.location)
        self._set_search_text(v.search_text, v.search_recursive)
        self._update_title(v)
        self._update_actions()
        self._update_slideshow()
        focus = self.get_focus()
        if focus is None or not focus.is_ancestor(v):
            GLib.idle_add(lambda: v.focus_view() and False)

    def _on_view_location_changed(self, view):
        self._update_tab(view)
        if view is self.current():
            self.address.set_location(view.location)
            self._set_search_text("", False)
            self._update_title(view)
            self._update_actions()
            if not self.search.has_focus() and not self.address.entry.has_focus():
                GLib.idle_add(lambda: view.focus_view() and False)
        util.app().save_session_soon()

    def _update_title(self, view):
        name = util.pretty_name(view.location) if view.location else "Sietch"
        self.set_title(f"{name} — Sietch")
        self.search.set_placeholder_text(f"Search {name}")

    def _open(self, gfile, where):
        if where == "tab":
            self.add_tab(gfile, select=False)
        elif where == "window":
            util.app().new_window([gfile])
        else:
            v = self.current()
            if v is None:
                self.add_tab(gfile)
            else:
                v.navigate(gfile)

    def _on_sidebar_open(self, sidebar, gfile, where):
        self._open(gfile, where)

    # ================================================================ search
    def _set_search_text(self, text, recursive):
        self.search.handler_block(self._search_handler)
        self.search.set_text(text)
        self.search.handler_unblock(self._search_handler)
        self.recursive_btn.handler_block_by_func(self._on_search_changed)
        self.recursive_btn.set_active(recursive)
        self.recursive_btn.handler_unblock_by_func(self._on_search_changed)

    def _on_search_changed(self, *_):
        v = self.current()
        if v is not None:
            v.set_search(self.search.get_text(), self.recursive_btn.get_active())

    def _on_stop_search(self, entry):
        entry.set_text("")
        self.focus_current_view()

    # ================================================================ jobs / toasts
    def show_toast(self, text, undo=False, timeout=5):
        toast = Adw.Toast.new(text)
        toast.set_timeout(timeout)
        if undo:
            toast.set_button_label("Undo")
            toast.set_action_name("win.undo")
        self.toasts.add_toast(toast)

    def _on_job_added(self, ops, job):
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        top = Gtk.Box(spacing=6)
        title = Gtk.Label(label=job.title, xalign=0, hexpand=True)
        title.add_css_class("heading")
        cancel = Gtk.Button(icon_name="process-stop-symbolic", tooltip_text="Cancel")
        cancel.add_css_class("flat")
        cancel.add_css_class("circular")
        cancel.connect("clicked", lambda *_: job.cancel())
        top.append(title)
        top.append(cancel)
        bar = Gtk.ProgressBar()
        status = Gtk.Label(xalign=0, ellipsize=3)
        status.add_css_class("caption")
        status.add_css_class("dim-label")
        row.append(top)
        row.append(bar)
        row.append(status)
        job._row = row

        def changed(j):
            if j.fraction < 0:
                bar.pulse()
            else:
                bar.set_fraction(j.fraction)
            status.set_text(j.status)
        job.connect("changed", changed)
        self.jobs_list.append(row)
        self.jobs_btn.set_visible(True)
        self.jobs_btn.add_css_class("accent")

    def _on_job_removed(self, ops, job):
        row = getattr(job, "_row", None)
        if row is not None and row.get_parent() is self.jobs_list:
            self.jobs_list.remove(row)
        if self.jobs_list.get_first_child() is None:
            self.jobs_btn.set_visible(False)
            self.jobs_btn.get_popover().popdown()

    # ================================================================ config / lifecycle
    def _on_cfg_changed(self, cfg, key):
        def state(name, variant):
            a = self.lookup_action(name)
            if a is not None and a.get_state() != variant:
                a.set_state(variant)
        if key == "show_hidden":
            state("show-hidden", GLib.Variant("b", bool(cfg.get(key))))
        elif key == "show_preview":
            state("show-preview", GLib.Variant("b", bool(cfg.get(key))))
        elif key == "folders_first":
            state("folders-first", GLib.Variant("b", bool(cfg.get(key))))
        elif key == "places_mode":
            state("places-menu", GLib.Variant("b", cfg.get(key) == "menu"))
            self.places_btn.set_visible(cfg.get(key) == "menu")
        elif key == "view_mode":
            state("view-mode", GLib.Variant("s", cfg.get(key)))
        elif key == "sort_column":
            state("sort-by", GLib.Variant("s", cfg.get(key)))
        elif key == "sort_desc":
            state("sort-order", GLib.Variant("s", "desc" if cfg.get(key) else "asc"))
        elif key == "columns":
            for cid, _ in COLUMNS:
                if cid not in ("name", "location"):
                    state(f"col-{cid}", GLib.Variant("b", cfg.column_visible(cid)))
        elif key == "pinned" and self.current():
            pass

    def tab_locations(self):
        locs = []
        for i in range(self.tab_view.get_n_pages()):
            v = self.tab_view.get_nth_page(i).get_child()
            if v.location is not None:
                locs.append(v.location.get_uri())
        page = self.tab_view.get_selected_page()
        active = self.tab_view.get_page_position(page) if page is not None else 0
        return locs, active

    def _on_close_request(self, *_):
        if not self.is_maximized():
            w, h = self.get_default_size()
            self.cfg.set("window_size", [w, h], notify=False)
        util.app().window_closing(self)
        self.cfg.disconnect(self._cfg_handler)
        for h in self._jobs_handlers:
            self.fileops.disconnect(h)
        return False

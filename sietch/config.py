"""Persistent settings stored as JSON in ~/.config/sietch/config.json."""

import copy
import json
import os

from gi.repository import GLib, GObject

DEFAULTS = {
    # Markdown header / footer
    "header_names": ["readme.md"],
    "footer_names": ["footer.md"],
    "show_header": True,
    "show_footer": True,
    "header_expanded": True,
    "footer_expanded": True,
    "md_max_height": 320,
    "header_bg": "default",          # default | none | any CSS color (e.g. rgba(…))
    "footer_bg": "default",
    "md_links_in_panel": True,       # open links to .md files in the side document panel
    "doc_width": 460,
    # Listing
    "show_hidden": False,
    "folders_first": True,
    "view_mode": "details",          # details | list | icons | large
    "sort_column": "name",
    "sort_desc": False,
    "columns": {
        "name": True, "size": True, "type": True, "modified": True,
        "created": False, "accessed": False, "permissions": False,
        "owner": False, "group": False,
    },
    "column_widths": {},
    "single_click": False,
    "size_units": "si",              # si (kB, 1000) | iec (KiB, 1024)
    "date_format": "%Y-%m-%d %H:%M",
    "thumbnails": True,
    "slideshow_interval": 5,
    "slideshow_loop": False,
    "thumbnail_max_mb": 50,
    # Window / session
    "restore_session": True,
    "session": [],
    "window_size": [1280, 800],
    "sidebar_width": 250,
    "tree_position": 330,
    "show_preview": False,
    "preview_width": 340,
    # Sidebar
    "places_mode": "panel",          # panel | menu (Quick Access as a toolbar menu)
    "pinned": [],
    "recent_destinations": [],       # last folders used with Copy To / Move To
    "servers": [],
    # Tools
    "terminal": "",                  # empty = auto-detect
    "templates_dir": "",             # empty = XDG Templates folder (~/Templates)
    "custom_commands": [
        {"name": "SHA-256 Checksum", "command": "sha256sum %F", "types": "files", "selection": "any",
         "extensions": "", "output": "dialog", "background": False},
    ],
}


class Config(GObject.Object):
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self, path=None):
        super().__init__()
        cfg_dir = os.environ.get("SIETCH_CONFIG_DIR") or os.path.join(GLib.get_user_config_dir(), "sietch")
        self.path = path or os.path.join(cfg_dir, "config.json")
        self.data = copy.deepcopy(DEFAULTS)
        self._save_id = 0
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                stored = json.load(fh)
        except (OSError, ValueError):
            return
        for key, value in stored.items():
            if key in DEFAULTS and isinstance(DEFAULTS[key], dict) and isinstance(value, dict):
                merged = copy.deepcopy(DEFAULTS[key])
                merged.update(value)
                self.data[key] = merged
            else:
                self.data[key] = value

    def get(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def set(self, key, value, notify=True):
        if self.data.get(key) == value:
            return
        self.data[key] = copy.deepcopy(value)
        self._schedule_save()
        if notify:
            self.emit("changed", key)

    def column_visible(self, name):
        return self.data["columns"].get(name, False)

    def set_column_visible(self, name, visible):
        cols = dict(self.data["columns"])
        cols[name] = visible
        self.set("columns", cols)

    def _schedule_save(self):
        if self._save_id:
            return
        self._save_id = GLib.timeout_add(400, self._save_now)

    def _save_now(self):
        self._save_id = 0
        self.save()
        return False

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2)
        os.replace(tmp, self.path)

    def flush(self):
        if self._save_id:
            GLib.source_remove(self._save_id)
            self._save_id = 0
        self.save()

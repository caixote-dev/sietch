"""User-defined context-menu commands.

A command is a dict stored in config["custom_commands"]:

    name        label shown in the menu
    command     command line; placeholders below
    types       "both" | "files" | "folders"     what the selection may contain
    selection   "any" | "single" | "multiple"    how many items it needs
    extensions  "jpg, png"  (optional; files must have one of these)
    output      "silent" | "dialog" | "terminal"
    background  bool: also offer it on the folder background (acts on the current folder)

Placeholders (each one becomes its own argument, so spaces and quotes in file
names are safe - no shell is involved):

    %f  path of each selected item - the command runs once per item
    %F  paths of all selected items - the command runs once
    %n  name of each item (runs once per item)      %N  all names
    %d  the current folder
    %%  a literal %

If the command has none of %f %F %n %N, the selected paths are appended (%F).
To use pipes or redirects, wrap it yourself, e.g.  sh -c 'du -sh "$@" | sort -h' _ %F
"""

import os
import shlex
import shutil
import subprocess
import threading

from gi.repository import Adw, GLib, Gtk

from . import util

EXAMPLES = [
    {"name": "SHA-256 Checksum", "command": "sha256sum %F", "types": "files", "selection": "any",
     "extensions": "", "output": "dialog", "background": False},
]

TYPE_LABELS = [("both", "Files and folders"), ("files", "Files only"), ("folders", "Folders only")]
SELECTION_LABELS = [("any", "One or more items"), ("single", "Exactly one item"), ("multiple", "Two or more items")]
OUTPUT_LABELS = [("silent", "Silent"), ("dialog", "Show output"), ("terminal", "In a terminal")]


def applies(cmd, infos):
    """Does this command apply to the selected Gio.FileInfo list?"""
    n = len(infos)
    if n == 0:
        return False
    sel = cmd.get("selection", "any")
    if sel == "single" and n != 1:
        return False
    if sel == "multiple" and n < 2:
        return False
    types = cmd.get("types", "both")
    for info in infos:
        is_dir = util.is_dir(info)
        if types == "files" and is_dir:
            return False
        if types == "folders" and not is_dir:
            return False
    exts = parse_extensions(cmd.get("extensions", ""))
    if exts:
        for info in infos:
            if util.is_dir(info):
                continue
            name = info.get_name().lower()
            if not any(name.endswith("." + e) for e in exts):
                return False
    # commands run on local paths only
    return all(util.info_file(i) is not None and util.info_file(i).get_path() for i in infos)


def parse_extensions(text):
    return [e.strip().lstrip(".").lower() for e in (text or "").replace(";", ",").split(",") if e.strip()]


def build_invocations(template, paths, folder):
    """Return a list of argv lists for the given selection."""
    argv = shlex.split(template)
    if not argv:
        return []
    joined = " ".join(argv)
    per_item = "%f" in joined or "%n" in joined
    if not any(tok in joined for tok in ("%f", "%F", "%n", "%N")):
        argv.append("%F")

    def expand(item):
        out = []
        for arg in argv:
            if arg == "%F":
                out.extend(paths)
            elif arg == "%N":
                out.extend(os.path.basename(p) for p in paths)
            else:
                a = arg.replace("%%", "\0")
                if item is not None:
                    a = a.replace("%f", item).replace("%n", os.path.basename(item))
                a = a.replace("%d", folder or "")
                if "%F" in a:
                    a = a.replace("%F", " ".join(paths))
                if "%N" in a:
                    a = a.replace("%N", " ".join(os.path.basename(p) for p in paths))
                out.append(a.replace("\0", "%"))
        return out

    if per_item:
        return [expand(p) for p in paths]
    return [expand(None)]


def terminal_argv(argv):
    """Wrap argv so it runs in a terminal window that stays open afterwards."""
    script = shlex.join(argv) + '; echo; read -r -p "[Process finished - press Enter to close]" _'
    inner = ["bash", "-c", script]
    custom = (util.config().get("terminal") or "").strip()
    if custom:
        base = [a for a in shlex.split(custom) if "{dir}" not in a]
        return base + ["-e"] + inner
    for exe, sep in (("x-terminal-emulator", "-e"), ("ptyxis", "--"), ("kgx", "--"),
                     ("gnome-terminal", "--"), ("konsole", "-e"), ("xfce4-terminal", "-x"),
                     ("tilix", "-e"), ("alacritty", "-e"), ("kitty", None), ("foot", None),
                     ("wezterm", "start"), ("xterm", "-e")):
        if shutil.which(exe):
            return [exe] + ([sep] if sep else []) + inner
    return None


def run(cmd, infos, folder, window):
    paths = [util.info_file(i).get_path() for i in infos]
    try:
        invocations = build_invocations(cmd.get("command", ""), paths, folder)
    except ValueError as e:
        util.show_error(window, f"“{cmd.get('name')}”: invalid command", str(e))
        return
    if not invocations:
        return
    output = cmd.get("output", "silent")
    name = cmd.get("name") or "Command"

    if output == "terminal":
        for argv in invocations:
            wrapped = terminal_argv(argv)
            if wrapped is None:
                util.show_error(window, "No terminal found", "Set a terminal command in Preferences.")
                return
            try:
                subprocess.Popen(wrapped, cwd=folder or None, start_new_session=True)
            except OSError as e:
                util.show_error(window, f"Could not run “{name}”", str(e))
        return

    def worker():
        chunks, failed = [], False
        for argv in invocations:
            try:
                res = subprocess.run(argv, cwd=folder or None, capture_output=True, text=True,
                                     errors="replace", stdin=subprocess.DEVNULL)
            except OSError as e:
                chunks.append(f"$ {shlex.join(argv)}\n{e}\n")
                failed = True
                continue
            text = (res.stdout or "") + (res.stderr or "")
            if len(invocations) > 1 or res.returncode != 0:
                text = f"$ {shlex.join(argv)}\n{text}"
            if res.returncode != 0:
                text += f"\n(exit status {res.returncode})\n"
                failed = True
            chunks.append(text)
        GLib.idle_add(done, "\n".join(chunks).strip(), failed)

    def done(text, failed):
        if output == "dialog" or failed:
            show_output(window, name, text or "(no output)", failed)
        elif window is not None and hasattr(window, "show_toast"):
            window.show_toast(f"“{name}” finished", timeout=3)
        return False

    threading.Thread(target=worker, daemon=True, name="sietch-command").start()


def show_output(window, title, text, failed=False):
    dlg = Adw.Dialog(title=title, content_width=620, content_height=420)
    tv = Adw.ToolbarView()
    header = Adw.HeaderBar()
    copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy output")
    copy.connect("clicked", lambda *_: dlg.get_clipboard().set(text))
    header.pack_start(copy)
    tv.add_top_bar(header)
    view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    for m in ("left", "right", "top", "bottom"):
        getattr(view, f"set_{m}_margin")(12)
    view.get_buffer().set_text(text)
    sw = Gtk.ScrolledWindow(vexpand=True)
    sw.set_child(view)
    if failed:
        banner = Adw.Banner(title="The command reported an error", revealed=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(banner)
        box.append(sw)
        tv.set_content(box)
    else:
        tv.set_content(sw)
    dlg.set_child(tv)
    dlg.present(window)


# ---------------------------------------------------------------- templates

def templates_dir():
    custom = (util.config().get("templates_dir") or "").strip()
    if custom:
        return os.path.expanduser(custom)
    path = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_TEMPLATES)
    if path and path != GLib.get_home_dir():
        return path
    return os.path.join(GLib.get_home_dir(), "Templates")


def template_files(limit=200):
    """[(label, path)] for every file in the templates folder (subfolders included)."""
    root = templates_dir()
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        rel = os.path.relpath(dirpath, root)
        for fn in sorted(filenames, key=str.casefold):
            if fn.startswith(".") or fn.endswith("~"):
                continue
            label = os.path.splitext(fn)[0] if not fn.startswith(".") else fn
            if rel != ".":
                label = f"{rel}/{label}"
            out.append((label, os.path.join(dirpath, fn)))
            if len(out) >= limit:
                return out
    return out

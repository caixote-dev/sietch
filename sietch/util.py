"""Small helpers shared across Sietch."""

import os
import shutil
import stat
import subprocess

from gi.repository import Gio, GLib, Gtk

APP_ID = "org.sietch.Sietch"

ARCHIVE_SUFFIXES = (
    ".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz",
    ".tar.zst", ".7z", ".rar", ".gz", ".bz2", ".xz", ".jar", ".iso",
)

TEXT_TYPES = (
    "application/json", "application/xml", "application/javascript",
    "application/x-shellscript", "application/x-yaml", "application/toml",
    "application/x-desktop", "application/sql", "application/x-php",
    "application/x-perl", "application/x-ruby", "application/x-python",
)


def app():
    return Gtk.Application.get_default()


def config():
    return app().config


def info_file(info):
    return info.get_attribute_object("standard::file")


def is_dir(info):
    return info.get_file_type() == Gio.FileType.DIRECTORY


def is_hidden(info):
    return info.get_is_hidden() or info.get_is_backup() or info.get_name().startswith(".")


def format_size(n):
    flags = GLib.FormatSizeFlags.IEC_UNITS if config().get("size_units") == "iec" else GLib.FormatSizeFlags.DEFAULT
    return GLib.format_size_full(n, flags)


def format_dt(dt):
    if dt is None:
        return ""
    try:
        return dt.to_local().format(config().get("date_format") or "%Y-%m-%d %H:%M") or ""
    except Exception:
        return ""


def mode_string(mode):
    if not mode:
        return ""
    return stat.filemode(mode)


def content_description(info):
    if is_dir(info):
        return "Folder"
    ct = info.get_content_type()
    if not ct:
        return ""
    return Gio.content_type_get_description(ct)


def display_path(gfile):
    if gfile is None:
        return ""
    path = gfile.get_path()
    if path and not gfile.get_uri().startswith(("trash:", "recent:", "network:")):
        return path
    return gfile.get_uri()


def pretty_name(gfile):
    """Human name for a location (used for tab titles)."""
    uri = gfile.get_uri()
    if uri.startswith("trash:///"):
        return "Trash" if uri.rstrip("/") == "trash:" else gfile.get_basename()
    if uri.rstrip("/") in ("network:", "network:/"):
        return "Network"
    if uri.startswith("recent:"):
        return "Recent"
    path = gfile.get_path()
    if path == GLib.get_home_dir():
        return "Home"
    if path == "/":
        return "File System"
    if path:
        return GLib.filename_display_basename(path)
    return gfile.get_basename() or uri


def parse_location(text, cwd=None):
    text = text.strip()
    if not text:
        return None
    if text.startswith("~"):
        text = os.path.expanduser(text)
    if "://" in text or text.startswith("/") or text.startswith("file:"):
        return Gio.File.new_for_commandline_arg(text)
    if cwd is not None:
        return cwd.resolve_relative_path(text)
    return Gio.File.new_for_commandline_arg(text)


def unique_child(parent, name):
    """Return a child of parent named like `name` that does not exist yet."""
    child = parent.get_child(name)
    if not child.query_exists(None):
        return child
    stem, ext = split_ext(name)
    i = 2
    while True:
        child = parent.get_child(f"{stem} ({i}){ext}")
        if not child.query_exists(None):
            return child
        i += 1


def split_ext(name):
    lower = name.lower()
    for suf in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst"):
        if lower.endswith(suf) and len(name) > len(suf):
            return name[: -len(suf)], name[-len(suf):]
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    stem, ext = os.path.splitext(name)
    return stem, ext


def is_archive(name):
    return name.lower().endswith(ARCHIVE_SUFFIXES)


def is_textual(content_type):
    if not content_type:
        return False
    if content_type.startswith("text/"):
        return True
    if content_type in TEXT_TYPES:
        return True
    return Gio.content_type_is_a(content_type, "text/plain")


def is_runnable(info):
    """A local program the user can run: executable, and a binary or a script with #!.
    (Text files on FAT/NTFS drives carry the execute bit too; they do not count.)"""
    if info is None or info.get_file_type() != Gio.FileType.REGULAR:
        return False
    f = info_file(info)
    path = f.get_path() if f is not None else None
    if not path or not os.access(path, os.X_OK):
        return False
    ctype = info.get_content_type() or ""
    if not Gio.content_type_can_be_executable(ctype):
        return False
    if Gio.content_type_is_a(ctype, "text/plain"):
        try:
            with open(path, "rb") as fh:
                return fh.read(2) == b"#!"
        except OSError:
            return False
    return True


def run_program(path, window=None, in_terminal=False):
    """Start an executable file in its own folder, detached from Sietch."""
    folder = os.path.dirname(path)
    argv = [path]
    if in_terminal:
        from .commands import terminal_argv
        argv = terminal_argv(argv)
        if argv is None:
            show_error(window, "No terminal found", "Set a terminal command in Preferences.")
            return
    try:
        subprocess.Popen(argv, cwd=folder, start_new_session=True, stdin=subprocess.DEVNULL)
    except OSError as e:
        show_error(window, f"Could not run “{os.path.basename(path)}”", e.strerror or str(e))


def launch_default(gfile, window=None):
    launcher = Gtk.FileLauncher.new(gfile)

    def done(l, res):
        try:
            l.launch_finish(res)
        except GLib.Error as e:
            if not e.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                show_error(window, "Could not open file", e.message)

    launcher.launch(window, None, done)


def open_uri(uri, window=None):
    launcher = Gtk.UriLauncher.new(uri)
    launcher.launch(window, None, lambda l, r: _safe_finish(l.launch_finish, r))


def _safe_finish(fn, res):
    try:
        fn(res)
    except GLib.Error:
        pass


TERMINALS = [
    ("x-terminal-emulator", None),
    ("ptyxis", ["--new-window", "--working-directory={dir}"]),
    ("kgx", ["--working-directory={dir}"]),
    ("gnome-terminal", ["--working-directory={dir}"]),
    ("konsole", ["--workdir", "{dir}"]),
    ("xfce4-terminal", ["--working-directory={dir}"]),
    ("tilix", ["--working-directory={dir}"]),
    ("alacritty", ["--working-directory", "{dir}"]),
    ("kitty", ["--directory", "{dir}"]),
    ("wezterm", ["start", "--cwd", "{dir}"]),
    ("foot", ["--working-directory={dir}"]),
    ("xterm", None),
]


def detect_terminal():
    """Name of the terminal Sietch would use when no custom command is set, or None."""
    for exe, _ in TERMINALS:
        path = shutil.which(exe)
        if path:
            if exe == "x-terminal-emulator":
                real = os.path.basename(os.path.realpath(path))
                for suffix in (".wrapper", ".real"):
                    if real.endswith(suffix):
                        real = real[: -len(suffix)]
                return f"x-terminal-emulator → {real}" if real != exe else exe
            return exe
    return None


def open_terminal(directory, window=None):
    custom = (config().get("terminal") or "").strip()
    try:
        if custom:
            cmd = [part.replace("{dir}", directory) for part in GLib.shell_parse_argv(custom)[1]]
            subprocess.Popen(cmd, cwd=directory, start_new_session=True)
            return
        for exe, args in TERMINALS:
            if shutil.which(exe):
                cmd = [exe] + [a.replace("{dir}", directory) for a in (args or [])]
                subprocess.Popen(cmd, cwd=directory, start_new_session=True)
                return
        if os.name == "nt":
            subprocess.Popen(["cmd.exe"], cwd=directory, creationflags=0x00000010)
            return
    except (OSError, GLib.Error) as e:
        show_error(window, "Could not open terminal", str(e))
        return
    show_error(window, "No terminal found", "Set a terminal command in Preferences.")


def show_error(window, title, body=""):
    from gi.repository import Adw
    dlg = Adw.AlertDialog.new(title, body)
    dlg.add_response("ok", "OK")
    dlg.present(window)


def special_dir(kind):
    path = GLib.get_user_special_dir(kind)
    if path and os.path.isdir(path) and path != GLib.get_home_dir():
        return path
    return None


def same_filesystem(a, b):
    try:
        ia = a.query_info("id::filesystem", Gio.FileQueryInfoFlags.NONE, None)
        ib = b.query_info("id::filesystem", Gio.FileQueryInfoFlags.NONE, None)
        return ia.get_attribute_string("id::filesystem") == ib.get_attribute_string("id::filesystem")
    except GLib.Error:
        return False


def mount_then(gfile, window, callback):
    """Mount the volume enclosing gfile (prompting for credentials), then call callback(ok, error)."""
    op = Gtk.MountOperation.new(window)

    def done(f, res):
        try:
            f.mount_enclosing_volume_finish(res)
            callback(True, None)
        except GLib.Error as e:
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.ALREADY_MOUNTED):
                callback(True, None)
            else:
                callback(False, e)

    gfile.mount_enclosing_volume(Gio.MountMountFlags.NONE, op, None, done)

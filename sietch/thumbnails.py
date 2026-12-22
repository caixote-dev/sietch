"""Thumbnail loading following the freedesktop.org thumbnail spec.

Reads/writes ~/.cache/thumbnails/{normal,large}/<md5(uri)>.png so thumbnails
are shared with other file managers. Generation runs on a small thread pool.
"""

import hashlib
import os
import shutil
import subprocess
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib  # noqa: E402

try:
    gi.require_version("Poppler", "0.18")
    from gi.repository import Poppler  # noqa: F401
    HAVE_POPPLER = True
except (ValueError, ImportError):
    HAVE_POPPLER = False

HAVE_PDFTOPPM = shutil.which("pdftoppm") is not None

_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sietch-thumb")
_cache = OrderedDict()
_CACHE_MAX = 600
_failed = set()
_pending = {}


def _cache_dir(size):
    flavor = "normal" if size <= 128 else "large"
    return os.path.join(GLib.get_user_cache_dir(), "thumbnails", flavor), (128 if flavor == "normal" else 256)


def supports(content_type):
    if not content_type:
        return False
    if content_type.startswith("image/"):
        return True
    if content_type == "application/pdf" and (HAVE_POPPLER or HAVE_PDFTOPPM):
        return True
    return False


def request(gfile, info, size, callback):
    """Asynchronously get a Gdk.Texture thumbnail. callback(texture) on main thread.

    Returns the texture immediately if it is cached in memory, else None.
    """
    path = gfile.get_path()
    if not path:
        return None
    mtime = int(info.get_modification_date_time().to_unix()) if info.get_modification_date_time() else 0
    key = (gfile.get_uri(), mtime, size)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    if key in _failed:
        return None
    max_bytes = (Gio.Application.get_default().config.get("thumbnail_max_mb") or 50) * 1024 * 1024
    if info.get_size() > max_bytes:
        return None
    if key in _pending:
        _pending[key].append(callback)
        return None
    _pending[key] = [callback]
    ct = info.get_content_type() or ""
    existing = info.get_attribute_byte_string("thumbnail::path") if info.has_attribute("thumbnail::path") else None
    _pool.submit(_work, key, path, gfile.get_uri(), mtime, ct, size, existing)
    return None


def _work(key, path, uri, mtime, ct, size, existing):
    pixbuf = None
    try:
        pixbuf = _load_cached(uri, mtime, size, existing)
        if pixbuf is None:
            pixbuf = _generate(path, ct, size)
            if pixbuf is not None:
                _store(pixbuf, uri, mtime, size)
        if pixbuf is not None and max(pixbuf.get_width(), pixbuf.get_height()) > size:
            pixbuf = _scale(pixbuf, size)
    except Exception:
        pixbuf = None
    GLib.idle_add(_deliver, key, pixbuf)


def _deliver(key, pixbuf):
    callbacks = _pending.pop(key, [])
    if pixbuf is None:
        _failed.add(key)
        return False
    texture = Gdk.Texture.new_for_pixbuf(pixbuf)
    _cache[key] = texture
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    for cb in callbacks:
        try:
            cb(texture)
        except Exception:
            pass
    return False


def _thumb_path(uri, size):
    d, _ = _cache_dir(size)
    return os.path.join(d, hashlib.md5(uri.encode()).hexdigest() + ".png")


def _load_cached(uri, mtime, size, existing):
    candidates = []
    if existing:
        candidates.append(existing.decode() if isinstance(existing, bytes) else existing)
    candidates.append(_thumb_path(uri, size))
    for p in candidates:
        if p and os.path.exists(p):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(p)
            except GLib.Error:
                continue
            stored = pb.get_option("tEXt::Thumb::MTime")
            if stored is None or stored == str(mtime):
                return pb
    return None


def _scale(pb, size):
    w, h = pb.get_width(), pb.get_height()
    scale = size / max(w, h)
    return pb.scale_simple(max(1, int(w * scale)), max(1, int(h * scale)), GdkPixbuf.InterpType.BILINEAR)


def _generate(path, ct, size):
    _, flavor_size = _cache_dir(size)
    if ct.startswith("image/"):
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, flavor_size, flavor_size, True)
        return pb.apply_embedded_orientation() or pb
    if ct == "application/pdf":
        return render_pdf_page(path, 0, flavor_size)
    return None


def _store(pixbuf, uri, mtime, size):
    d, _ = _cache_dir(size)
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        dest = _thumb_path(uri, size)
        tmp = dest + f".{os.getpid()}.tmp"
        pixbuf.savev(tmp, "png", ["tEXt::Thumb::URI", "tEXt::Thumb::MTime"], [uri, str(mtime)])
        os.replace(tmp, dest)
    except (GLib.Error, OSError):
        pass


# ---------------------------------------------------------------- full-size images

def load_scaled(gfile, max_w, max_h, cancellable=None):
    """Load an image from any GIO location (local, SMB, SFTP, ...), scaled down to fit
    max_w x max_h. Thread-safe. Returns (pixbuf, original_width, original_height)."""
    loader = GdkPixbuf.PixbufLoader()
    size = {}

    def prepared(ldr, w, h):
        size["w"], size["h"] = w, h
        scale = min(1.0, max_w / w, max_h / h) if w and h else 1.0
        if scale < 1.0:
            ldr.set_size(max(1, int(w * scale)), max(1, int(h * scale)))

    loader.connect("size-prepared", prepared)
    stream = gfile.read(cancellable)
    try:
        while True:
            chunk = stream.read_bytes(256 * 1024, cancellable).get_data()
            if not chunk:
                break
            loader.write(chunk)
    finally:
        stream.close(None)
        try:
            loader.close()
        except GLib.Error:
            if loader.get_pixbuf() is None:
                raise
    pb = loader.get_pixbuf()
    if pb is None:
        raise GLib.Error("Unsupported or damaged image")
    pb = pb.apply_embedded_orientation() or pb
    return pb, size.get("w", pb.get_width()), size.get("h", pb.get_height())


# ---------------------------------------------------------------- PDF helpers

def pdf_page_count(path):
    if HAVE_POPPLER:
        try:
            doc = Poppler.Document.new_from_file(GLib.filename_to_uri(path, None), None)
            return doc.get_n_pages()
        except GLib.Error:
            return 0
    if shutil.which("pdfinfo"):
        try:
            out = subprocess.run(["pdfinfo", path], capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                if line.startswith("Pages:"):
                    return int(line.split()[1])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return 0


def render_pdf_page(path, page_index, max_px):
    """Render a PDF page to a GdkPixbuf whose longest side is max_px. Thread-safe."""
    if HAVE_POPPLER:
        import cairo
        doc = Poppler.Document.new_from_file(GLib.filename_to_uri(path, None), None)
        if page_index >= doc.get_n_pages():
            return None
        page = doc.get_page(page_index)
        pw, ph = page.get_size()
        scale = max_px / max(pw, ph)
        w, h = max(1, int(pw * scale)), max(1, int(ph * scale))
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        ctx = cairo.Context(surface)
        ctx.set_source_rgb(1, 1, 1)
        ctx.paint()
        ctx.scale(scale, scale)
        page.render(ctx)
        surface.flush()
        return Gdk.pixbuf_get_from_surface(surface, 0, 0, w, h)
    if HAVE_PDFTOPPM:
        import tempfile
        n = page_index + 1
        with tempfile.TemporaryDirectory(prefix="sietch-pdf-") as tmp:
            root = os.path.join(tmp, "page")
            res = subprocess.run(
                ["pdftoppm", "-png", "-f", str(n), "-l", str(n), "-scale-to", str(max_px), "-singlefile", path, root],
                capture_output=True, timeout=30)
            if res.returncode != 0 or not os.path.exists(root + ".png"):
                return None
            return GdkPixbuf.Pixbuf.new_from_file(root + ".png")
    return None

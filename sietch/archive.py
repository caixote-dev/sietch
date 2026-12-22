"""Archive extraction and compression.

zip and tar(.gz/.bz2/.xz) are handled by the Python standard library. Other
formats (.7z, .rar, .iso, .zst, …) use 7z, bsdtar or unar if installed.
"""

import os
import shutil
import subprocess
import tarfile
import zipfile

from gi.repository import Gio

from . import util

FORMATS = [("zip", ".zip"), ("tar.gz", ".tar.gz"), ("tar.xz", ".tar.xz"), ("tar.bz2", ".tar.bz2"), ("tar", ".tar")]
if shutil.which("7z"):
    FORMATS.append(("7z", ".7z"))


def _safe_target(base, name):
    target = os.path.realpath(os.path.join(base, name))
    if target != base and not target.startswith(base + os.sep):
        raise ValueError(f"Unsafe path in archive: {name}")
    return target


def _extract_zip(path, dest, job):
    with zipfile.ZipFile(path) as zf:
        members = zf.infolist()
        for i, m in enumerate(members):
            if job.cancellable.is_cancelled():
                return
            _safe_target(dest, m.filename)
            zf.extract(m, dest)
            # restore unix permissions when present
            mode = (m.external_attr >> 16) & 0o777
            if mode and not m.is_dir():
                try:
                    os.chmod(os.path.join(dest, m.filename), mode)
                except OSError:
                    pass
            job.update(status=m.filename, fraction=(i + 1) / max(1, len(members)))


def _extract_tar(path, dest, job):
    with tarfile.open(path) as tf:
        members = tf.getmembers()
        for i, m in enumerate(members):
            if job.cancellable.is_cancelled():
                return
            _safe_target(dest, m.name)
            if m.issym() or m.islnk():
                _safe_target(dest, os.path.join(os.path.dirname(m.name), m.linkname))
            try:
                tf.extract(m, dest, filter="data")
            except TypeError:  # Python < 3.12 has no filter argument
                tf.extract(m, dest)
            job.update(status=m.name, fraction=(i + 1) / max(1, len(members)))


def _extract_external(path, dest, job):
    if shutil.which("7z"):
        cmd = ["7z", "x", "-y", f"-o{dest}", path]
    elif shutil.which("bsdtar"):
        cmd = ["bsdtar", "-xf", path, "-C", dest]
    elif shutil.which("unar"):
        cmd = ["unar", "-q", "-o", dest, path]
    else:
        raise RuntimeError("No extractor for this format. Install p7zip-full, libarchive-tools or unar.")
    job.update(status=os.path.basename(path), force=True)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "extraction failed")


def extract(fileops, gfiles, window):
    paths = [f.get_path() for f in gfiles if f.get_path()]
    if not paths:
        util.show_error(window, "Cannot extract", "Only local archives can be extracted.")
        return

    def worker(job):
        for path in paths:
            parent = os.path.dirname(path)
            stem, _ = util.split_ext(os.path.basename(path))
            dest = util.unique_child(Gio.File.new_for_path(parent), stem).get_path()
            os.makedirs(dest)
            try:
                lower = path.lower()
                if zipfile.is_zipfile(path) and not lower.endswith((".7z", ".rar")):
                    _extract_zip(path, os.path.realpath(dest), job)
                elif tarfile.is_tarfile(path):
                    _extract_tar(path, os.path.realpath(dest), job)
                else:
                    _extract_external(path, dest, job)
            except Exception as e:  # report per-archive errors
                job.errors.append(f"{os.path.basename(path)}: {e}")
                continue
            # if the archive contained a single top-level folder, flatten it
            entries = os.listdir(dest)
            if len(entries) == 1 and os.path.isdir(os.path.join(dest, entries[0])):
                inner = os.path.join(dest, entries[0])
                tmp = dest + ".sietch-tmp"
                os.rename(inner, tmp)
                os.rmdir(dest)
                final = util.unique_child(Gio.File.new_for_path(parent), entries[0]).get_path()
                os.rename(tmp, final)

    fileops._run(f"Extracting {len(paths)} archive{'s' if len(paths) != 1 else ''}", window, worker)


def compress(fileops, gfiles, out_file, fmt, window):
    paths = [f.get_path() for f in gfiles if f.get_path()]
    out = out_file.get_path()
    if not paths or not out:
        util.show_error(window, "Cannot compress", "Only local files can be compressed.")
        return
    base = os.path.dirname(paths[0])

    def all_files():
        for p in paths:
            if os.path.isdir(p) and not os.path.islink(p):
                yield p, os.path.relpath(p, base)
                for root, dirs, files in os.walk(p):
                    for d in dirs:
                        full = os.path.join(root, d)
                        yield full, os.path.relpath(full, base)
                    for f in files:
                        full = os.path.join(root, f)
                        yield full, os.path.relpath(full, base)
            else:
                yield p, os.path.relpath(p, base)

    def worker(job):
        items = list(all_files())
        total = max(1, len(items))
        tmp = out + ".part"
        try:
            if fmt == "zip":
                with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                    for i, (full, arc) in enumerate(items):
                        if job.cancellable.is_cancelled():
                            raise InterruptedError
                        zf.write(full, arc)
                        job.update(status=arc, fraction=(i + 1) / total)
            elif fmt == "7z":
                job.update(status=os.path.basename(out), force=True)
                res = subprocess.run(["7z", "a", "-t7z", "-y", tmp] + [os.path.relpath(p, base) for p in paths],
                                     cwd=base, capture_output=True, text=True)
                if res.returncode != 0:
                    raise RuntimeError(res.stderr.strip() or "7z failed")
                os.replace(tmp, out)
                return
            else:
                mode = {"tar": "w", "tar.gz": "w:gz", "tar.xz": "w:xz", "tar.bz2": "w:bz2"}[fmt]
                with tarfile.open(tmp, mode) as tf:
                    for i, (full, arc) in enumerate(items):
                        if job.cancellable.is_cancelled():
                            raise InterruptedError
                        tf.add(full, arc, recursive=False)
                        job.update(status=arc, fraction=(i + 1) / total)
            os.replace(tmp, out)
        except InterruptedError:
            pass
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    fileops._run(f"Compressing to {os.path.basename(out)}", window, worker)

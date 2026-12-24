"""Writing, copying and moving files safely, for every part of the app.

A write goes to a temporary `.part` name in the destination folder and is then renamed
into place, so nothing (Yaffo's watcher, a desktop sync app, a photo frame, another
process) sees a half-written file. `.part` isn't a media extension, so the watcher ignores
the temporary file. Copies and moves never overwrite a different file.

Moving to the Trash is in yaffo/lib/trash.py, because it is injected.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import uuid
from pathlib import Path

_HASH_CHUNK = 1024 * 1024

TEMP_PREFIX = ".yaffo-"
TEMP_SUFFIX = ".part"


def temp_path(folder: Path, tag: str | None = None) -> Path:
    """A temporary name in `folder`. `tag` (the sync's id) lets a later run of the
    same sync find and remove what a crashed run left behind, without touching the
    in-flight files of another sync writing to the same folder."""
    middle = f"{tag}-" if tag else ""
    return folder / f"{TEMP_PREFIX}{middle}{uuid.uuid4().hex}{TEMP_SUFFIX}"


def write_atomic(path: Path, data: bytes | str, mode: int | None = None) -> None:
    """Write `data` (text as UTF-8) to `path`, which afterwards is either complete or as it
    was. `mode` applies before anything is written. The folder has to exist."""
    temp = temp_path(path.parent)
    try:
        temp.touch(mode=0o666 if mode is None else mode, exist_ok=False)
        if mode is not None:
            temp.chmod(mode)  # touch() is subject to the umask
        temp.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def file_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_within(path: Path, root: Path) -> bool:
    """Whether `path` is `root` or inside it, after resolving `..` and symlinks."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def numbered_name(name: str, n: int) -> str:
    """IMG_1234.jpg -> IMG_1234 (2).jpg"""
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        return f"{name} ({n})"
    return f"{stem} ({n}).{suffix}"


def same_content(a: Path, b: Path) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
    except OSError:
        return False
    return file_sha1(a) == file_sha1(b)


def place_copy(source: Path, folder: Path, name: str, mtime: float | None = None,
               temp_tag: str | None = None) -> Path:
    """Copy `source` into `folder` as `name`, atomically, never overwriting a
    different file: a taken name gets " (2)", " (3)", ... An existing file with the
    same content is reused instead of copied again, which makes a repeated copy (a
    retry after a crash) harmless. Returns the final path."""
    folder.mkdir(parents=True, exist_ok=True)
    n = 1
    candidate = folder / name
    while candidate.exists():
        if same_content(source, candidate):
            return candidate
        n += 1
        candidate = folder / numbered_name(name, n)
    temp = temp_path(folder, temp_tag)
    try:
        shutil.copyfile(source, temp)
        if mtime is not None:
            os.utime(temp, (mtime, mtime))
        # A concurrent writer could have taken the name meanwhile; re-check once.
        while candidate.exists():
            n += 1
            candidate = folder / numbered_name(name, n)
        os.replace(temp, candidate)
    finally:
        if temp.exists():
            temp.unlink()
    return candidate


def move_into_place(temp: Path, folder: Path, name: str) -> Path:
    """Rename a finished temporary file into `folder` as `name` (" (2)" etc. when
    taken). A file of that name with the same content is taken to be this one
    already placed (a crashed run's copy): `temp` is dropped and the existing file
    returned."""
    folder.mkdir(parents=True, exist_ok=True)
    n = 1
    candidate = folder / name
    while candidate.exists():
        if same_content(temp, candidate):
            temp.unlink()
            return candidate
        n += 1
        candidate = folder / numbered_name(name, n)
    os.replace(temp, candidate)
    return candidate


def replace_file(source: Path, destination: Path, temp_tag: str | None = None) -> None:
    """Atomically replace `destination`'s content with `source`'s (same folder temp
    then rename). The caller has already moved the old version somewhere safe."""
    temp = temp_path(destination.parent, temp_tag)
    try:
        shutil.copyfile(source, temp)
        os.replace(temp, destination)
    finally:
        if temp.exists():
            temp.unlink()


def move_file(source: Path, folder: Path, name: str) -> Path:
    """Move `source` into `folder` as `name`, never overwriting: a taken name gets " (2)",
    " (3)", ... Onto another drive it is copied, and `source` deleted once the copy is
    complete. Returns the final path."""
    folder.mkdir(parents=True, exist_ok=True)
    n = 1
    candidate = folder / name
    # The same file under a name that differs only in case counts as free.
    while candidate.exists() and not candidate.samefile(source):
        n += 1
        candidate = folder / numbered_name(name, n)
    try:
        os.rename(source, candidate)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        temp = temp_path(folder)
        try:
            shutil.copy2(source, temp)
            os.replace(temp, candidate)
        finally:
            temp.unlink(missing_ok=True)
        source.unlink()
    return candidate

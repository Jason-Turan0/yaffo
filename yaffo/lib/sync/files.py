"""File helpers only the sync engine and the built-in Folder source/target need: safe
names, and cleaning up the temporary files an earlier run left. The general ones (copying,
moving, replacing) are in yaffo/lib/files.py.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from yaffo.lib.files import TEMP_PREFIX, TEMP_SUFFIX

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                     *(f"LPT{i}" for i in range(1, 10))}
MAX_NAME_LENGTH = 180


def stable_temp_path(folder: Path, tag: str, key: str) -> Path:
    """The same temporary name for the same record every run (a resumable download:
    its partial sits next to this name until it's complete)."""
    return folder / f"{TEMP_PREFIX}{tag}-{hashlib.sha1(key.encode('utf-8')).hexdigest()}{TEMP_SUFFIX}"


# A resumable download keeps its progress in `<temp>.partial` (+ `.partial.json`)
# across runs; one nobody resumed for this long is abandoned.
PARTIAL_MAX_AGE_SECONDS = 3 * 24 * 3600
PARTIAL_SUFFIXES = (".partial", ".partial.json")


def sweep_temps(folder: Path, tag: str, now: float | None = None) -> int:
    """Delete this sync's leftover temporary files under `folder`. Call at run start,
    when the sync's previous run (one at a time) can't still be writing them.
    Resumable partials are kept until they're PARTIAL_MAX_AGE_SECONDS old."""
    removed = 0
    if not folder.is_dir():
        return 0
    now = time.time() if now is None else now
    leftovers = list(folder.rglob(f"{TEMP_PREFIX}{tag}-*{TEMP_SUFFIX}"))
    for suffix in PARTIAL_SUFFIXES:
        for partial in folder.rglob(f"{TEMP_PREFIX}{tag}-*{TEMP_SUFFIX}{suffix}"):
            try:
                if now - partial.stat().st_mtime > PARTIAL_MAX_AGE_SECONDS:
                    leftovers.append(partial)
            except OSError:
                continue
    for leftover in leftovers:
        try:
            leftover.unlink()
            removed += 1
        except OSError:
            continue
    return removed


@dataclass(frozen=True)
class FileStat:
    size: int
    mtime_ns: int

    @classmethod
    def of(cls, path: Path) -> FileStat:
        stat = path.stat()
        return cls(size=stat.st_size, mtime_ns=stat.st_mtime_ns)

    @property
    def signature(self) -> str:
        return f"{self.size}:{self.mtime_ns}"


def sanitize_name(name: str, fallback: str = "photo") -> str:
    """A file or folder name that's safe on Windows and macOS: no separators or
    reserved characters, no leading dots (hidden files) or trailing dots/spaces, not a
    reserved Windows device name, and not absurdly long (the extension is kept)."""
    cleaned = _UNSAFE.sub("_", name).strip().lstrip(".").rstrip(". ")
    if not cleaned:
        cleaned = fallback
    stem, dot, suffix = cleaned.rpartition(".")
    if not dot:
        stem, suffix = cleaned, ""
    if stem.upper() in _RESERVED_WINDOWS:
        stem = f"_{stem}"
    extension = f".{suffix}" if suffix else ""
    stem = stem[: max(1, MAX_NAME_LENGTH - len(extension))]
    return f"{stem}{extension}"


def free_bytes(folder: Path) -> int:
    return shutil.disk_usage(folder).free

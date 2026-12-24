"""ExifTool, the program that reads and writes metadata in photo and video files.

The app downloads it into the asset folder on first launch, so an `ExifTool` can exist
before the program does. It looks for the program again on every call."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.platform_checks import IS_WINDOWS_32, IS_WINDOWS_64

logger = get_logger(__name__, 'background_tasks')

EXIFTOOL_DIR_PREFIX = "Image-ExifTool-"

_READ_TIMEOUT_SECONDS = 10
_BATCH_TIMEOUT_SECONDS = 30


def _version_key(path: Path) -> tuple[int, ...]:
    version = path.name.removeprefix(EXIFTOOL_DIR_PREFIX)
    return tuple(int(part) for part in version.split(".") if part.isdigit())


def _candidate_paths(resource_path: Path) -> list[Path]:
    version = resource_path.name.removeprefix(EXIFTOOL_DIR_PREFIX)
    if IS_WINDOWS_64:
        return [
            resource_path / "bin" / f"exiftool-{version}_64" / "exiftool.exe",
            resource_path / "exiftool.exe",
        ]
    if IS_WINDOWS_32:
        return [
            resource_path / "bin" / f"exiftool-{version}_32" / "exiftool.exe",
            resource_path / "exiftool.exe",
        ]
    return [resource_path / "src" / "exiftool"]


class ExifTool:
    def __init__(self, asset_dir: Path) -> None:
        self._asset_dir = asset_dir

    @property
    def path(self) -> Path | None:
        """The newest installed version's program, or None if there is none."""
        installed = sorted(
            (path for path in self._asset_dir.glob(f"{EXIFTOOL_DIR_PREFIX}*") if path.is_dir()),
            key=_version_key,
            reverse=True,
        )
        for resource_path in installed:
            for candidate in _candidate_paths(resource_path):
                if candidate.exists():
                    return candidate
        return None

    def is_installed(self) -> bool:
        return self.path is not None

    def read(self, path: Path) -> dict[str, Any] | None:
        """All of a file's metadata, keyed "Group:Tag". None if it can't be read, or
        ExifTool isn't installed."""
        program = self.path
        if program is None:
            return None
        try:
            # -n gives numeric GPS coordinates instead of formatted strings
            result = subprocess.run(
                [str(program), "-json", "-G", "-n", str(path)],
                capture_output=True, text=True, timeout=_READ_TIMEOUT_SECONDS,
            )
            if result.returncode != 0:
                return None
            data = json.loads(result.stdout)
            return data[0] if data else None
        except Exception as e:  # noqa: BLE001 - a file without readable metadata is still indexed
            logger.warning(f"Failed to get EXIF data with exiftool from {path}: {e}")
            return None

    def read_batch(self, paths: list[Path]) -> dict[Path, dict[str, Any] | None]:
        """`read` for many files with one ExifTool process, whose startup is most of the
        cost of reading a file. A file the batch reports an error for, or leaves out, is
        read again on its own, so one bad file can't affect the others and every file gets
        the answer `read` gives."""
        program = self.path
        if program is None or not paths:
            return {path: None for path in paths}

        found: dict[Path, dict[str, Any]] = {}
        try:
            result = subprocess.run(
                [str(program), "-json", "-G", "-n", *[str(path) for path in paths]],
                capture_output=True, text=True, timeout=_BATCH_TIMEOUT_SECONDS,
            )
            for data in json.loads(result.stdout):
                if "ExifTool:Error" not in data:
                    found[Path(data["SourceFile"])] = data
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the single reads below cover it
            logger.warning(f"Batched exiftool read failed; reading {len(paths)} files one at a time: {e}")
        return {path: found[path] if path in found else self.read(path) for path in paths}

    def read_tags(self, path: Path, tags: list[str], timeout: float | None = None) -> dict[str, Any]:
        """Only the named tags, such as "XMP:Subject", keyed without their group. Unlike
        `read`, this raises when the file can't be read or ExifTool isn't installed."""
        result = self._run(["-json", *[f"-{tag}" for tag in tags], str(path)], timeout)
        records = json.loads(result.stdout)
        if not isinstance(records, list) or not records or not isinstance(records[0], dict):
            return {}
        return records[0]

    def write(self, args: list[str]) -> None:
        """Run ExifTool with the arguments of a write. Raises CalledProcessError, with
        ExifTool's own message in `stderr` or `stdout`, when it fails."""
        self._run(args)

    def _run(self, args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        program = self.path
        if program is None:
            raise FileNotFoundError("exiftool not available")
        return subprocess.run(
            [str(program), *args], check=True, capture_output=True, text=True, timeout=timeout)

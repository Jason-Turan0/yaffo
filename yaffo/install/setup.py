"""Interactive setup and cleanup flows for installed Yaffo copies."""
from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from yaffo.lib.data_dir import DataDir
from yaffo.install.download_assets import (
    download_search_model,
    download_exiftool,
    download_ffmpeg,
    download_insightface,
)
from yaffo.install.shortcuts import install_shortcut, uninstall_shortcut
from yaffo.lib.media.exiftool import EXIFTOOL_DIR_PREFIX
from yaffo.lib.process_status import ROLES as PROCESS_ROLES
from yaffo.scripts.db.migrate import run_migrations

InputFn = Callable[[str], str]
PrintFn = Callable[[str], None]
LaunchFn = Callable[[], None]


def run_setup(
    data_dir: DataDir,
    *,
    input_fn: InputFn = input,
    print_fn: PrintFn = print,
    launch_fn: LaunchFn | None = None,
) -> None:
    print_fn(f"Yaffo data directory: {data_dir.root}")
    if _confirm("Install a desktop/app shortcut?", default=True, input_fn=input_fn, print_fn=print_fn):
        result = install_shortcut()
        print_fn(f"Installed Yaffo {result.kind}: {result.path}")

    print_fn("Installing databases...")
    run_migrations(data_dir)
    print_fn(f"Database ready: {data_dir.database}")

    print_fn("Downloading runtime assets...")
    _download_assets(data_dir, print_fn)
    print_fn("Runtime assets ready.")

    if launch_fn is not None and _confirm("Launch Yaffo now?", default=True, input_fn=input_fn, print_fn=print_fn):
        launch_fn()


def run_uninstall(
    data_dir: DataDir,
    *,
    input_fn: InputFn = input,
    print_fn: PrintFn = print,
) -> None:
    shortcut = uninstall_shortcut()
    if shortcut.removed:
        print_fn(f"Removed Yaffo {shortcut.kind}: {shortcut.path}")
    else:
        print_fn(f"No Yaffo {shortcut.kind} found at: {shortcut.path}")

    removed_assets = _remove_existing(_asset_paths(data_dir))
    _print_removed("Removed asset", removed_assets, print_fn)

    removed_logs = _remove_existing(_log_paths(data_dir))
    _print_removed("Removed log", removed_logs, print_fn)

    if _confirm(
        f"Delete Yaffo user data in {data_dir.root}?",
        default=False,
        input_fn=input_fn,
        print_fn=print_fn,
    ):
        removed_data = _remove_existing(_user_data_paths(data_dir))
        _print_removed("Removed user data", removed_data, print_fn)
        _remove_empty_root_dir(data_dir.root, print_fn)
    else:
        print_fn("Kept Yaffo user data.")


def _download_assets(data_dir: DataDir, print_fn: PrintFn) -> None:
    for name, fn in (
        ("ExifTool", download_exiftool),
        ("InsightFace", download_insightface),
        ("the photo search model", download_search_model),
        ("ffmpeg", download_ffmpeg),
    ):
        print_fn(f"Preparing {name}...")
        fn(data_dir)


def _asset_paths(data_dir: DataDir) -> list[Path]:
    paths = [data_dir.models, data_dir.ffmpeg]
    paths.extend(path for path in data_dir.root.glob(f"{EXIFTOOL_DIR_PREFIX}*") if path.is_dir())
    legacy_exiftool = data_dir.root / "Image-ExifTool"
    if legacy_exiftool.exists():
        paths.append(legacy_exiftool)
    return paths


def _log_paths(data_dir: DataDir) -> list[Path]:
    paths = [data_dir.model_logs, *(data_dir.status_file(role) for role in sorted(PROCESS_ROLES))]
    for base in data_dir.log_files:
        paths.append(base)
        paths.extend(base.parent.glob(f"{base.name}.*"))
    return paths


def _user_data_paths(data_dir: DataDir) -> list[Path]:
    databases = (data_dir.database, data_dir.queue_database)
    return [
        *databases,
        # SQLite's own files. They can hold changes that aren't in the database yet, so
        # they are kept or deleted with it.
        *(path.with_name(path.name + suffix) for path in databases for suffix in ("-wal", "-shm")),
        data_dir.config_file,
        data_dir.assistant_logs,
        data_dir.backups,
        data_dir.root / "cache",
        data_dir.root / "temp",
        data_dir.root / "trash",
        data_dir.root / "thumbnails",
    ]


def _remove_existing(paths: list[Path]) -> list[Path]:
    removed: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        resolved = path.resolve(strict=False)
        if resolved in seen or not path.exists():
            continue
        seen.add(resolved)
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        removed.append(path)
    return removed


def _remove_empty_root_dir(root: Path, print_fn: PrintFn) -> None:
    try:
        root.rmdir()
    except OSError:
        return
    print_fn(f"Removed empty data directory: {root}")


def _print_removed(prefix: str, paths: list[Path], print_fn: PrintFn) -> None:
    if not paths:
        print_fn(f"{prefix}: none found")
        return
    for path in paths:
        print_fn(f"{prefix}: {path}")


def _confirm(
    prompt: str,
    *,
    default: bool,
    input_fn: InputFn,
    print_fn: PrintFn,
) -> bool:
    suffix = " [Y/n] " if default else " [y/N] "
    while True:
        try:
            value = input_fn(prompt + suffix).strip().lower()
        except EOFError:
            print_fn("")
            return default
        if not value:
            return default
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print_fn("Please answer yes or no.")

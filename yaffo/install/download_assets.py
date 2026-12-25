"""Download app-managed binary/model assets on demand.

Assets are stored in ``DataDir.assets`` (the data folder by default) so packaged and
source installs use the same runtime paths while containers can bake them into a
read-only image layer:

- ``Image-ExifTool-<latest>``
- ``models``
- ``ffmpeg``

Each asset is skipped only when every file it needs is present, so running this
again repairs a partial install (a deleted model file, an interrupted download).
Downloaded files are written to a temporary name and renamed into place, so an
interrupted download never leaves a truncated file that looks installed.
"""
from __future__ import annotations

import io
import os
import platform
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from yaffo.lib.common import DATA_DIR
from yaffo.lib.data_dir import DataDir
from yaffo.lib.files import write_atomic
from yaffo.lib.logging_config import WEB_LOG_FILE, configure_logging, get_logger
from yaffo.lib.media.exiftool import EXIFTOOL_DIR_PREFIX, ExifTool

logger = get_logger(__name__)


SOURCEFORGE_EXIFTOOL_FILES_URL = "https://sourceforge.net/projects/exiftool/files/"
EXIFTOOL_FALLBACK_VERSION = "13.59"

INSIGHTFACE_FOLDER = Path("insightface", "models", "buffalo_l")  # in DataDir.models
INSIGHTFACE_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
INSIGHTFACE_KEEP = {"det_10g.onnx", "w600k_r50.onnx", "genderage.onnx"}

# The script and its Perl library; either alone can't run.
EXIFTOOL_SOURCE_REQUIRED = ["exiftool", "lib/Image/ExifTool.pm"]

# The label model of earlier versions (0.6 GB); labels use the search model now.
_OLD_LABEL_MODEL = "clip"  # in DataDir.models

SEARCH_FOLDER = Path("siglip2", "ViT-B-16-SigLIP2__webli")  # in DataDir.models
SEARCH_BASE = "https://huggingface.co/immich-app/ViT-B-16-SigLIP2__webli/resolve/main"
SEARCH_FILES = ["visual/model.onnx", "textual/model.onnx", "textual/tokenizer.json"]

FFMPEG_RELEASE = "b6.1.1"
FFMPEG_BASE = f"https://github.com/eugeneware/ffmpeg-static/releases/download/{FFMPEG_RELEASE}"
FFMPEG_ASSETS = {
    ("darwin", "arm64"): "darwin-arm64",
    ("darwin", "x86_64"): "darwin-x64",
    ("windows", "amd64"): "win32-x64",
    ("linux", "x86_64"): "linux-x64",
    ("linux", "aarch64"): "linux-arm64",
}


# How long a download may go without receiving anything. Workers wait for some downloads on
# a first launch, so a stalled connection has to end in an error.
_STALL_TIMEOUT_SECONDS = 60
_COPY_BYTES = 1024 * 1024


def _open(url: str) -> Any:
    logger.info("downloading %s", url)
    req = urllib.request.Request(url, headers={"User-Agent": "yaffo"})
    return urllib.request.urlopen(req, timeout=_STALL_TIMEOUT_SECONDS)


def _fetch(url: str) -> bytes:
    with _open(url) as resp:
        return resp.read()


def _download_large(url: str, target: Path) -> None:
    """Download to disk as it arrives, for files too big to hold in memory. As with `_save`,
    `target` appears only once it is complete."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.part")
    try:
        with _open(url) as resp, partial.open("wb") as file:
            shutil.copyfileobj(resp, file, _COPY_BYTES)
            expected = resp.headers.get("Content-Length")
        # A dropped connection can end the copy early without an error.
        if expected is not None and partial.stat().st_size != int(expected):
            raise OSError(f"{url} ended after {partial.stat().st_size} of {expected} bytes")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def _save(target: Path, data: bytes, mode: int | None = None) -> None:
    """`target` either doesn't exist or is complete, so an interrupted download runs again."""
    target.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(target, data, mode)


def _missing(directory: Path, names: set[str] | list[str]) -> list[str]:
    """The names in `names` with no file under `directory`, sorted."""
    return sorted(name for name in names if not (directory / name).is_file())


def _fetch_text(url: str) -> str:
    return _fetch(url).decode("utf-8", errors="replace")


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _installed_exiftool_version(assets: Path) -> str | None:
    path = ExifTool(assets).path
    if path is None:
        return None
    for parent in (path, *path.parents):
        if parent.name.startswith(EXIFTOOL_DIR_PREFIX):
            return parent.name.removeprefix(EXIFTOOL_DIR_PREFIX)
    return None


def _latest_exiftool_version(assets: Path, pattern: str) -> str:
    try:
        html = _fetch_text(SOURCEFORGE_EXIFTOOL_FILES_URL)
    except Exception as e:  # noqa: BLE001 - use the current known version when offline
        installed_version = _installed_exiftool_version(assets)
        if installed_version is not None:
            logger.warning(
                "could not check latest ExifTool version; keeping installed %s: %s",
                installed_version,
                e,
            )
            return installed_version
        logger.warning(
            "could not check latest ExifTool version; falling back to %s: %s",
            EXIFTOOL_FALLBACK_VERSION,
            e,
        )
        return EXIFTOOL_FALLBACK_VERSION

    versions = sorted(set(re.findall(pattern, html)), key=_version_key, reverse=True)
    if not versions:
        raise RuntimeError("SourceForge ExifTool listing did not contain a matching package")
    return versions[0]


def _exiftool_source_url(version: str) -> str:
    return f"https://sourceforge.net/projects/exiftool/files/Image-ExifTool-{version}.tar.gz/download"


def _exiftool_windows_url(version: str, bits: str) -> str:
    return f"https://sourceforge.net/projects/exiftool/files/exiftool-{version}_{bits}.zip/download"


def _exiftool_dir(assets: Path, version: str) -> Path:
    return assets / f"{EXIFTOOL_DIR_PREFIX}{version}"


def _exiftool_src_dir(assets: Path, version: str) -> Path:
    return _exiftool_dir(assets, version) / "src"


def _rm(path: Path) -> None:
    if path.is_dir():
        for root, _dirs, _files in os.walk(path):
            os.chmod(root, 0o700)
        shutil.rmtree(path)
    else:
        os.chmod(path.parent, 0o700)
        path.unlink()


def _prune_exiftool_source(assets: Path, version: str) -> None:
    exiftool_dir = _exiftool_dir(assets, version)
    src_dir = _exiftool_src_dir(assets, version)
    for child in exiftool_dir.iterdir():
        if child != src_dir:
            _rm(child)
    for child in src_dir.iterdir():
        if child.name not in ("exiftool", "lib"):
            _rm(child)


def _exiftool_windows_bits() -> str:
    return "64" if platform.machine().endswith("64") else "32"


def _exiftool_windows_dir(assets: Path, version: str) -> Path:
    return _exiftool_dir(assets, version) / "bin" / f"exiftool-{version}_{_exiftool_windows_bits()}"


def _download_exiftool_windows(assets: Path) -> None:
    bits = _exiftool_windows_bits()
    version = _latest_exiftool_version(assets, rf"exiftool-(\d+\.\d+)_{bits}\.zip")
    target_dir = _exiftool_windows_dir(assets, version)
    target = target_dir / "exiftool.exe"
    if target.exists():
        logger.info("exiftool %s already present", version)
        return

    logger.info("downloading exiftool %s windows %s-bit package", version, bits)
    blob = _fetch(_exiftool_windows_url(version, bits))
    exiftool_dir = _exiftool_dir(assets, version)
    tmp = exiftool_dir / "_exiftool_windows_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    if target_dir.exists():
        shutil.rmtree(target_dir)

    exiftool_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        zf.extractall(tmp)

    top_dirs = [child for child in tmp.iterdir() if child.is_dir()]
    top_files = [child for child in tmp.iterdir() if child.is_file()]
    payload_root = top_dirs[0] if len(top_dirs) == 1 and not top_files else tmp

    target_dir.mkdir(parents=True, exist_ok=True)
    for child in payload_root.iterdir():
        child_target = target_dir / child.name
        if child.is_dir():
            shutil.move(str(child), child_target)
        else:
            shutil.move(str(child), child_target)

    exe_candidates = sorted(target_dir.glob("*.exe"))
    if not exe_candidates:
        raise RuntimeError("exiftool windows package did not contain an executable")
    if exe_candidates[0] != target:
        exe_candidates[0].rename(target)
    shutil.rmtree(tmp, ignore_errors=True)
    logger.info("exiftool installed at %s", target_dir)


def _download_exiftool_source(assets: Path) -> None:
    version = _latest_exiftool_version(assets, r"Image-ExifTool-(\d+\.\d+)\.tar\.gz")
    src_dir = _exiftool_src_dir(assets, version)
    if not _missing(src_dir, EXIFTOOL_SOURCE_REQUIRED):
        logger.info("exiftool %s already present", version)
        _prune_exiftool_source(assets, version)
        return

    logger.info("downloading exiftool %s", version)
    blob = _fetch(_exiftool_source_url(version))
    exiftool_dir = _exiftool_dir(assets, version)
    tmp = exiftool_dir / "_exiftool_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)

    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        root = tar.getmembers()[0].name.split("/")[0]
        exiftool_dir.mkdir(parents=True, exist_ok=True)
        tar.extractall(tmp)

    if src_dir.exists():
        _rm(src_dir)  # a partial install; _rm copes with read-only folders
    (tmp / root).rename(src_dir)
    shutil.rmtree(tmp, ignore_errors=True)
    (src_dir / "exiftool").chmod(0o755)
    _prune_exiftool_source(assets, version)
    logger.info("exiftool installed at %s", src_dir)


def download_exiftool(data_dir: DataDir) -> None:
    if platform.system().lower() == "windows":
        _download_exiftool_windows(data_dir.assets)
    else:
        _download_exiftool_source(data_dir.assets)


def _prune_insightface(folder: Path) -> None:
    for onnx in folder.glob("*.onnx"):
        if onnx.name not in INSIGHTFACE_KEEP:
            onnx.unlink()
            logger.info("pruned unused InsightFace model %s", onnx.name)


def download_insightface(data_dir: DataDir) -> None:
    folder = data_dir.models / INSIGHTFACE_FOLDER
    missing = _missing(folder, INSIGHTFACE_KEEP)
    if not missing:
        logger.info("insightface already present")
        _prune_insightface(folder)
        return

    logger.info("downloading InsightFace buffalo_l (missing: %s)", ", ".join(missing))
    blob = _fetch(INSIGHTFACE_URL)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for name in zf.namelist():
            filename = Path(name).name
            if name.endswith("/") or filename not in missing:
                continue
            _save(folder / filename, zf.read(name))
    still_missing = _missing(folder, INSIGHTFACE_KEEP)
    if still_missing:
        raise RuntimeError(f"InsightFace package did not contain {', '.join(still_missing)}")
    _prune_insightface(folder)
    logger.info("insightface installed at %s", folder)


def download_search_model(data_dir: DataDir) -> None:
    for rel in SEARCH_FILES:
        target = data_dir.models / SEARCH_FOLDER / rel
        if target.is_file():
            logger.info("search model %s already present", rel)
            continue
        _download_large(f"{SEARCH_BASE}/{rel}", target)
        logger.info("search model %s installed at %s", rel, target)
    old = data_dir.models / _OLD_LABEL_MODEL
    if old.is_symlink():
        old.unlink()
    elif old.is_dir():
        shutil.rmtree(old, ignore_errors=True)
        logger.info("removed the old label model at %s", old)


def download_ffmpeg(data_dir: DataDir) -> None:
    is_windows = platform.system().lower() == "windows"
    target = data_dir.ffmpeg / ("ffmpeg.exe" if is_windows else "ffmpeg")
    license_file = data_dir.ffmpeg / "ffmpeg.LICENSE"
    if target.is_file() and license_file.is_file():
        logger.info("ffmpeg already present")
        return

    key = (platform.system().lower(), platform.machine().lower())
    slug = FFMPEG_ASSETS.get(key)
    if slug is None:
        logger.warning("no ffmpeg static build mapped for %s; skipping", key)
        return

    if not target.is_file():
        logger.info("downloading ffmpeg %s", slug)
        _save(target, _fetch(f"{FFMPEG_BASE}/ffmpeg-{slug}"), mode=0o755)
    if not license_file.is_file():
        _save(license_file, _fetch(f"{FFMPEG_BASE}/{slug}.LICENSE"))
    logger.info("ffmpeg installed at %s", target)


def main(args: Sequence[str] = ()) -> int:
    """`--no-search-model` leaves out the model for searching by description and labels (1.5 GB)."""
    download_exiftool(DATA_DIR)
    download_insightface(DATA_DIR)
    if "--no-search-model" not in args:
        download_search_model(DATA_DIR)
    download_ffmpeg(DATA_DIR)
    logger.info("all app assets present")
    return 0


if __name__ == "__main__":
    configure_logging(WEB_LOG_FILE)
    sys.exit(main(sys.argv[1:]))

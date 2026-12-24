"""Per-stage indexing profiler.

Breaks `index_photo` down into its constituent stages (exiftool metadata, image
decode, face detection+embedding, thumbnail crops) and reports where wall-clock
time goes, so optimization effort lands on the dominant stage. Runs single-process
on purpose: parallelism (the spawn worker pool) speeds the whole thing up but
doesn't change the *proportions* between stages.

Face detection + embedding is now a single fused InsightFace call (SCRFD + ArcFace),
so it's one "faces" stage rather than the old detect/encode split. exiftool runs once
per index batch, as in index_photo_task.

Usage:
    python -m scripts.profile_index_stages "<dir>" [--limit N]
"""
import argparse
import tempfile
import time
from pathlib import Path

from yaffo.lib.common import ASSET_DIR, MODEL_CACHE_DIR, PHOTO_EXTENSIONS
from yaffo.lib.faces.face_analysis import FaceDetector, detection_settings_from_config
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.media.image import image_to_numpy, upright_image_from_path
from yaffo.lib.indexing.index_jobs import INDEX_BATCH_SIZE
from yaffo.lib.indexing.index_photos import save_face_thumbnail
from yaffo.lib.media.photo_dates import get_photo_date_info

STAGES = ["exif", "decode", "faces", "thumbs"]


def _photo_files(directory: Path, limit: int | None) -> list[Path]:
    files = sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in PHOTO_EXTENSIONS and not p.name.startswith(".")
    )
    return files[:limit] if limit else files


def profile_stages(files: list[Path], thumb_dir: Path) -> tuple[dict[str, float], int, float]:
    agg = {k: 0.0 for k in STAGES}
    faces_total = 0
    detection = detection_settings_from_config(None)
    exiftool = ExifTool(ASSET_DIR)
    detector = FaceDetector(MODEL_CACHE_DIR)
    wall = time.perf_counter()
    exif_by_path = {}
    s = time.perf_counter()
    for i in range(0, len(files), INDEX_BATCH_SIZE):
        exif_by_path.update(exiftool.read_batch(files[i:i + INDEX_BATCH_SIZE]))
    agg["exif"] += time.perf_counter() - s
    for p in files:
        s = time.perf_counter(); upright = upright_image_from_path(p); img = image_to_numpy(upright); agg["decode"] += time.perf_counter() - s
        get_photo_date_info(str(p), exif_by_path[p])  # cheap; rolled into exif's neighborhood
        s = time.perf_counter(); faces = detector.detect(img, detection); agg["faces"] += time.perf_counter() - s
        s = time.perf_counter()
        for i, f in enumerate(faces):
            save_face_thumbnail(upright, p.stem, i, thumb_dir, (f.location_top, f.location_right, f.location_bottom, f.location_left))
        agg["thumbs"] += time.perf_counter() - s
        faces_total += len(faces)
    return agg, faces_total, time.perf_counter() - wall


def main() -> None:
    parser = argparse.ArgumentParser(description="Per-stage indexing profiler")
    parser.add_argument("directory", help="folder of photos to profile")
    parser.add_argument("--limit", type=int, default=None, help="only the first N files")
    args = parser.parse_args()

    files = _photo_files(Path(args.directory), args.limit)
    if not files:
        print(f"No photos found in {args.directory}")
        return
    thumb_dir = Path(tempfile.mkdtemp(prefix="yaffo_profile_"))

    agg, faces, wall = profile_stages(files, thumb_dir)
    n = len(files)
    print(f"\n{n} photos, {faces} faces, wall {wall:.1f}s  ({wall / n * 1000:.0f} ms/photo avg)\n")
    print(f"{'stage':<10}{'total s':>9}{'ms/photo':>10}{'% wall':>8}")
    print("-" * 37)
    for k, v in sorted(agg.items(), key=lambda x: -x[1]):
        print(f"{k:<10}{v:>9.1f}{v / n * 1000:>10.0f}{v / wall * 100:>7.0f}%")


if __name__ == "__main__":
    main()

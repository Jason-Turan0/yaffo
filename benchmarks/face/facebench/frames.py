"""Extract the video frames Yaffo samples for face detection, as the app does.

Offsets mirror yaffo/lib/indexing/index_video.py (_sample_offsets): one frame every 3s,
capped at 20, evenly spaced. Frames are written as PNG like the app (re-compressing
an already-compressed video frame would add artifacts), cached next to the test set,
and loaded through the same decoder as photos.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from facebench.imageio import load_rgb

DEFAULT_FFMPEG = Path.home() / "Library/Application Support/yaffo/ffmpeg/ffmpeg"

FACE_SAMPLE_INTERVAL = 3.0
FACE_SAMPLE_MAX_FRAMES = 20
POSTER_FALLBACK_OFFSET = 1.0


def sample_offsets(duration: float | None) -> list[float]:
    if not duration or duration <= 0:
        return [POSTER_FALLBACK_OFFSET]
    n = min(FACE_SAMPLE_MAX_FRAMES, max(1, int(duration // FACE_SAMPLE_INTERVAL)))
    return [duration * (i + 1) / (n + 1) for i in range(n)]


def frame_rgb(video: Path, item_id: str, duration: float | None, index: int,
              cache_dir: Path, ffmpeg: Path = DEFAULT_FFMPEG) -> np.ndarray:
    offsets = sample_offsets(duration)
    if not 0 <= index < len(offsets):
        raise IndexError(f"{item_id}: frame {index} outside {len(offsets)} sampled frames")
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"{item_id}_f{index}.png"
    if not out.exists():
        subprocess.run(
            [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-ss", f"{offsets[index]:.3f}",
             "-i", str(video), "-frames:v", "1", "-y", str(out)],
            capture_output=True, timeout=60, check=True,
        )
    return load_rgb(out)

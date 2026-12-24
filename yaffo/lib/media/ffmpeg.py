"""ffmpeg, the program that takes still frames out of videos.

Like `ExifTool`, it is downloaded on first launch and looked for again on every call."""
from __future__ import annotations

import subprocess
from pathlib import Path

from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.platform_checks import IS_WINDOWS_32, IS_WINDOWS_64

logger = get_logger(__name__, 'background_tasks')

_FRAME_TIMEOUT_SECONDS = 60


class Ffmpeg:
    def __init__(self, ffmpeg_dir: Path) -> None:
        self._ffmpeg_dir = ffmpeg_dir

    @property
    def path(self) -> Path | None:
        name = "ffmpeg.exe" if (IS_WINDOWS_32 or IS_WINDOWS_64) else "ffmpeg"
        program = self._ffmpeg_dir / name
        return program if program.exists() else None

    def is_installed(self) -> bool:
        return self.path is not None

    def grab_frame(self, video_path: Path, offset_seconds: float, out_path: Path) -> bool:
        """Write the frame at `offset_seconds` to `out_path`, whose extension picks the
        format, via a fast seek. ffmpeg applies the container's rotation, so the frame is
        oriented correctly. False if it couldn't, or ffmpeg isn't installed."""
        program = self.path
        if program is None:
            return False
        try:
            result = subprocess.run(
                [
                    str(program), "-hide_banner", "-loglevel", "error",
                    "-ss", f"{offset_seconds:.3f}", "-i", str(video_path),
                    "-frames:v", "1", "-q:v", "3", "-y", str(out_path),
                ],
                capture_output=True,
                timeout=_FRAME_TIMEOUT_SECONDS,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            logger.warning("ffmpeg frame grab failed for %s @ %.2fs: %s", video_path, offset_seconds, e)
            return False
        if result.returncode == 0 and out_path.exists():
            return True
        logger.warning("ffmpeg frame grab failed for %s @ %.2fs: %s",
                       video_path, offset_seconds, result.stderr.decode(errors="replace"))
        return False

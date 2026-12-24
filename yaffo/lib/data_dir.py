"""Where Yaffo keeps its own files. Every file and folder name in the data folder is written
here once, so the code that writes a file and the code that finds or deletes it agree."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DataDir:
    """Creating one touches nothing on disk. `common.DATA_DIR` is this install's; an entry
    point passes it on, and most code takes only the path it needs."""
    root: Path
    # Downloaded tools and models: normally `root`, but a container may keep them in a
    # read-only layer (YAFFO_ASSET_DIR).
    assets: Path

    @property
    def database(self) -> Path:
        return self.root / "yaffo.db"

    @property
    def queue_database(self) -> Path:
        return self.root / "yaffo-queue.db"

    @property
    def config_file(self) -> Path:
        return self.root / "config.toml"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def web_log(self) -> Path:
        return self.root / "yaffo.log"

    @property
    def background_log(self) -> Path:
        """The task host and its workers."""
        return self.root / "background_tasks.log"

    @property
    def watcher_log(self) -> Path:
        return self.root / "watcher.log"

    @property
    def log_files(self) -> tuple[Path, ...]:
        return (self.web_log, self.background_log, self.watcher_log)

    @property
    def model_logs(self) -> Path:
        """AI calls that built a page, theme or automation."""
        return self.root / "model_logs"

    @property
    def assistant_logs(self) -> Path:
        """AI calls of assistant conversations, one folder each: the user's data."""
        return self.root / "assistant_model_logs"

    @property
    def models(self) -> Path:
        return self.assets / "models"

    @property
    def ffmpeg(self) -> Path:
        return self.assets / "ffmpeg"

    def status_file(self, role: str) -> Path:
        return self.root / f"{role}_status.json"

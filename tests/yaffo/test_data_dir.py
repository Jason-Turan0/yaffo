from pathlib import Path

import pytest

from yaffo.lib.data_dir import DataDir

pytestmark = pytest.mark.unit


def test_existing_installs_keep_their_file_names():
    """Renaming one of these would hide a user's library, settings or logs from them."""
    data = DataDir(root=Path("/data"), assets=Path("/assets"))
    assert [str(path) for path in (
        data.database, data.queue_database, data.config_file, data.backups, *data.log_files,
        data.model_logs, data.assistant_logs, data.status_file("web"), data.models, data.ffmpeg,
    )] == [
        "/data/yaffo.db", "/data/yaffo-queue.db", "/data/config.toml", "/data/backups",
        "/data/yaffo.log", "/data/background_tasks.log", "/data/watcher.log",
        "/data/model_logs", "/data/assistant_model_logs", "/data/web_status.json",
        "/assets/models", "/assets/ffmpeg",
    ]


def test_creating_one_touches_nothing_on_disk(tmp_path):
    DataDir(root=tmp_path / "data", assets=tmp_path / "assets")
    assert list(tmp_path.iterdir()) == []

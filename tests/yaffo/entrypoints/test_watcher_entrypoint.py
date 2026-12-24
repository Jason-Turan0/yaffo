"""The watcher's entry point: `build` gives the watcher its database, and every command
that starts the process reaches it."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from watchdog.events import FileDeletedEvent

from yaffo.lib.db import db
from yaffo.lib.db.models import ApplicationSettings, MEDIA_STATUS_INDEXED, MediaItem
from yaffo.entrypoints.watcher import build
from yaffo.tasks import watcher
from tests.yaffo.fakes import data_folder

REPO_ROOT = Path(__file__).resolve().parents[3]


class _Observer:
    """Records what is watched, without waiting on the operating system for events."""
    emitters: list = []

    def __init__(self):
        self.scheduled = {}

    def schedule(self, handler, path, recursive):
        self.scheduled[path] = handler

    def start(self):
        pass

    def stop(self):
        pass

    def join(self):
        pass

    def is_alive(self):
        return True


@pytest.mark.unit
def test_the_watcher_reads_and_updates_the_database_it_was_built_with(tmp_path, monkeypatch):
    media_dir = tmp_path / "photos"
    media_dir.mkdir()
    deleted = media_dir / "gone.jpg"  # indexed, but no longer on disk
    deps = build(tmp_path / "app.db")
    with deps.session_factory() as session:
        db.metadata.create_all(session.get_bind())
        session.add(ApplicationSettings(
            name="media_dirs", type="json", value=json.dumps([{"id": "1", "path": str(media_dir)}])))
        session.add(MediaItem(full_file_path=str(deleted), status=MEDIA_STATUS_INDEXED))
        session.commit()

    observer = _Observer()
    polls = 0

    def sleep(_seconds):
        nonlocal polls
        polls += 1
        if polls == 1:
            observer.scheduled[str(media_dir)].dispatch(FileDeletedEvent(str(deleted)))
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(watcher, "Observer", lambda: observer)
    monkeypatch.setattr(watcher, "SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(watcher, "write_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(watcher, "sweep_expired", lambda: None)
    monkeypatch.setattr(watcher.time, "sleep", sleep)

    watcher.run(deps.session_factory, data_folder(tmp_path))

    assert list(observer.scheduled) == [str(media_dir)]
    with deps.session_factory() as session:
        assert session.query(MediaItem).count() == 0


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("module, role", [("yaffo.tasks.watcher", None), ("yaffo", "watcher")])
def test_each_command_starts_the_watcher(tmp_path, module, role):
    app_engine = build(tmp_path / "yaffo.db").session_factory.kw["bind"]
    db.metadata.create_all(app_engine)
    app_engine.dispose()
    env = {**os.environ, "YAFFO_DATA_DIR": str(tmp_path), "YAFFO_ROLE": role or ""}
    status = tmp_path / "watcher_status.json"

    with (tmp_path / "output.txt").open("wb") as output:
        proc = subprocess.Popen([sys.executable, "-m", module], cwd=REPO_ROOT, env=env,
                                stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and proc.poll() is None and not status.exists():
                time.sleep(0.1)
            running = proc.poll() is None
        finally:
            proc.terminate()
            proc.wait(timeout=30)

    assert running and status.exists(), (tmp_path / "output.txt").read_text()

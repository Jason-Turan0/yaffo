"""Each process writes one log file, and importing Yaffo opens none."""
import logging
import os
import subprocess
import sys

import pytest

from yaffo.entrypoints import task_host, task_worker, watcher, web
from yaffo.lib import logging_config
from yaffo.lib.logging_config import configure_logging, get_logger

pytestmark = pytest.mark.unit


@pytest.fixture
def app_logger():
    """The shared logger, put back afterwards so other tests' caplog still works."""
    logger = logging.getLogger("yaffo")
    before = logger.handlers[:], logger.level, logger.propagate
    yield logger
    for handler in logger.handlers:
        handler.close()
    logger.handlers[:], logger.level, logger.propagate = before


def _files(logger):
    return [h.baseFilename for h in logger.handlers if isinstance(h, logging.FileHandler)]


def test_every_module_writes_to_the_process_file(app_logger, tmp_path):
    log = tmp_path / "process.log"
    configure_logging(log)
    get_logger("yaffo.lib.indexing.index_video").info("from a module")
    get_logger("__main__").info("from python -m")

    lines = log.read_text().splitlines()
    assert [line.rsplit(" - ", 1)[1] for line in lines] == ["from a module", "from python -m"]
    assert all(f" - {os.getpid()} - yaffo." in line for line in lines)


def test_configuring_again_replaces_the_file(app_logger, tmp_path):
    configure_logging(tmp_path / "first.log")
    configure_logging(tmp_path / "second.log")
    assert _files(app_logger) == [str(tmp_path / "second.log")]


def test_level_comes_from_config(app_logger, tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "get_config", lambda *_args: "warning")
    configure_logging(tmp_path / "x.log")
    assert not get_logger("yaffo.x").isEnabledFor(logging.INFO)


class _Configured(Exception):
    pass


@pytest.mark.parametrize("start, module, expected", [
    (web.main, web, "yaffo.log"),
    (web.flask_app, web, "yaffo.log"),
    (task_host.main, task_host, "background_tasks.log"),
    (lambda: task_worker.main(None, None, 0, 1, "", ""), task_worker, "background_tasks.log"),
    (watcher.main, watcher, "watcher.log"),
])
def test_each_entry_point_configures_its_file_first(monkeypatch, start, module, expected):
    def configured(log_file):
        assert log_file.name == expected
        raise _Configured

    monkeypatch.setattr(module, "configure_logging", configured)
    with pytest.raises(_Configured):
        start()


def test_importing_the_app_opens_no_log_file(tmp_path):
    code = "import yaffo.entrypoints.web, yaffo.entrypoints.watcher, yaffo.tasks.implementations"
    subprocess.run([sys.executable, "-c", code], check=True, env={**os.environ, "YAFFO_DATA_DIR": str(tmp_path)})
    assert list(tmp_path.glob("*.log*")) == []

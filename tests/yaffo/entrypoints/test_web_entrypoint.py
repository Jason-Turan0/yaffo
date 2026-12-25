"""How the web process starts the task host and the watcher around the asset downloads."""
import threading
from types import SimpleNamespace

import pytest

from yaffo.entrypoints import web
from yaffo.web.services import web_services
from tests.yaffo.fakes import data_folder

pytestmark = pytest.mark.unit


def _services(exiftool: bool = True, faces: bool = True, ffmpeg: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        exiftool=SimpleNamespace(is_installed=lambda: exiftool),
        faces=SimpleNamespace(is_installed=lambda: faces),
        ffmpeg=SimpleNamespace(is_installed=lambda: ffmpeg))


class FakeProcess:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self):
        return None

    def terminate(self) -> None:
        self.terminated = True


@pytest.fixture
def started(monkeypatch):
    """The roles started so far, their processes, and an event for the host."""
    roles: list[str] = []
    processes: list[FakeProcess] = []
    host_started = threading.Event()

    def popen(_command, env):
        roles.append(env["YAFFO_ROLE"])
        processes.append(FakeProcess())
        if env["YAFFO_ROLE"] == "host":
            host_started.set()
        return processes[-1]

    monkeypatch.setattr(web.subprocess, "Popen", popen)
    return roles, processes, host_started


def _download(finish: threading.Event) -> threading.Thread:
    thread = threading.Thread(target=finish.wait, args=(10,), daemon=True, name="download-test")
    thread.start()
    return thread


def test_host_starts_at_once_when_nothing_is_missing(started):
    roles, _, _ = started
    web._start_background(_services(), [])
    assert sorted(roles) == ["host", "watcher"]


def test_host_waits_for_every_missing_download(started):
    roles, _, host_started = started
    first, second = threading.Event(), threading.Event()

    web._start_background(_services(), [_download(first), _download(second)])
    assert roles == ["watcher"]

    first.set()
    assert not host_started.wait(0.1)
    second.set()
    assert host_started.wait(5)
    assert roles == ["watcher", "host"]


def test_host_starts_after_a_failed_download(started, monkeypatch, tmp_path):
    _, _, host_started = started

    def fail(_data_dir):
        raise OSError("offline")

    for name in ("download_exiftool", "download_insightface", "download_search_model", "download_ffmpeg"):
        monkeypatch.setattr(web, name, fail)
    services = _services(exiftool=False, faces=False, ffmpeg=False)

    downloads = web._start_asset_downloads(data_folder(tmp_path))
    web._start_background(services, [downloads[name] for name in web._missing_for_indexing(services)])

    assert host_started.wait(5)


def test_quitting_during_the_download_never_starts_the_host(started):
    roles, processes, _ = started
    finish = threading.Event()
    background = web._start_background(_services(), [_download(finish)])
    waiting = next(thread for thread in threading.enumerate() if thread.name == "start-host")

    background.stop()
    finish.set()
    waiting.join(5)

    assert roles == ["watcher"]
    assert processes[0].terminated


@pytest.mark.parametrize("exiftool, faces, ffmpeg, expected", [
    (True, True, True, []),
    (False, True, True, ["exiftool"]),
    (True, False, True, ["insightface"]),
    (True, True, False, ["ffmpeg"]),
    (False, False, False, ["exiftool", "insightface", "ffmpeg"]),
])
def test_missing_for_indexing(exiftool, faces, ffmpeg, expected):
    assert web._missing_for_indexing(_services(exiftool, faces, ffmpeg)) == expected


def test_routes_and_the_wait_share_the_same_services(tmp_path):
    deps = web.build(data_folder(tmp_path))
    with deps.app.app_context():
        assert web_services() is deps.services

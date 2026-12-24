"""How many workers the host starts when nothing is configured."""
import os

import pytest

from yaffo.taskq import host

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("cores, expected", [(1, 1), (2, 2), (4, 4), (10, 4), (None, 4)])
def test_default_is_one_per_core_up_to_four(monkeypatch, cores, expected):
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    assert host.default_workers() == expected


@pytest.mark.parametrize("configured, argv, expected", [
    (None, [], 4), (8, [], 8), (8, ["--workers", "6"], 6),
])
def test_config_and_cli_can_go_above_the_default(monkeypatch, configured, argv, expected):
    started = {}

    class FakeHost:
        def __init__(self, **kwargs):
            started.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr(os, "cpu_count", lambda: 10)
    monkeypatch.setattr(host, "Host", FakeHost)
    monkeypatch.setattr("yaffo.config.get_int", lambda section, key, default, **_: (
        configured if key == "workers" and configured is not None else default))
    monkeypatch.setattr("sys.argv", ["host", *argv])

    host.main()

    assert started["num_workers"] == expected

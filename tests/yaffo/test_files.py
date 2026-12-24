"""Atomic writes and moves (yaffo/lib/files.py). The copies are covered by the sync tests."""
import errno
import os
import stat

import pytest

from yaffo.lib import files

pytestmark = pytest.mark.unit


def test_a_failed_write_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    target = tmp_path / "config.toml"
    files.write_atomic(target, "h\u00e9llo")
    assert target.read_bytes() == "h\u00e9llo".encode()

    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(files.os, "replace", fail)
    with pytest.raises(OSError):
        files.write_atomic(target, b"new")
    assert target.read_bytes() == "h\u00e9llo".encode()
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_write_sets_the_mode(tmp_path):
    files.write_atomic(tmp_path / "secret", b"x", mode=0o600)
    assert stat.S_IMODE((tmp_path / "secret").stat().st_mode) == 0o600


@pytest.mark.parametrize("across_drives", [False, True])
def test_a_move_never_overwrites(tmp_path, monkeypatch, across_drives):
    source, folder = tmp_path / "a.jpg", tmp_path / "to"
    source.write_text("new")
    folder.mkdir()
    (folder / "a.jpg").write_text("old")
    if across_drives:
        def rename(*args):
            raise OSError(errno.EXDEV, "Cross-device link")
        monkeypatch.setattr(files.os, "rename", rename)

    moved = files.move_file(source, folder, "a.jpg")

    assert moved == folder / "a (2).jpg" and moved.read_text() == "new"
    assert (folder / "a.jpg").read_text() == "old"
    assert not source.exists() and len(list(folder.iterdir())) == 2


def test_a_move_can_change_only_the_case_of_a_name(tmp_path):
    (tmp_path / "img.jpg").write_text("x")
    files.move_file(tmp_path / "img.jpg", tmp_path, "IMG.jpg")
    assert [p.name for p in tmp_path.iterdir()] == ["IMG.jpg"]

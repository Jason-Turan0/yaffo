from pathlib import Path

import pytest

from yaffo.install.shortcuts import ShortcutRemovalResult
from yaffo.install import setup
from tests.yaffo.fakes import data_folder

pytestmark = pytest.mark.unit


def _answers(*values):
    answers = list(values)

    def input_fn(_prompt):
        if not answers:
            raise AssertionError("unexpected prompt")
        return answers.pop(0)

    return input_fn


def test_run_setup_installs_shortcut_migrates_downloads_and_launches(monkeypatch, tmp_path):
    calls = []

    class Shortcut:
        kind = "desktop entry"
        path = tmp_path / "yaffo.desktop"

    monkeypatch.setattr(setup, "install_shortcut", lambda: calls.append("shortcut") or Shortcut())
    monkeypatch.setattr(setup, "run_migrations", lambda _data_dir: calls.append("migrate"))
    monkeypatch.setattr(setup, "_download_assets", lambda _data_dir, _print_fn: calls.append("assets"))

    setup.run_setup(
        data_folder(tmp_path),
        input_fn=_answers("y", "y"),
        print_fn=lambda _message: None,
        launch_fn=lambda: calls.append("launch"),
    )

    assert calls == ["shortcut", "migrate", "assets", "launch"]


def test_run_uninstall_removes_assets_logs_and_keeps_user_data_by_default(monkeypatch, tmp_path):
    assets = tmp_path / "models"
    logs = tmp_path / "yaffo.log"
    db = tmp_path / "yaffo.db"
    assets.mkdir()
    logs.write_text("log")
    db.write_text("db")

    monkeypatch.setattr(
        setup,
        "uninstall_shortcut",
        lambda: ShortcutRemovalResult(Path("/tmp/yaffo.desktop"), "desktop entry", False),
    )

    setup.run_uninstall(data_folder(tmp_path), input_fn=_answers(""), print_fn=lambda _message: None)

    assert not assets.exists()
    assert not logs.exists()
    assert db.exists()
    assert tmp_path.exists()


def test_run_uninstall_deletes_user_data_after_confirmation(monkeypatch, tmp_path):
    db = tmp_path / "yaffo.db"
    db.write_text("db")

    monkeypatch.setattr(
        setup,
        "uninstall_shortcut",
        lambda: ShortcutRemovalResult(Path("/tmp/yaffo.desktop"), "desktop entry", False),
    )

    setup.run_uninstall(data_folder(tmp_path), input_fn=_answers("y"), print_fn=lambda _message: None)

    assert not db.exists()
    assert not tmp_path.exists()


@pytest.mark.parametrize("answer, kept", [("", True), ("y", False)])
def test_run_uninstall_treats_assistant_conversations_as_user_data(monkeypatch, tmp_path, answer, kept):
    conversation = tmp_path / "assistant_model_logs" / "conversation-1" / "001.json"
    conversation.parent.mkdir(parents=True)
    conversation.write_text("{}")
    monkeypatch.setattr(setup, "uninstall_shortcut",
                        lambda: ShortcutRemovalResult(tmp_path / "Yaffo.app", "app", False))

    setup.run_uninstall(data_folder(tmp_path), input_fn=_answers(answer), print_fn=lambda _message: None)

    assert conversation.exists() is kept


SQLITE_FILES = ["yaffo-queue.db", "yaffo-queue.db-shm", "yaffo-queue.db-wal", "yaffo.db", "yaffo.db-shm", "yaffo.db-wal"]


@pytest.mark.parametrize("answer, left", [("", SQLITE_FILES), ("y", None)])
def test_run_uninstall_leaves_only_the_data_the_user_keeps(monkeypatch, tmp_path, answer, left):
    data = data_folder(tmp_path / "yaffo")
    data.root.mkdir()
    for name in [*SQLITE_FILES, "web_status.json", "watcher_status.json", "watcher.log", "watcher.log.1"]:
        (data.root / name).write_text("x")
    monkeypatch.setattr(setup, "uninstall_shortcut",
                        lambda: ShortcutRemovalResult(tmp_path / "Yaffo.app", "app", False))

    setup.run_uninstall(data, input_fn=_answers(answer), print_fn=lambda _message: None)

    if left is None:
        assert not data.root.exists()
    else:
        assert sorted(path.name for path in data.root.iterdir()) == left

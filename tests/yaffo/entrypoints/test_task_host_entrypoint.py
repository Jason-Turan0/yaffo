"""The task host's entry point: what it gives the host, what it must not load, and when
the processes it starts read the keychain."""
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from yaffo.lib.db import db
from yaffo.lib.db.models import ASSISTANT_EVENT_USER, ASSISTANT_STATUS_RUNNING, Job
from yaffo.lib.db.repositories import assistant_repository
from yaffo.entrypoints import task_host, task_worker
from yaffo.lib.site_agents.model_clients import providers
from yaffo.taskq.store import Store
from tests.yaffo.fakes import data_folder

REPO_ROOT = Path(__file__).resolve().parents[3]

# Stands in for the OS keychain in every process that inherits the environment. It has no
# keys and writes down who asked for which one.
RECORDING_KEYRING = '''
import os
from pathlib import Path
from keyring.backend import KeyringBackend

class Recorder(KeyringBackend):
    priority = 1

    def get_password(self, service, username):
        with Path(os.environ["KEYRING_READS"]).open("a") as reads:
            reads.write(f"{os.getpid()} {username}\\n")

    def set_password(self, service, username, password):
        raise AssertionError("nothing here should write a key")
'''


@pytest.mark.unit
def test_the_host_gets_the_worker_entry_and_a_failure_hook_on_its_database(tmp_path, monkeypatch):
    data_dir = data_folder(tmp_path)
    engine = create_engine(f"sqlite:///{data_dir.database}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Job(id="task-1", name="classify_labels", status="RUNNING"))
        session.commit()
    given = {}

    class FakeHost:
        def __init__(self, **kwargs):
            given.update(kwargs)

        def start(self):
            given["on_task_failed"]("task-1", "classify_labels_automation_task", "worker crashed (exitcode=139)")

    monkeypatch.setattr(task_host, "Host", FakeHost)
    monkeypatch.setattr(task_host, "configure_logging", lambda _file: None)
    monkeypatch.setattr(task_host, "DATA_DIR", data_dir)
    monkeypatch.setattr(sys, "argv", ["host"])

    task_host.main()

    assert given["worker_entry"] is task_worker.main
    with Session(engine) as session:
        assert session.get(Job, "task-1").status == "FAILED"
    engine.dispose()


@pytest.mark.integration
def test_the_host_process_loads_no_task_modules_and_no_key_code():
    """In a fresh interpreter, because this one has already imported both."""
    code = (
        "import sys, yaffo.entrypoints.task_host\n"
        "print(*[m for m in sys.modules if m.startswith(('yaffo.tasks.implementations', 'yaffo.lib.site_agents'))"
        " or m in ('cv2', 'onnxruntime', 'keyring')])"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    assert result.stdout.split() == []


def _wait_for(condition, host, timeout=90.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and host.poll() is None:
        if condition():
            return True
        time.sleep(0.1)
    return False


def _statuses(queue_db: Path) -> dict[str, str]:
    if not queue_db.exists():
        return {}
    conn = sqlite3.connect(queue_db, timeout=30)
    try:
        return dict(conn.execute("SELECT name, status FROM task"))
    except sqlite3.OperationalError:  # the host is still creating the tables
        return {}
    finally:
        conn.close()


@pytest.mark.integration
@pytest.mark.slow
def test_only_a_worker_running_an_ai_task_reads_the_keychain(tmp_path):
    """Runs the real host, workers and task modules on an empty library."""
    (tmp_path / "recording_keyring.py").write_text(RECORDING_KEYRING)
    reads = tmp_path / "reads.txt"
    env = {name: value for name, value in os.environ.items()
           if name not in {provider.env_var for provider in providers.PROVIDERS}}
    env |= {
        "YAFFO_DATA_DIR": str(tmp_path),
        "PYTHON_KEYRING_BACKEND": "recording_keyring.Recorder",
        "KEYRING_READS": str(reads),
        "PYTHONPATH": os.pathsep.join([str(tmp_path), str(REPO_ROOT)]),
    }
    env.pop("YAFFO_DEMO_MODE", None)  # demo mode never reads keys

    engine = create_engine(f"sqlite:///{tmp_path / 'yaffo.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        conversation = assistant_repository.create_conversation(session, "hello")
        assistant_repository.add_event(session, conversation.id, ASSISTANT_EVENT_USER, "hello")
        assistant_repository.set_status(session, conversation.id, ASSISTANT_STATUS_RUNNING)
        conversation_id = conversation.id
    engine.dispose()
    queue_db = tmp_path / "yaffo-queue.db"

    with (tmp_path / "output.txt").open("wb") as output:
        host = subprocess.Popen([sys.executable, "-m", "yaffo.taskq.host", "-w", "1"], cwd=REPO_ROOT, env=env,
                                stdout=output, stderr=subprocess.STDOUT)
        try:
            # The host queues both every-minute tasks as soon as it starts.
            periodic_done = {"dispatch_scheduled_tasks": "done", "sweep_orphaned_jobs": "done"}
            assert _wait_for(lambda: _statuses(queue_db) == periodic_done, host), \
                (_statuses(queue_db), (tmp_path / "output.txt").read_text())
            assert not reads.exists(), reads.read_text()

            Store(str(queue_db)).insert_task("assistant_run_task", [conversation_id], {})
            assert _wait_for(lambda: _statuses(queue_db).get("assistant_run_task") == "done", host), \
                (tmp_path / "output.txt").read_text()
        finally:
            host.send_signal(signal.SIGTERM)
            host.wait(timeout=30)

    [(pid, key)] = [line.split() for line in reads.read_text().splitlines()]
    assert key == providers.get_provider("anthropic").keychain_key  # the default model's provider
    assert int(pid) != host.pid

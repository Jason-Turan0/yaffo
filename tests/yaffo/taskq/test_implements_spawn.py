"""TaskRef tasks run by the real host and spawn-started workers."""
import importlib
import json
import multiprocessing
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from yaffo.taskq import crontab
from yaffo.taskq.host import Host
from yaffo.taskq.worker import DONE, ERROR, worker_main

pytestmark = [pytest.mark.integration, pytest.mark.slow]

_PROBE = '''
import json, os, sqlite3
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from yaffo.taskq import TaskQueue, TaskRef
from yaffo.taskq.worker import worker_main

tq = TaskQueue(filename=os.environ["TASKQ_DB"])
ADD = TaskRef("add")
COLLECT = TaskRef("collect")
AFTER = TaskRef("after")
TICK = TaskRef("tick")
READ_DB = TaskRef("read_db")
MISSING = TaskRef("missing")

def record(*values):
    conn = sqlite3.connect(os.environ["TASKQ_OUT"], timeout=30)
    with conn:
        conn.execute("INSERT INTO out(val) VALUES (?)", (json.dumps(values),))
    conn.close()

@tq.implements(ADD)
def add(a, b, *, task):
    record("add", a + b, task.id)
    return a + b

@tq.implements(COLLECT)
def collect(label, results, *, task):
    record("collect", label, sorted(results))
    return sum(results)

@tq.implements(AFTER)
def after(label, previous, *, task):
    record("after", label, previous)

@tq.implements(TICK)
def tick(*, task):
    record("tick", bool(task.id))

@tq.implements(READ_DB)
def read_db(*, task):
    with task.session_factory() as session:
        return session.execute(text("SELECT 42")).scalar_one()

@tq.task()
def old_plain(x):
    record("old_plain", x)

@tq.task(context=True)
def old_context(x, task=None):
    record("old_context", x, task.id)

def child(inbox, outbox):
    """What a worker's entry point does: build the factory in the child."""
    factory = sessionmaker(create_engine("sqlite://"))
    worker_main(inbox, outbox, 0, 1, "implements_probe", "implements_probe:tq", session_factory=factory)
'''


@pytest.fixture
def probe(tmp_path: Path, monkeypatch):
    # Reading the API key would open a keychain prompt.
    with sqlite3.connect(tmp_path / "out.db") as conn:
        conn.execute("CREATE TABLE out (val TEXT)")
    conn.close()
    (tmp_path / "implements_probe.py").write_text(_PROBE)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("TASKQ_DB", str(tmp_path / "queue.db"))
    monkeypatch.setenv("TASKQ_OUT", str(tmp_path / "out.db"))
    sys.modules.pop("implements_probe", None)
    yield importlib.import_module("implements_probe")
    sys.modules.pop("implements_probe", None)


def _recorded(tmp_path: Path) -> list[list]:
    conn = sqlite3.connect(tmp_path / "out.db")
    try:
        return [json.loads(val) for (val,) in conn.execute("SELECT val FROM out ORDER BY rowid")]
    finally:
        conn.close()


def _status(probe, task_id: str) -> tuple[str, str | None]:
    return tuple(probe.tq.store._conn().execute(
        "SELECT status, error FROM task WHERE id = ?", (task_id,)).fetchone())


def _run_until_finished(tmp_path: Path, probe, periodic=()) -> None:
    host = Host(filename=str(tmp_path / "queue.db"), periodic=list(periodic), num_workers=1,
                max_tasks_per_worker=100, bootstrap="implements_probe", queue_ref="implements_probe:tq",
                worker_entry=worker_main)
    host.setup()
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            host.run_once()
            unfinished = probe.tq.store._conn().execute(
                "SELECT count(*) FROM task WHERE status IN ('ready', 'running')").fetchone()[0]
            if not unfinished:
                return
            time.sleep(0.05)
        pytest.fail(f"work left in the queue; recorded {_recorded(tmp_path)}")
    finally:
        host.shutdown()


def test_refs_run_next_to_old_style_tasks(probe, tmp_path):
    added = probe.tq.enqueue(probe.ADD, 1, b=2)
    probe.old_plain("x")
    old = probe.old_context("y")

    _run_until_finished(tmp_path, probe)

    assert _recorded(tmp_path) == [["add", 3, added.id], ["old_plain", "x"], ["old_context", "y", old.id]]


def test_chord_and_pipeline(probe, tmp_path):
    from yaffo.taskq import chord
    probe.tq.enqueue(
        chord([probe.ADD.s(1, 2), probe.ADD.s(3, 4)], probe.COLLECT.s("sum")).then(probe.AFTER, "end"))

    _run_until_finished(tmp_path, probe)

    assert _recorded(tmp_path)[2:] == [["collect", "sum", [3, 7]], ["after", "end", 10]]


def test_a_periodic_task_gets_a_context(probe, tmp_path):
    _run_until_finished(tmp_path, probe, periodic=[(probe.TICK.name, crontab(minute="*"))])
    # Twice if the minute turned over meanwhile.
    assert _recorded(tmp_path)[0] == ["tick", True]


@pytest.mark.parametrize("stored_context", [True, False])
def test_rows_queued_before_a_task_was_converted_still_run(probe, tmp_path, stored_context):
    store = probe.tq.store
    new = store.insert_task("add", [1, 2], {}, context=stored_context)
    store.insert_task("old_plain", ["x"], {}, context=False)
    old = store.insert_task("old_context", ["y"], {}, context=True)
    # A continuation as it was stored then.
    store.insert_task("add", [3, 4], {}, context=stored_context, continuation=[
        {"single": {"name": "after", "args": ["end"], "kwargs": {}, "context": stored_context}}])

    _run_until_finished(tmp_path, probe)

    recorded = _recorded(tmp_path)
    assert recorded[:3] == [["add", 3, new], ["old_plain", "x"], ["old_context", "y", old]]
    assert recorded[-1] == ["after", "end", 7]


def test_a_missing_implementation_fails_only_that_task(probe, tmp_path):
    missing = probe.tq.enqueue(probe.MISSING)
    probe.tq.enqueue(probe.ADD, 1, 2)

    _run_until_finished(tmp_path, probe)

    status, error = _status(probe, missing.id)
    assert status == "error"
    assert "no implementation is registered for task 'missing'" in error.splitlines()[-1]
    assert [entry[:2] for entry in _recorded(tmp_path)] == [["add", 3]]


@pytest.mark.parametrize("with_factory", [True, False])
def test_a_worker_passes_on_its_session_factory(probe, with_factory):
    ctx = multiprocessing.get_context("spawn")
    inbox, outbox = ctx.Queue(), ctx.Queue()
    if with_factory:
        proc = ctx.Process(target=probe.child, args=(inbox, outbox), daemon=True)
    else:
        proc = ctx.Process(target=worker_main, daemon=True,
                           args=(inbox, outbox, 0, 1, "implements_probe", "implements_probe:tq"))
    proc.start()
    try:
        inbox.put(("task-id", "read_db", [], {}, False))
        _worker_id, task_id, status, payload = outbox.get(timeout=30)
        proc.join(10)
    finally:
        if proc.is_alive():
            proc.terminate()

    assert task_id == "task-id"
    if with_factory:
        assert (status, payload) == (DONE, 42)
    else:
        assert status == ERROR
        assert "used task.session_factory, but none was provided" in payload.splitlines()[-1]

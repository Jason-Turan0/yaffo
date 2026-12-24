"""Tasks declared as a TaskRef and implemented with @queue.implements, next to tasks
that still use the old @queue.task style."""
import functools
import json
import sqlite3
import time

import pytest

from yaffo.runtime_mode import DemoModeOperationBlocked
from yaffo.taskq import (
    PRIORITY_INTERACTIVE, PRIORITY_NORMAL, TaskContext, TaskQueue, TaskRef, chord,
)
from yaffo.taskq.core import on_task_finished

pytestmark = pytest.mark.unit

ADD = TaskRef("add")
COLLECT = TaskRef("collect", priority=PRIORITY_INTERACTIVE, lock_name="collecting")
AFTER = TaskRef("after")


@pytest.fixture
def queue(tmp_path):
    return TaskQueue(str(tmp_path / "queue.db"))


@pytest.fixture
def immediate(tmp_path):
    return TaskQueue(str(tmp_path / "queue.db"), immediate=True)


def _rows(queue) -> list[sqlite3.Row]:
    return queue.store._conn().execute("SELECT * FROM task ORDER BY created_at").fetchall()


def _implement_all(queue) -> list[tuple]:
    calls: list[tuple] = []

    @queue.implements(ADD)
    def add(a, b=0, *, task):
        calls.append(("add", a, b))
        return a + b

    @queue.implements(COLLECT)
    def collect(label, results, *, task):
        calls.append(("collect", label, results))
        return sum(results)

    @queue.implements(AFTER)
    def after(label, previous, *, task):
        calls.append(("after", label, previous))

    return calls


# ---- queueing -----------------------------------------------------------------

def test_enqueue_stores_what_the_declaration_says(queue):
    # Nothing is implemented here: a producer only needs the declaration.
    result = queue.enqueue(COLLECT, "a", results=[1])

    [row] = _rows(queue)
    assert row["id"] == result.id
    assert (row["name"], json.loads(row["args_json"]), json.loads(row["kwargs_json"])) == (
        "collect", ["a"], {"results": [1]})
    assert (row["priority"], row["lock_name"], row["eta"]) == (PRIORITY_INTERACTIVE, "collecting", None)


def test_a_declaration_defaults_to_normal_priority_and_no_lock(queue):
    queue.enqueue(ADD, 1)
    [row] = _rows(queue)
    assert (row["priority"], row["lock_name"]) == (PRIORITY_NORMAL, None)


def test_arguments_named_like_the_queues_own_reach_the_task(immediate):
    received = {}

    @immediate.implements(ADD)
    def add(*, work, delay, ref, lock_name, task):
        received.update(work=work, delay=delay, ref=ref, lock_name=lock_name)

    arguments = {"work": 1, "delay": 2, "ref": 3, "lock_name": 4}
    immediate.enqueue(ADD, **arguments)
    assert received == arguments
    received.clear()
    immediate.enqueue_locked(ADD, "a-lock", **arguments)
    assert received == arguments


def test_schedule_delays_one_call(queue):
    before = time.time()
    queue.schedule(COLLECT, args=("a", [1]), delay=60)
    [row] = _rows(queue)
    assert before + 60 <= row["eta"] <= time.time() + 60
    assert (json.loads(row["args_json"]), row["priority"]) == (["a", [1]], PRIORITY_INTERACTIVE)


def test_enqueue_locked_replaces_the_declared_lock_for_one_call(queue):
    queue.enqueue_locked(COLLECT, "sync-7", "a", results=[])
    queue.enqueue(COLLECT, "a", results=[])
    assert [row["lock_name"] for row in _rows(queue)] == ["sync-7", "collecting"]


def test_non_json_arguments_are_rejected(queue):
    with pytest.raises(TypeError, match="'add' was enqueued with non-JSON-serializable"):
        queue.enqueue(ADD, object())


def test_demo_mode_blocks_every_way_to_queue(queue, monkeypatch):
    monkeypatch.setattr("yaffo.runtime_mode._PROCESS_DEMO_MODE", True)
    for enqueue in (
        lambda: queue.enqueue(ADD, 1),
        lambda: queue.schedule(ADD, (1,), delay=1),
        lambda: queue.enqueue_locked(ADD, "lock", 1),
        lambda: queue.enqueue(chord([ADD.s(1)])),
    ):
        with pytest.raises(DemoModeOperationBlocked):
            enqueue()


# ---- composition --------------------------------------------------------------

def test_chord_and_pipeline_run_in_immediate_mode(immediate):
    calls = _implement_all(immediate)
    immediate.enqueue(chord([ADD.s(1, 2), ADD.s(3, b=4)], COLLECT.s("sum")).then(AFTER, "end"))
    assert calls == [("add", 1, 2), ("add", 3, 4), ("collect", "sum", [3, 7]), ("after", "end", 10)]


def test_chord_and_pipeline_rows_keep_each_declarations_options(queue):
    queue.enqueue(chord([ADD.s(1), ADD.s(2)], COLLECT.s("sum")).then(AFTER, "end"))
    store = queue.store
    for value, row in enumerate(store.fetch_ready(time.time(), 10), start=1):
        store.mark_done(row.id, value)
        on_task_finished(store, row, value)

    [callback] = store.fetch_ready(time.time(), 10)
    assert (callback.name, callback.args, callback.lock_name) == ("collect", ["sum", [1, 2]], "collecting")
    assert _rows(queue)[-1]["priority"] == PRIORITY_INTERACTIVE
    store.mark_done(callback.id, 3)
    on_task_finished(store, callback, 3)

    [last] = store.fetch_ready(time.time(), 10)
    assert (last.name, last.args, last.lock_name) == ("after", ["end", 3], None)


def test_signature_then_ref(immediate):
    calls = _implement_all(immediate)
    immediate.enqueue(ADD.s(1).then(AFTER, "end"))
    assert calls == [("add", 1, 0), ("after", "end", 1)]


# ---- implementing -------------------------------------------------------------

def test_enqueue_returns_the_result_in_immediate_mode(immediate):
    _implement_all(immediate)
    result = immediate.enqueue(ADD, 1, b=2)
    assert (result.id, result()) == (None, 3)


def test_implements_returns_the_function_itself(queue):
    def add(a, *, task):
        return a, task.id

    implemented = queue.implements(ADD)(add)
    assert implemented is add
    assert implemented(1, task=TaskContext("id")) == (1, "id")
    assert _rows(queue) == []


def test_a_second_implementation_is_an_error(queue):
    _implement_all(queue)
    with pytest.raises(ValueError, match="'add' already has an implementation .*add.*cannot also register .*other"):
        @queue.implements(TaskRef("add"))
        def other(*, task):
            pass


def test_the_old_style_cannot_share_a_name_with_an_implementation(queue):
    _implement_all(queue)
    with pytest.raises(ValueError, match="already has an implementation"):
        @queue.task()
        def add():
            pass

    @queue.task()
    def old():
        pass

    with pytest.raises(ValueError, match="already has an implementation"):
        @queue.implements(TaskRef("old"))
        def new(*, task):
            pass


def test_an_implementation_must_take_the_context(queue):
    def without(a):
        pass

    def positional(a, task):
        pass

    def optional(a, *, task=None):
        pass

    for fn in (without, positional, optional):
        with pytest.raises(TypeError, match="required keyword-only argument"):
            queue.implements(ADD)(fn)
    assert queue.registry == {}


def test_a_lock_on_the_implementation_is_an_error(queue):
    with pytest.raises(TypeError, match=r"lock_name='file-sync'"):
        @queue.implements(ADD)
        @queue.lock_task("file-sync")
        def add(*, task):
            pass


def test_a_missing_implementation_says_so(immediate):
    with pytest.raises(LookupError, match="no implementation is registered for task 'add'"):
        immediate.enqueue(ADD, 1)


# ---- context ------------------------------------------------------------------

def test_session_factory_in_immediate_mode(immediate):
    immediate.immediate_session_factory = lambda: "a session"
    seen = []

    @immediate.implements(ADD)
    def add(*, task):
        seen.append((bool(task.id), task.session_factory()))

    immediate.enqueue(ADD)
    assert seen == [(True, "a session")]


def test_using_a_missing_session_factory_says_so(immediate):
    @immediate.implements(ADD)
    def add(*, task):
        with task.session_factory():
            pass

    with pytest.raises(RuntimeError, match="used task.session_factory, but none was provided"):
        immediate.enqueue(ADD)


def test_old_and_new_styles_compose(immediate):
    calls = _implement_all(immediate)

    @immediate.task()
    def old_member(x):
        return x

    @immediate.task(context=True)
    def old_step(previous, task=None):
        calls.append(("old_step", previous, isinstance(task, TaskContext)))
        return 5

    pipeline = chord([old_member.s(1), ADD.s(2)], COLLECT.s("sum"))
    immediate.enqueue(pipeline.then(old_step).then(AFTER, "end"))
    assert calls == [
        ("add", 2, 0), ("collect", "sum", [1, 2]), ("old_step", 3, True), ("after", "end", 5),
    ]


def test_a_ref_can_queue_a_task_that_is_still_old_style(immediate):
    # A producer can be converted before the task is.
    @immediate.task(context=True)
    def add(a, task=None):
        return [a, isinstance(task, TaskContext)]

    assert immediate.enqueue(ADD, 1)() == [1, True]


def test_registration_accepts_wrapped_functions(immediate):
    def passthrough(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return fn(*args, **kwargs)
        return wrapper

    @immediate.implements(ADD)
    @passthrough
    def add(a, *, task):
        return a

    assert immediate.enqueue(ADD, 1)() == 1

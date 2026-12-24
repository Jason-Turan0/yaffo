"""The task queue facade and execution coordinator.

A task is declared as a `TaskRef` and implemented elsewhere with
`@queue.implements(REF)`, so producers never import its code. `queue.enqueue(REF, ...)`
queues one call; `REF.s(...)` / `chord(...)` / `.then(...)` compose graphs, which
`enqueue(pipeline)` persists (or, in immediate mode, runs in-process synchronously for
tests).

Two execution paths share the composition contract:
- **immediate** (tests): recursive, depth-first, in-process; no store, no spawn.
- **persistent** (host): rows in `queue.db`; the host runs leaves in spawn workers
  and calls the coordinator here (`on_task_finished`) to fire chord callbacks and
  pipeline continuations.

The result of each step is appended to the next step's args; a chord callback gets
the list of member results appended -- matching Huey's positional contract (our
tasks return None and ignore the appended value, but the signatures rely on it).
"""
from __future__ import annotations

import inspect
import json
import time
import uuid
from dataclasses import dataclass, replace as dataclass_replace
from typing import TYPE_CHECKING, Any, Callable, Optional, Union, overload

from yaffo.taskq.cron import CronSpec
from yaffo.taskq.signatures import (
    PRIORITY_INTERACTIVE, PRIORITY_NORMAL,
    ChordLink, Link, Pipeline, Signature, SingleLink, TaskRef,
    iter_signatures, links_from_json, links_to_json,
)
from yaffo.taskq.store import Store, TaskRow
from yaffo.runtime_mode import reject_in_demo

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_NO_PREV = object()


def _no_session_factory() -> Session:
    raise RuntimeError(
        "This task used task.session_factory, but none was provided. Pass session_factory "
        "to worker_main, or to TaskContext when calling the task directly. In immediate "
        "mode, set the queue's immediate_session_factory."
    )


@dataclass
class TaskContext:
    """Passed to a task as its `task` keyword argument. `id` is the queue row id;
    `session_factory` opens a database session (`with task.session_factory() as session`)."""
    id: str
    session_factory: Callable[[], Session] = _no_session_factory


class Result:
    """Lightweight handle returned by enqueuing a task. The app never blocks on
    results (progress lives in the Job table), so this only exposes the row id."""
    def __init__(self, id: Optional[str], value: Any = None):
        self.id = id
        self._value = value

    def __call__(self, *args, **kwargs) -> Any:  # pragma: no cover - parity shim
        return self._value


@dataclass(frozen=True)
class Implementation:
    """The function that runs a `TaskRef`'s work."""
    ref: TaskRef
    fn: Callable[..., Any]


# Going away: the old style, where one object both declares and implements a task.
# Use TaskRef and TaskQueue.implements instead.
class Task:
    def __init__(
        self,
        queue: "TaskQueue",
        fn: Callable,
        name: str,
        *,
        context: bool = False,
        lock_name: Optional[str] = None,
        priority: int = PRIORITY_NORMAL,
    ):
        self.queue = queue
        self.fn = fn
        self.name = name
        self.context = context
        self.lock_name = lock_name
        self.priority = priority

    def s(self, *args, **kwargs) -> Signature:
        return Signature(
            task_name=self.name,
            args=tuple(args),
            kwargs=dict(kwargs),
            context=self.context,
            lock_name=self.lock_name,
            priority=self.priority,
        )

    def __call__(self, *args, **kwargs) -> Result:
        return self.queue.enqueue(Pipeline([SingleLink(self.s(*args, **kwargs))]))

    def enqueue_locked(self, lock_name: str, *args, **kwargs) -> Result:
        """Enqueue one call under a lock named at call time (e.g. one lock per
        automation), with `lock_task`'s semantics: if another task holds that lock
        when this one is dispatched, this one is skipped."""
        sig = dataclass_replace(self.s(*args, **kwargs), lock_name=lock_name)
        return self.queue.enqueue(Pipeline([SingleLink(sig)]))

    def schedule(self, args: tuple = (), delay: float = 0) -> Result:
        return self.queue.enqueue(
            Pipeline([SingleLink(self.s(*args))]), delay=delay
        )


class TaskQueue:
    def __init__(self, filename: str, immediate: bool = False):
        self.filename = filename
        self.immediate = immediate
        # What immediate mode puts in each TaskContext. Workers are passed their own.
        self.immediate_session_factory: Optional[Callable[[], Session]] = None
        self.registry: dict[str, Union[Task, Implementation]] = {}
        self.periodic: list[tuple[str, CronSpec]] = []
        self._store: Optional[Store] = None

    @property
    def store(self) -> Store:
        if self._store is None:
            self._store = Store(self.filename)
        return self._store

    # ---- registration ---------------------------------------------------

    def implements(self, ref: TaskRef) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Register the decorated function as the code that runs `ref`.

        It always receives a `TaskContext` as the keyword argument `task`. The function
        is returned unchanged: calling it runs it here, and doesn't queue anything."""
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            task_param = inspect.signature(fn).parameters.get("task")
            # Keyword-only, so a result appended by a chord or pipeline can't land in it.
            # Without a default, so code that still calls the function to queue it fails
            # instead of running it in the caller's process.
            if (task_param is None or task_param.kind is not inspect.Parameter.KEYWORD_ONLY
                    or task_param.default is not inspect.Parameter.empty):
                raise TypeError(
                    f"{fn.__qualname__} implements task '{ref.name}', so it must take its context "
                    f"as a required keyword-only argument: (..., *, task: TaskContext)"
                )
            old_style_lock = getattr(fn, "_taskq_lock_name", None)
            if old_style_lock is not None:
                raise TypeError(
                    f"{fn.__qualname__} implements task '{ref.name}', so its lock belongs in the "
                    f"declaration: TaskRef(..., lock_name={old_style_lock!r})"
                )
            self._register(ref.name, Implementation(ref, fn))
            return fn
        return deco

    def _register(self, name: str, entry: Union[Task, Implementation]) -> None:
        existing = self.registry.get(name)
        if existing is not None and (isinstance(existing, Implementation) or isinstance(entry, Implementation)):
            raise ValueError(
                f"task '{name}' already has an implementation "
                f"({existing.fn.__module__}.{existing.fn.__qualname__}); "
                f"cannot also register {entry.fn.__module__}.{entry.fn.__qualname__}"
            )
        self.registry[name] = entry

    # Going away: `task`, `periodic_task` and `lock_task` are the old style.

    def task(self, context: bool = False, priority: int = PRIORITY_NORMAL) -> Callable[[Callable], Task]:
        """Register a task. `priority=PRIORITY_INTERACTIVE` for work a person is
        waiting on, so it is dispatched ahead of queued bulk work."""
        def deco(fn: Callable) -> Task:
            t = Task(
                self, fn, fn.__name__,
                context=context,
                lock_name=getattr(fn, "_taskq_lock_name", None),
                priority=priority,
            )
            self._register(t.name, t)
            return t
        return deco

    def periodic_task(self, cron: CronSpec) -> Callable[[Callable], Task]:
        """Register a periodic task. Its ticks are interactive priority (the host
        inserts them so, see Host._tick_periodic): they're quick, and a tick stuck
        behind bulk work would make every schedule late."""
        def deco(fn: Callable) -> Task:
            t = Task(self, fn, fn.__name__, priority=PRIORITY_INTERACTIVE)
            self._register(t.name, t)
            self.periodic.append((t.name, cron))
            return t
        return deco

    def lock_task(self, name: str) -> Callable[[Callable], Callable]:
        def deco(fn: Callable) -> Callable:
            fn._taskq_lock_name = name
            return fn
        return deco

    # ---- enqueue --------------------------------------------------------

    @overload
    def enqueue(self, work: TaskRef, /, *args: Any, **kwargs: Any) -> Result: ...

    @overload
    def enqueue(self, work: Pipeline, /, delay: float = 0) -> Result: ...

    def enqueue(self, work: Union[TaskRef, Pipeline], /, *args: Any, **kwargs: Any) -> Result:
        """Queue one call of a task, `enqueue(REF, *args, **kwargs)`, or a composed
        graph, `enqueue(chord(...))`."""
        if isinstance(work, TaskRef):
            return self._enqueue_pipeline(Pipeline([SingleLink(work.s(*args, **kwargs))]))
        return self._enqueue_pipeline(work, *args, **kwargs)

    def enqueue_locked(self, ref: TaskRef, lock_name: str, /, *args: Any, **kwargs: Any) -> Result:
        """Queue one call under a lock named now (e.g. one per automation) instead of the
        one in the declaration. If another task holds that lock when this one is
        dispatched, this one is skipped."""
        return self.enqueue(dataclass_replace(ref, lock_name=lock_name), *args, **kwargs)

    def schedule(self, ref: TaskRef, args: tuple = (), delay: float = 0) -> Result:
        """Queue one call that becomes ready after `delay` seconds."""
        return self._enqueue_pipeline(Pipeline([SingleLink(ref.s(*args))]), delay=delay)

    def _enqueue_pipeline(self, pipeline: Pipeline, delay: float = 0) -> Result:
        reject_in_demo("task enqueueing")
        _assert_json_safe(pipeline.links)
        if self.immediate:
            value = self._run_immediate(pipeline.links, _NO_PREV)
            return Result(None, value)
        eta = (time.time() + delay) if delay else None
        task_id = enqueue_pipeline_rows(self.store, pipeline.links, _NO_PREV, eta=eta)
        return Result(task_id)

    # ---- execution ------------------------------------------------------

    def run_task(self, name: str, args: list, kwargs: dict, context: TaskContext) -> Any:
        """Run a task's code in this process and return its result."""
        entry = self.registry.get(name)
        if entry is None:
            raise LookupError(
                f"no implementation is registered for task '{name}'. Implement it with "
                f"@task_queue.implements(...), in a module that the worker's bootstrap "
                f"module imports (or, in immediate mode, that this process has imported)"
            )
        # The registration decides, not the row's stored `context`: rows can be older
        # than the registration, or come from a producer that has only the TaskRef.
        if isinstance(entry, Implementation) or entry.context:
            kwargs = {**kwargs, "task": context}
        result = entry.fn(*args, **kwargs)
        assert_json_result(name, result)
        return result

    # ---- immediate (synchronous, in-process) ----------------------------

    def _run_immediate(self, links: list[Link], prev: Any) -> Any:
        for link in links:
            if isinstance(link, SingleLink):
                args = list(link.sig.args)
                if prev is not _NO_PREV:
                    args.append(prev)
                prev = self._run_one(link.sig.task_name, args, dict(link.sig.kwargs))
            elif isinstance(link, ChordLink):
                # An empty group is immediately done: results is [], the callback
                # fires once with that empty list, and the chain continues. (No
                # special-casing needed in the app for empty import/index stages.)
                results = [
                    self._run_one(m.task_name, list(m.args), dict(m.kwargs))
                    for m in link.members
                ]
                if link.callback is not None:
                    cb = link.callback
                    prev = self._run_one(cb.task_name, list(cb.args) + [results], dict(cb.kwargs))
                else:
                    prev = results
        return None if prev is _NO_PREV else prev

    def _run_one(self, name: str, args: list, kwargs: dict) -> Any:
        session_factory = self.immediate_session_factory or _no_session_factory
        return self.run_task(name, args, kwargs, TaskContext(str(uuid.uuid4()), session_factory))


def _assert_json_safe(links: list[Link]) -> None:
    """Fail loudly at the enqueue boundary if any task's args/kwargs aren't
    JSON-serializable. Everything enqueued is persisted as JSON and its return
    value is JSON-appended to downstream steps, so a non-JSON arg would otherwise
    blow up deep in the store (or in a worker) with an opaque error."""
    for sig in iter_signatures(links):
        try:
            json.dumps(list(sig.args))
            json.dumps(dict(sig.kwargs))
        except TypeError as e:
            raise TypeError(
                f"task '{sig.task_name}' was enqueued with non-JSON-serializable "
                f"args/kwargs ({e}); task payloads must be JSON-safe "
                f"(ids/strings/numbers/lists/dicts/None)"
            ) from e


def assert_json_result(task_name: str, result: Any) -> None:
    """The return-value counterpart of `_assert_json_safe`: a task's result is
    stored as JSON and appended (positionally) to downstream chord callbacks /
    pipeline steps, so it must be JSON-serializable. Checked right after a task
    runs (in the worker and in immediate mode) so a bad return surfaces as a clear
    task failure instead of crashing the host's store write."""
    try:
        json.dumps(result)
    except TypeError as e:
        raise TypeError(
            f"task '{task_name}' returned a non-JSON-serializable value ({e}); "
            f"task return values must be JSON-safe "
            f"(ids/strings/numbers/lists/dicts/None) -- they are persisted and "
            f"appended to downstream steps"
        ) from e


# ---- coordinator (shared by host; pure functions over a Store) ----------

def enqueue_pipeline_rows(
    store: Store, links: list[Link], prev: Any, eta: Optional[float] = None
) -> Optional[str]:
    """Materialise the head of a pipeline as queue rows. The tail (remaining
    links) rides along as the head's `continuation`, replayed by `on_task_finished`
    when the head completes. Returns the head task id (None for a chord head)."""
    if not links:
        return None
    head, rest = links[0], links[1:]

    if isinstance(head, SingleLink):
        sig = head.sig
        args = list(sig.args)
        if prev is not _NO_PREV:
            args.append(prev)
        return store.insert_task(
            sig.task_name, args, dict(sig.kwargs),
            context=sig.context, lock_name=sig.lock_name, priority=sig.priority, eta=eta,
            continuation=links_to_json(rest) if rest else None,
        )

    # ChordLink
    members = head.members
    callback_json = json.dumps(head.callback.to_dict()) if head.callback else None
    continuation_json = json.dumps(links_to_json(rest)) if rest else None
    if not members:
        # Empty group is immediately done: there are no members to wait on, so
        # fire the callback now (with an empty results list) carrying the rest of
        # the pipeline, or run the continuation directly if there's no callback.
        if head.callback is not None:
            cb = head.callback
            return store.insert_task(
                cb.task_name, list(cb.args) + [[]], dict(cb.kwargs),
                context=cb.context, lock_name=cb.lock_name, priority=cb.priority,
                continuation=links_to_json(rest) if rest else None,
            )
        if rest:
            return enqueue_pipeline_rows(store, rest, [])
        return None
    group_id = store.create_group(callback_json, continuation_json, len(members))
    for m in members:
        store.insert_task(
            m.task_name, list(m.args), dict(m.kwargs),
            context=m.context, lock_name=m.lock_name, priority=m.priority, group_id=group_id,
        )
    return None


def on_task_finished(store: Store, row: TaskRow, result: Any) -> None:
    """Fire follow-ups after a leaf task completes: advance the chord group it
    belongs to (and run the callback once the barrier is met), or replay its
    pipeline continuation with `result` appended."""
    if row.group_id:
        group = store.add_group_result(row.group_id, result)
        if group.finished < group.total:
            return
        continuation = links_from_json(json.loads(group.continuation_json)) if group.continuation_json else []
        if group.callback_json:
            cb = Signature.from_dict(json.loads(group.callback_json))
            store.insert_task(
                cb.task_name, list(cb.args) + [group.results], dict(cb.kwargs),
                context=cb.context, lock_name=cb.lock_name, priority=cb.priority,
                continuation=links_to_json(continuation) if continuation else None,
            )
        elif continuation:
            enqueue_pipeline_rows(store, continuation, group.results)
        return

    if row.continuation:
        enqueue_pipeline_rows(store, links_from_json(row.continuation), result)

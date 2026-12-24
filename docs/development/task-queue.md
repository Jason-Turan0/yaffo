# Task Queue Standards

Yaffo uses a purpose-built SQLite-backed task queue in `yaffo/taskq/`. The queue
runs background work in `spawn`-started child processes so CPU-bound native code
such as InsightFace/onnxruntime can run concurrently without risking the Flask
process or the queue host.

This document is the reference for defining, enqueueing, composing, running, and
testing background tasks.

## Architecture

The task queue has three process roles:

```text
Flask app / watcher / task code
  producer only: enqueue task rows
        |
        v
queue.db SQLite store
        |
        v
taskq host
  scheduler, dispatcher, coordinator, supervisor
        |
        v
spawn worker children
  import task registry and run task functions
```

Key modules:

- `yaffo/taskq/core.py` — `TaskQueue`, registering and queueing tasks, immediate
  mode, and graph coordination.
- `yaffo/taskq/signatures.py` — `TaskRef`, and the `REF.s(...)`, `chord(...)` and
  `.then(...)` composition primitives.
- `yaffo/taskq/store.py` — SQLite queue schema and persistence operations.
- `yaffo/taskq/host.py` — host process, scheduler, dispatcher, supervisor, and
  worker recycling.
- `yaffo/taskq/worker.py` — the loop a spawned worker child runs.
- `yaffo/entrypoints/task_host.py` and `task_worker.py` — start the host and each
  worker. They create the process's database access and pass it in; the host is also
  given the function its workers run and its failure hook.
- `yaffo/taskq/cron.py` — minute-granularity cron spec used by periodic tasks.
- `yaffo/task_queue.py` — process-wide `task_queue` object.
- `yaffo/task_refs.py` — task declarations.
- `yaffo/background_tasks/tasks/` — task implementations.
- `yaffo/background_tasks/periodic.py` — declarative periodic task list the host
  reads without importing task modules.

The host does not run task code and must not import `yaffo.background_tasks.tasks`.
Only worker children import the task registry. This keeps native ML libraries out
of the supervisor process, so a worker crash can be recorded and recovered without
killing the host.

## Running the Queue

Start only the task host:

```shell
inv start-tasks
inv start-tasks --workers=8 --recycle=200
```

Start the local app, task host, and watcher together:

```shell
inv app-local
```

Run the host directly:

```shell
python -m yaffo.taskq.host -w 4 -r 100
```

Host flags:

- `-w`, `--workers` — number of spawned worker children.
- `-r`, `--recycle` — number of tasks a child handles before exiting cleanly and
  being replaced.

The host defaults come from `config.toml` `[tasks] workers` and `recycle`, then
fall back to the CPU count (up to 4) and `100`. CLI flags override config values.

The host logs to the `background_tasks` logger and records startup details,
worker count, recycle interval, periodic task names, task failures, worker
crashes, and shutdown events.

## Persistence Model

The durable queue file is `QUEUE_DB_PATH` from `yaffo.common`, normally
`queue.db` under the configured Yaffo data directory.

`Store` creates these tables:

- `task` — queued/running/completed task rows.
- `task_group` — chord barrier state and member results.
- `task_lock` — named locks (see *Locks*).
- `periodic_state` — single-fire minute tracking for periodic tasks.
- `watcher_suppression` — file watcher self-write loop guard.

SQLite is opened with WAL mode, `busy_timeout=30000`, `synchronous=NORMAL`, and
thread-local connections.

The process boundary is strict:

- producers insert new `ready` task rows only;
- the host is the sole mutator of task status;
- worker children execute task functions and report results or exceptions back
  to the host over IPC.

Because the host is the only status mutator, dispatch is race-free without
cross-process status locking.

Task statuses:

- `ready`
- `running`
- `done`
- `error`
- `skipped`

On host startup, `running` tasks stranded by a previous host crash are requeued
to `ready`, and held task locks are cleared. This gives the queue at-least-once
execution semantics.

The host dispatches due `ready` rows by `priority` (highest first), then by
`created_at`. See *Priority* under *Defining Tasks*. Existing `queue.db` files
gain the `priority` column when a `Store` first opens them.

## Defining Tasks

A task has two parts, so that queueing work never loads the code that does it.

**Declare it** in `yaffo/task_refs.py`, which imports only `yaffo.taskq`:

```python
from yaffo.taskq import TaskRef

GENERATE_EXAMPLE = TaskRef("generate_example_task")
```

**Implement it** in a module under `yaffo/background_tasks/tasks/`:

```python
from yaffo.task_queue import task_queue
from yaffo.task_refs import GENERATE_EXAMPLE
from yaffo.taskq import TaskContext


@task_queue.implements(GENERATE_EXAMPLE)
def generate_example_task(example_id: int, *, task: TaskContext) -> None:
    with task.session_factory() as session:
        ...
```

- The declaration holds everything a producer needs: the name, `priority` and
  `lock_name`.
- The name is what queued rows store. Changing it strands work that is already queued.
- Each declaration has exactly one implementation. A second one is an error when it
  is registered; `tests/yaffo/test_task_refs.py` finds a missing one.
- `implements` returns the function unchanged. Calling it runs it in the current
  process and queues nothing, which is what tests want.

Every implementation, periodic ones included, receives a `TaskContext` as `task`,
which must be a required keyword-only argument:

- `task.id` is the queue row id, and the value stored in `JobResult.task_id` when a
  durable link between app job data and queue task data is needed.
- `task.session_factory` opens a database session. The process that runs the task
  provides it: `worker_main(..., session_factory=...)`, or
  `task_queue.immediate_session_factory` in immediate mode. Using it when none was
  provided raises an error that says so.

### The old style

Tasks declared with `@task_queue.task(...)`, `@task_queue.periodic_task(...)` and
`@task_queue.lock_task(...)` still work, and are queued by calling them. They get a
`TaskContext` only with `context=True`. Don't add new ones: this style goes away once
every task is converted (see
[Dependency Injection and Package Layout Refactor](dependency-injection-refactor.md)).

Whether a task gets a context depends on how it is registered, not on the `context`
value stored with a queued row, so work queued before a task is converted still runs.

### Priority

Mark a task `PRIORITY_INTERACTIVE` when a person is waiting on it (an assistant
reply, a page/automation/theme generation, face assignment):

```python
from yaffo.taskq import PRIORITY_INTERACTIVE, TaskRef

ASSISTANT_RUN = TaskRef("assistant_run_task", priority=PRIORITY_INTERACTIVE)
```

Bulk work (index, import, duplicates, tag export, automation runs) stays at the
default `PRIORITY_NORMAL`. An index run queues its whole backlog of batches at
once; without priority, anything queued after it waits for all of them. Priority
only changes the order in which ready tasks get a free worker; it never interrupts
a running task, so an interactive task can still wait for one running batch to
finish. Keep interactive tasks short. A long task marked interactive delays the
other interactive tasks behind it.

The priority is captured in the `Signature`, so chord members, callbacks and
pipeline steps keep their own task's priority. Periodic ticks are always
interactive, since a tick stuck behind bulk work would make every schedule late.

`Store.queue_wait(name, args)` reports how many tasks will be dispatched before a
waiting task and what is running now. The assistant's chat poll uses it to say why
a reply hasn't started (`yaffo/site_agents/assistant/run_queue.py`).

Rules for task definitions:

- Imports go at module top level, following project style.
- Task arguments, keyword arguments, and return values must be JSON-safe:
  strings, numbers, booleans, `None`, lists, and dictionaries.
- Pass database ids and file paths as strings/numbers. Do not pass ORM objects,
  sessions, `Path` objects, datetimes, functions, classes, or open handles.
- Open database sessions inside the task, from `task.session_factory`, and close them
  normally.
- A task must not depend on Flask request context.
- A task may enqueue more tasks, but it must preserve the same JSON-safe payload
  contract.
- A task must return `None` unless a downstream pipeline/chord step genuinely
  needs a JSON result.

The queue validates JSON-safe args at enqueue time and JSON-safe return values
immediately after task execution. Violations are task errors, not host crashes.

## Registering Tasks

Every task module that should run in workers must be imported by
`yaffo/background_tasks/tasks/__init__.py`. Worker children import that package
at startup for registration side effects.

The host uses `yaffo/background_tasks/periodic.py` for periodic scheduling and
must not import the task registry. When adding a periodic task, add both:

1. the declaration and implementation, like any other task;
2. the `(REF.name, cron_spec)` entry in `PERIODIC_TASKS`.

The host inserts periodic rows by name, always at `PRIORITY_INTERACTIVE` and without
a lock, whatever the declaration says.

## Enqueueing Tasks

Queue one call with its declaration. This returns a lightweight `Result` handle:

```python
from yaffo.task_queue import task_queue
from yaffo.task_refs import GENERATE_EXAMPLE

result = task_queue.enqueue(GENERATE_EXAMPLE, example_id)
task_id = result.id
```

The app does not block on queue results. User-visible progress belongs in the
`Job` and `JobResult` tables, not in queue result polling.

Delayed execution:

```python
task_queue.schedule(COMPLETE_JOB, args=(job_id,), delay=3)
```

Delayed tasks become claimable when their `eta` has passed.

| Old style | With a `TaskRef` |
|---|---|
| `some_task(a, b=1)` | `task_queue.enqueue(SOME_TASK, a, b=1)` |
| `some_task.schedule(args=(a,), delay=3)` | `task_queue.schedule(SOME_TASK, args=(a,), delay=3)` |
| `some_task.enqueue_locked("lock", a)` | `task_queue.enqueue_locked(SOME_TASK, "lock", a)` |
| `some_task.s(a)`, `.then(other_task, b)` | `SOME_TASK.s(a)`, `.then(OTHER_TASK, b)` |

## Composition

Use signatures for deferred calls:

```python
import_sig = IMPORT_PHOTO.s(job_id, paths)
index_sig = INDEX_PHOTO.s(job_id, paths)
```

Use `.then(...)` for pipelines:

```python
pipeline = IMPORT_PHOTO.s(job_id, paths).then(START_INDEX_STAGE, index_job_id)
task_queue.enqueue(pipeline)
```

Pipeline semantics:

- each step runs after the previous step finishes;
- the previous step result is appended positionally to the next step's args;
- tasks that do not need the previous result should accept an optional trailing
  argument, such as `prev_result=None`, when they are used in a pipeline.

Use `chord(members, callback)` for a group plus barrier callback:

```python
from yaffo.taskq import chord

members = [INDEX_PHOTO.s(job_id, batch) for batch in batches]
pipeline = chord(members, COMPLETE_JOB_CALLBACK.s(job_id))
task_queue.enqueue(pipeline)
```

Chord semantics:

- every member runs independently;
- the callback fires once after all members finish;
- the member result list is appended positionally to the callback args;
- an empty member list fires the callback immediately with an empty result list;
- chord pipelines can continue with `.then(...)`.

Failures do not wedge a graph. If a task raises or a worker crashes, the host
marks that row `error`, advances the graph with `None`, and logs the failure.
Callbacks and continuations must be written to tolerate `None` results when they
can follow a failed task.

## Locks

Set `lock_name` in the declaration when only one task with a given logical lock may
run at a time:

```python
FILE_SYNC = TaskRef("file_sync_task", lock_name="file-sync")
```

When the lock depends on the arguments, such as one per automation, name it as you
queue the call: `task_queue.enqueue_locked(SYNC_RUN, f"sync-{automation_id}", automation_id)`.

If the lock is already held, the host marks the later task `skipped`. It does not
wait, retry, or queue behind the lock holder. Use this only for work where
dropping overlapping runs is correct.

The host releases a held lock when the worker reports a result or when the worker
dies. Startup recovery clears all stale locks.

## Periodic Tasks

Periodic scheduling is minute-granularity only. The host claims each
`(task_name, minute)` once in `periodic_state` and inserts the corresponding task
row.

Periodic ticks are inserted at `PRIORITY_INTERACTIVE`.

The queue-level cron support is intentionally small. Application-level schedules,
including automation cron expressions and `next_run_at`, are evaluated by the
automation scheduler task. The periodic queue task only drives that scheduler
once per minute.

## Idempotency and Replay Safety

The queue is at-least-once. A host crash can requeue a task that had already
started in a worker. Every task must therefore be replay-safe.

Acceptable idempotency patterns:

- write through unique constraints;
- delete-then-insert for derived rows;
- check whether the target work is already complete before writing;
- persist a stable task id or operation id and guard on it;
- make repeated file operations harmless with existence checks.

Do not rely on "this task only runs once." Chords, delayed tasks, periodic tasks,
and worker crash recovery all depend on tasks being safe to replay.

For media indexing, this rule is especially important because generated
thumbnails and derived face rows can otherwise duplicate or leak files. Prefer a
clear cleanup/write sequence over trying to merge partial derived data.

## Cancellation

There is no queue-level revoke. Cancellation is cooperative through app state,
usually `Job.status`.

Long-running tasks must poll the relevant app status helper, such as
`get_job_status(job_id)`, and exit cleanly when cancellation is observed.

- Work that holds its own session should use
  `job_repository.is_job_cancelled(session, job_id)`. It reads through a fresh
  session, so it sees a cancel another process committed.
- `ProgressReporter.run_with_progress` checks every 10 items. It stops early,
  counts the rest as cancelled, and returns `False`, so automation handlers that
  use it get cancellation for free.
- Custom-script runs pass `should_cancel` to the Starlark sandbox. The sandbox
  polls it between messages and kills the evaluator.
- Finalizers (`record_run`, `run_and_record`, file sync's `_close_run`) must not
  overwrite a CANCELLED status with COMPLETED or FAILED. Re-check before writing
  the final status.

## Error Handling

Worker behavior:

- task exceptions are caught in the child and sent to the host with a traceback;
- non-JSON return values become task failures;
- native crashes kill only the child process.
- an errored task is never retried. The host then calls its `on_task_failed`
  hook, which `entrypoints/task_host.py` binds to
  `background_tasks/task_failures.py`: the Job keyed
  by that task's id (a run Job, see `job_repository.run_job_id`) is marked FAILED,
  or just stopped if it was cancelled, so it doesn't read RUNNING forever. Chord
  batches are accounted for by their chord's callback instead (`finalize_job`).

Host behavior:

- successful tasks are marked `done` and coordinated;
- failed tasks are marked `error` and coordinated with `None`;
- crashed workers are respawned;
- result-recording failures are logged and converted to task errors when
  possible.

Task code should still record user-facing failure state in the app database when
that state is part of the feature contract. The queue status is operational
state, not the primary UI progress model.

## Job Outcomes and Problems

A Job never stores text a user reads. It stores codes, and the run history and
job cards translate them at render time (`routes/utilities/run_history.py`), so
every run reads in the viewer's language. The codes live in
`yaffo/job_codes.py`; file sync's outcomes live with it
(`indexing/file_sync.py`, `SYNC_*`).

| Field | Holds |
|---|---|
| `name` | The job kind (`import_photos`, `index_photos`, `find_duplicates`, `remove_duplicates`, `file_sync`) or, for an automation run, the automation's slug. Picks the row's label. |
| `job_data.outcome` + params | How the run ended, with the numbers its sentence needs. |
| `job_data.problem` + `problem_params` | Why the run needs attention (the row's red line). |
| `job_data.details` | Tuning values (thresholds, radius, flags), shown only under the row's Details. |
| `error` | English diagnostics (exception line, sandbox error), shown only under Details and to the assistant. |
| `message` | An English note for debugging and the assistant. The UI never shows it. |

Never store translated text on a Job: a stored translation is frozen in the
language of whoever started the job. A custom script's printed output is its own
content and is shown as-is.

System automation outcomes (`automation_runs.RunOutcome`):

| Code | Automation | Params |
|---|---|---|
| `labeled` | classify_labels | `labeled`, `total` |
| `assigned` | auto_assign_faces | `faces`, `photos` |
| `named` | assign_location_name | `named`, `total` |
| `geotagged` | geotag_from_neighbors | `geotagged`, `total` |
| `written` | export_photo_tag | `written`, `total` |
| `no_media` | any | The scope held no indexed media. |

File sync outcomes: `in_sync`, `started` (`indexed`, `removed`), `failed`,
`cancelled`, and the skips `no_media_dirs`, `no_thumbnail_dir`,
`no_folder_connected`, which read as **Skipped**.

Problems:

| Code | Meaning |
|---|---|
| `media_folder_empty` | File sync left items alone under media folders that hold no files, usually a drive that isn't connected (`roots`, `count`). |
| `items_unprocessed` | Items no batch reported, because a worker stopped mid-batch (`count`). Counted as errors. |
| `worker_stopped` | The task's worker crashed (the host's failure hook). |
| `task_error` | The task raised an exception it didn't handle. |
| `script_error` | A custom script failed. |
| `script_timeout` | A custom script ran past the sandbox time limit. |
| `script_call_limit` | A custom script made too many host calls. |
| `invalid_scope`, `dispatch_failed`, `event_dispatch_failed` | A trigger couldn't start the run (stored as `dispatch_error_code`). |

Chips derived from a Job: Pending, Running, **Stopping** (cancelled, work not
ended: no `completed_at`), Completed, Completed with errors, **Skipped** (a file
sync skip outcome), Failed, Cancelled.

## Immediate Mode for Tests

Set `task_queue.immediate = True` in tests that need synchronous in-process
execution of real task graphs. Immediate mode:

- does not use `queue.db`;
- runs task functions in the current process;
- preserves pipeline/chord result passing;
- creates synthetic context ids;
- gives each `TaskContext` the queue's `immediate_session_factory`, if a test sets one;
- needs the task's implementation imported, since importing `task_refs` doesn't do that;
- still validates JSON-safe return values.

Always restore `task_queue.immediate` and `immediate_session_factory` after the test
(`monkeypatch.setattr` does).

Use immediate mode for composition-level tests and route tests where the work
must complete before assertions. Use persistent queue/host tests for store,
coordination, spawn, crash, and lock behavior.

## Testing Standards

Task changes should include tests proportional to the behavior changed.

Use these existing test areas as anchors:

- `tests/yaffo/taskq/test_coordinator.py` — persistent store coordination.
- `tests/yaffo/taskq/test_host_spawn.py` — spawn pool and crash isolation.
- `tests/yaffo/taskq/test_implements.py` — declaring, implementing and queueing tasks.
- `tests/yaffo/utils/test_index_jobs.py` — immediate-mode import/index graph.
- feature route/task tests near the feature being changed.

Required coverage patterns:

- task payloads are JSON-safe;
- app-visible progress lands in `Job` / `JobResult` as expected;
- composed graphs fire callbacks and continuations exactly once;
- empty groups behave intentionally;
- task replay is safe for writes the task performs;
- cancellation paths leave the app in a coherent state;
- failures are recorded without wedging downstream coordination;
- lock-protected work skips overlapping runs when that is the intended behavior.

Windows remains a target platform for Yaffo, but the spawn host and IPC behavior
have primarily been exercised on macOS. Changes to signal handling, process
termination, queue file locking, or multiprocessing setup should be validated on
Windows before treating that path as supported.

## Operational Boundaries

The queue is single-host and embedded. It is not a distributed task system.

Supported:

- durable local SQLite queue;
- local Flask producer, watcher producer, and worker children sharing the same
  queue file;
- delayed tasks;
- minute periodic tasks;
- pipelines and chords;
- named skip locks;
- cooperative cancellation through app tables;
- worker crash isolation and recycling.

Not supported:

- multi-machine workers;
- external brokers;
- task priorities;
- automatic retries;
- result polling as a product API;
- queue-level revoke;
- greenlet/thread worker pools;
- arbitrary cron evaluation in the queue layer.

## Historical Note

This queue replaced Huey after Huey thread and process workers proved unsuitable
for Yaffo's native ML workload on the target platforms. The important enduring
constraint is process isolation with `spawn`: native inference runs in worker
children, while the host stays small, durable, and recoverable.

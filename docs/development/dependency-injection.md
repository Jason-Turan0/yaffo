# Dependency Injection and Package Layout

How Yaffo's code is grouped, and how each process gives it what it needs.

- Each process has one entry point. It creates the process's dependencies and passes them on.
- Code is grouped by which processes load it. Everything in `yaffo/lib/` loads in all of the
  app's processes, so it takes its dependencies as parameters and never looks them up.

The reason is that the same code runs in processes that are set up differently. Shared code
that reads `db.session` works in the web app and fails in a worker. File sync once ignored
the saved settings because of exactly that.

## Processes and entry points

| Process | Entry point | Database sessions |
|---|---|---|
| Web app | `yaffo/entrypoints/web.py`, which calls `create_app()` in `yaffo/web/app.py` | Flask-SQLAlchemy's `db.session`; needs an app context |
| Task queue host | `yaffo/entrypoints/task_host.py` | Its own session factory, used only when a task fails |
| Task worker (several, started by the host) | `yaffo/entrypoints/task_worker.py` | Its own session factory, given to tasks as `task.session_factory` |
| File watcher | `yaffo/entrypoints/watcher.py` | Its own session factory |

The Starlark sandbox (`yaffo/starlark_worker.py`) is a fifth process. It imports no app code
and receives everything over its pipe. Keep it that way.

`yaffo/__main__.py` picks an entry point from `YAFFO_ROLE`. The background entry points have
a `build()` that creates the dependencies and a `main()` that runs the process:

```python
# yaffo/entrypoints/watcher.py
@dataclass(frozen=True)
class WatcherDeps:
    session_factory: sessionmaker[Session]


def build(db_path: Path) -> WatcherDeps:
    return WatcherDeps(session_factory=create_session_factory(db_path, logger))


def main() -> None:
    configure_logging(WATCHER_LOG_FILE)
    deps = build(DATA_DIR.database)
    watcher.run(deps.session_factory, DATA_DIR)
```

- **Importing a module creates no engine, client or model.** They are created when an entry
  point runs. `yaffo/bootstrap.py` has the builders the entry points share.
- **One small frozen dataclass per process,** with only what that process needs. Don't share
  one between processes.
- **The dataclass stops at the edge.** Code near the entry point takes what it needs from it
  and passes on a session or plain values. Passing the whole object down is a service locator
  by another name.
- **The host never imports task modules,** because it has to survive the crashes they cause.
  It is given the worker's `main` as an argument.

## Passing dependencies

- Use plain function and constructor parameters. Don't add a DI framework or a global
  service locator.
- Make a dependency a required argument. An optional `session` that falls back to
  `db.session` works in the web app and fails in a worker whose caller forgot it.
- Prefer values over the means to get them. A function that needs two settings takes those
  settings, not a session.
- Don't catch the "working outside of application context" `RuntimeError` to fall back to a
  default. That turns a wiring mistake into silently wrong behavior.
- Use a `Protocol` only when there is a second implementation. Otherwise use the concrete
  type or a plain function.
- Take `now` as a parameter where the logic depends on it, such as schedules and expiry.
  Elsewhere, call the clock directly.

For example, a task loads the settings with its own session and passes them down:

```python
detection = get_current_detection_settings(task.session_factory)
index_photo(path, thumbnail_dir, faces, detection, exif_by_path[path])
```

### In a route

Routes pass `db.session`, and take anything else from `web_services()` in
`yaffo/web/services.py`:

```python
set_locale(request.form.get("locale", ""), db.session)
api_key = web_services().api_keys.get(provider_id)
```

Code that reads the current request belongs in `yaffo/web/`, such as `request_locale.py`,
which chooses a page's language.

### In a task

The queue calls a task with JSON arguments, so its dependencies come from a `TaskContext`.
Every task takes one as a required keyword-only argument, periodic tasks included:

```python
@task_queue.implements(INDEX_PHOTO)
def index_photo_task(job_id: str, file_path_batch: list[str], *, task: TaskContext[WorkerServices]) -> None:
    exif_by_path = task.services.exiftool.read_batch([Path(path) for path in file_path_batch])
```

- `task.session_factory` opens database sessions.
- `task.services` is the `WorkerServices` in `yaffo/tasks/services.py`. The worker creates it
  inside its own process, so nothing in it has to be pickled. `taskq` only carries it.

### Queueing work

A task is declared separately from the code that runs it, so queueing work never loads that
code:

```python
# yaffo/lib/task_refs.py: the declaration
GENERATE_PAGE = TaskRef("generate_page_task", priority=PRIORITY_INTERACTIVE)

# a route, or shared code
task_queue.enqueue(GENERATE_PAGE, version.id, message)

# yaffo/tasks/implementations/generate_page.py: loaded only by workers
@task_queue.implements(GENERATE_PAGE)
def generate_page_task(version_id: int, message: str, *, task: TaskContext) -> None: ...
```

The name, priority and lock are set once, in the declaration. Queued work is stored under the
name, so keep it when the function is renamed or moved. If a route also needs to run the code
directly, put that code in `lib`. See [Task Queue Standards](task-queue.md).

## Injected objects

| Object | Defined in | Web | Worker |
|---|---|---|---|
| `FaceDetector` | `lib/faces/face_analysis.py` | Only asks if it's installed | Yes |
| `SearchModel` | `lib/search/search_model.py` | Text encoder, through `MediaSearch` | Yes |
| `ExifTool`, `Ffmpeg` | `lib/media/` | Only asks if they're installed, and where | Yes |
| `SecretStore` | `lib/secrets.py` | Yes | Yes |
| `ApiKeys` | `lib/site_agents/api_keys.py` | Yes | Yes |
| `ModelClients` | `lib/site_agents/model_clients/factory.py` | – | Yes |
| `Transport`, to the P2P engine | `lib/sync/peer_client.py` | In-process, from `peer_transport()` | HTTP |
| `RunMode` | `lib/run_mode.py` | Yes | – |
| `DataDir` | `lib/data_dir.py` | Yes | Yes |
| `trash`, a function | `lib/trash.py` | Yes | Yes |

The host and the watcher are also given what they need from the `DataDir`. Demo mode runs
only the web process, so nothing else has a `RunMode`.

When you add one:

- **Creating it does nothing.** No file is read, no model loaded and no keychain opened until
  a method needs it, so an entry point can create all of them cheaply.
- **Installed is not loaded.** `is_installed()` checks for files on disk, so any process can
  ask. Loading happens inside the first call that needs it.
- **Look for a missing asset again on every call,** because a download can finish while the
  process is running.
- **Raise when it can't work.** An empty result has to mean there was nothing to find.
  `FaceDetector.detect` raises `ModelUnavailable`, and indexing decides to save the photo
  without faces.

### Secrets

- **Never call `keyring` directly.** Use the `SecretStore`, or `ApiKeys` for AI keys.
- **Never change a stored name.** It would sign users out or give the device a new identity.
  The names are the provider's `keychain_key`, a connection's `secret_ref`, and
  `p2p_device_key:<data dir>`, all under the service `yaffo`.
- **Only `ApiKeys` may cache.** One process can refresh an OAuth token that another then
  needs, so the store reads the keychain each time.
- **"Can't be read" is not "not there".** The store raises `SecretUnavailable`. For example,
  sharing then stays off, because making a new device key could unpair every device.
- An AI key is read only when an AI task needs one.

### AI model clients

The `create_*_agent` functions take a `ModelClients`. They don't build a client themselves,
so tests can run the real agent, prompt and tools with a scripted model.

### P2P connection

The P2P engine runs in the web process. Sync code is given a `Transport` to reach it and
never checks which process it is in. Loading an adapter takes no arguments. Whoever loaded it
calls `handler.connect(transport)` before using it.

### Demo mode

Code that has to refuse work in the demo takes a `RunMode`, with no default, so a caller can't
forget it. The demo gets `NoSecrets` and ignores API keys in its environment.

### First launch

The web process downloads the models and tools. If the face model, ExifTool or ffmpeg isn't
installed, it starts the host only when those downloads have ended, whether they worked or
not. Photos indexed earlier would be saved without faces or full metadata, and File Sync
doesn't go back to them.

## Files and paths

- **Paths in the data folder come from `DataDir`,** where each name is written once. Add a
  property there instead of joining a name to the root. The uninstaller also has to know
  about a new file or folder.
- **Take the path you need.** Only code that uses several, such as diagnostics and setup,
  takes the whole `DataDir`.
- **`common.DATA_DIR` is for entry points** and for what is needed during import:
  `config.toml`, the log file names and the queue's file. `create_app` has no default
  database or services, so nothing reaches the installed library by leaving one out. A script
  that wants that library calls `build(DATA_DIR)` in `yaffo/entrypoints/web.py`.
- **Write Yaffo's own files with `write_atomic`** from `yaffo/lib/files.py`, so a crash can't
  leave half a file.
- **Copy and move the user's photos with `place_copy` and `move_file`.** They never overwrite
  a different file. `Path.rename` silently does on macOS and Linux.
- **Take `trash` as an argument** wherever code moves files to the Trash, so a test can't put
  a real file there.

## Settings

New settings use `yaffo/lib/db/repositories/settings_repository.py`. Declare a typed `Setting`
next to the rules for its value, then read and write it with a session:

```python
FILTER_LAYOUT = Setting("filter_layout", "json", default=(), parse=_parse_layout, serialize=json.dumps)

layout = merge_layout(settings_repository.get(db.session, FILTER_LAYOUT))
```

`save` and `clear` commit. Older settings still query `ApplicationSettings` themselves. Convert
one when you are already changing its code. API keys never go in this table.

## What to use directly

| Dependency | Why it isn't injected |
|---|---|
| `task_queue` | The same in every process. In tests, the `queued` fixture replaces it automatically (see below) |
| Loggers | `get_logger(__name__)` opens nothing. The entry point chooses the file. See [Logging](coding-standards.md#logging) |
| `BUNDLE_ROOT`, `STATIC_DIR` and other bundled files | They ship with the app and never move |
| `pathlib` | Tests use a real temporary folder. Don't add a general file system object |
| `db`, `babel` | Flask extensions, bound to the app by `create_app` |
| Subprocess and browser calls in `web/` and `install/` | Only one process uses them |

### The task queue in tests

`tests/yaffo/conftest.py` applies `queued` to every test: work is recorded instead of queued,
and code that reads the queue gets an empty one in the test's folder. It is automatic because
a test that forgets it would still pass while its work landed in a real queue.

- Ask for `queued` to check what was queued.
- Ask for `real_queue` to have work really queued, or run at once with `immediate`.

As a backstop, the same file points `YAFFO_DATA_DIR` at a temporary folder.

## Package layout

| Where | What goes there |
|---|---|
| `yaffo/lib/` | Code that any process can load |
| `yaffo/web/` | Routes, templates, static files, and helpers that need Flask or a request |
| `yaffo/tasks/` | What only the background processes load. Task code is in `implementations/`; importing that package registers every task |
| `yaffo/taskq/` | The queue itself. The queueing half counts as shared; `host` and `worker` don't |
| `yaffo/p2p/` | The P2P engine, which runs only in the web process |
| `yaffo/entrypoints/`, `yaffo/bootstrap.py` | Wiring each process together |
| `yaffo/install/` | Setup, shortcuts, launcher and downloads |
| `yaffo/scripts/` | Migrations and other packaged scripts. Migrations are loaded by file path |
| `yaffo/translations/`, `assistant_knowledge/`, `resources/` | Data files, which build tools find by path |

`yaffo/app.py` and `yaffo/launcher.py` only forward to the new locations, for start commands
and desktop shortcuts that already exist. Don't add code to them.

Inside `lib`, packages are named for what the code is about, such as `faces`, `indexing`,
`media` and `sync`. Don't add a `utils`, `helpers` or `domain` there. A helper goes in the
package it serves, or directly under `yaffo/lib/` if several packages need it.

Some paths are used outside Python, and no Python test notices when one breaks. After moving a
file, search for its old path in `yaffo.spec`, `.github/workflows/`, `deploy/`, `tasks.py`,
`babel.cfg`, `tsconfig.json` and `yaffo_ui_tests/`.

## Import rules

| Code | May import |
|---|---|
| Shared (`lib`, `bootstrap`, the queueing half of `taskq`) | Shared |
| Tasks (`tasks`, `taskq.host`, `taskq.worker`) | Tasks, shared |
| Web | Web, `p2p`, shared |
| `p2p` | `p2p`, shared |
| Startup and tooling (`install`, `scripts`, `launcher`) | Startup and tooling, shared |
| `entrypoints` | Anything but `__main__`. `task_host.py` must not load task modules |
| `__main__` | Anything |
| `starlark_worker` | No app code |

Only `yaffo/__main__.py` imports `entrypoints`. `yaffo/taskq/host.py` and
`yaffo/tasks/watcher.py` also do, inside `if __name__ == "__main__":`, so that `python -m`
still starts them.

Imports go at the top of the file. One that is local on purpose needs `# noqa: PLC0415` and a
comment saying why. See [Coding Standards](coding-standards.md#general-code).

## Tests

Pass a fake instead of patching a module global. `tests/yaffo/fakes.py` has ones for the
models, tools, AI clients, trash and data folder. Test shared code without an app context, so
a hidden dependency on one fails. The Python tests run with an empty keychain.

These tests enforce the conventions:

| Test | Fails when |
|---|---|
| `test_import_rules.py` | An import breaks the rules above, or a new module has no category |
| `test_lib_ambient_globals.py` | Code in `lib` uses `db.session` or a Flask global such as `current_app` |
| `test_task_refs.py` | A task has no implementation or several, or the web app loads task code |
| `entrypoints/` | An entry point wires a process wrongly, or the host loads task modules |

They are in `tests/yaffo/`. Don't add exceptions to them; change the code instead.

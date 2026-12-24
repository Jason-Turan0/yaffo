# Dependency Injection and Package Layout Refactor

Status: **all six stages are done** (December 2026). The follow-ups at the end are not.

It covers two related changes:

1. Give each process one entry point that creates its dependencies and passes them in.
2. Group the code by who uses it: shared, tasks, or web. Web-only code moves under
   `yaffo.web`, and `utils` and `domain` are replaced by packages named for what they do.
   Shared code ends up in `yaffo.lib`, where being in the folder means it loads in every
   process and is handed what it needs.

The everyday rules (pass dependencies as parameters, never look them up) are in
[Coding Standards](coding-standards.md#dependency-injection-refactor-goal) and apply now.

## Why

The same code runs in processes that set up their dependencies differently. The file
sync settings bug came from this: shared code read `db.session`, which only exists in the
web app, so workers silently used defaults.

What each process loaded when its main module was imported, before stage A:

| Process | `yaffo` modules | Notable |
|---|---|---|
| Web app | 309 | Also loads every task and the workers' global engine |
| Task worker | 239 | Loads `yaffo.routes.filter_config` |
| File watcher | 240 | Loads every task, OpenCV included, because it imports `SessionFactory` from the tasks package |
| Task queue host | 35 | Loads no task modules, as intended |

## Entry points

```
yaffo/
  bootstrap.py         # shared builders: engine, session factory
  entrypoints/
    web.py
    task_host.py
    task_worker.py
    watcher.py
```

An entry point builds its dependencies, passes them in, and runs:

```python
# yaffo/entrypoints/watcher.py
@dataclass(frozen=True)
class WatcherDeps:
    session_factory: sessionmaker[Session]


def build(db_path: Path) -> WatcherDeps:
    engine = create_app_engine(db_path)
    return WatcherDeps(session_factory=sessionmaker(engine))


def main() -> None:
    deps = build(DATA_DIR.database)
    watcher.run(deps.session_factory, DATA_DIR)
```

The Starlark sandbox (`yaffo/starlark_worker.py`) stays as it is. It imports no app code
and has nothing to wire.

### Conventions

- **Importing a module creates nothing.** Engines, clients and other resources are
  created only when `build()` is called.
- **One small frozen dataclass per process**, listing only what that process needs. Do
  not share one `AppDeps` between processes.
- **The dataclass stops at the edge.** A task or watcher helper takes what it needs from
  it and passes on a session or plain values. Passing `deps` further down is a service
  locator by another name.
- **Only `yaffo/__main__.py` imports `entrypoints/`**, to pick one from `YAFFO_ROLE`. The
  host needs the worker's `main` to spawn it, so `task_host.py` passes that function to
  the host as an argument.
- **The host never imports task modules**, because it has to survive the crashes they
  cause.
- **Use a `Protocol` only when there is a second implementation.** Otherwise use the
  concrete type or a plain function.
- **Tests pass their own dependencies** instead of patching module globals.

### Tasks and Flask

Tasks are called by the queue with JSON arguments, so they can't be handed a session
directly. Every task receives a `TaskContext` as its `task` keyword argument, and gets a
`session_factory` from it:

```python
@task_queue.implements(INDEX_PHOTO)
def index_photo_task(job_id: str, file_paths: list[str], *, task: TaskContext) -> None:
    with task.session_factory() as session:
        detection = load_detection_settings(session)
```

This is the same for every task, periodic ones included. Older versions stored a
`context` flag with each queued task; it is ignored, so work they queued still runs.

Flask keeps `db.session`, which already manages one session per request. Routes pass it
down as an argument.

### Keeping the web process light

The web process should import only what it needs to answer requests. It never needs the
code of a background task, only a way to queue one. Before stage D, routes imported the
task functions themselves, which loaded every task module and OpenCV with them.

`taskq` itself needs no split: importing it loads the queueing side, not `host` or
`worker`. What has to be separated is declaring a task from implementing it. The queue
already stores only a task's name, arguments, priority and lock, so a declaration can be
plain data:

```python
# yaffo/lib/task_refs.py: imports only yaffo.taskq
GENERATE_PAGE = TaskRef("generate_page_task", priority=PRIORITY_INTERACTIVE)

# routes: queue the work
queue.enqueue(GENERATE_PAGE, version.id, message)

# yaffo/tasks/implementations/generate_page.py: loaded only by workers
@task_queue.implements(GENERATE_PAGE)
def generate_page_task(version_id: int, message: str, *, task: TaskContext) -> None: ...
```

- The name, priority and lock are set once, in the declaration.
- A test checks that every `TaskRef` has exactly one implementation, because a missing one
  would otherwise fail only when a worker picks it up.
- Shared code that queues work, such as `index_jobs`, `thumbnail_repair` and
  `automation_dispatch`, uses the declarations too. That also removes its imports of task
  modules.
- Code that routes run directly, such as `assign_faces_to_person_now`, moves out of the
  task module into shared code.

Other heavy imports in the web process are worth measuring afterwards: scikit-learn, which
`compare_utils` and `routes/faces.py` use for cosine similarity, and the OpenAI and
Anthropic clients, which `site_agents` loads.

## Package inventory

This is how the code was laid out before stage A, under the old names.

Built from the import graph, including imports inside functions, and then checked against
what each module does. Sizes are Python files and lines. "Tasks" covers everything that
runs only in the background processes: host, workers and watcher.

### Shared

| Package | Files | Lines | Notes |
|---|---|---|---|
| `db` | 21 | 5,506 | `repositories/p2p_repository.py` is used only by the web process |
| `domain` | 4 | 635 | `media_filter_params` uses werkzeug's `MultiDict`. To be [replaced](#replacing-utils-and-domain) |
| `utils` | 29 | 3,608 | Four modules are web-only (below). To be [replaced](#replacing-utils-and-domain) |
| `sync` | 41 | 8,299 | `preview` and `setup` are used only by the web process |
| `site_agents` | 78 | 10,366 | `widget_theme` is used only by the web process |
| `themes`, `i18n`, `distance_units` | 3 | 616 | All three have functions with an optional `session` that defaults to `db.session`, which fails in a worker if the caller forgets it. Make it required. `themes` also reads files in `static/`. |
| `common`, `config`, `logging_config`, `run_mode`, `process_status`, `version`, `_build_info` | 7 | 535 | Paths, settings and status |
| `translations/` | – | – | Kept with `i18n`, which loads it. Only the web app translates text |
| `assistant_knowledge/`, `resources/` | – | – | Data files |

### Tasks

| Package | Files | Lines | Notes |
|---|---|---|---|
| `taskq` | 7 | 1,379 | The queue itself. Routes and `site_agents` also use its enqueue side |
| `background_tasks` | 57 | 7,707 | Mixed: see [below](#background_tasks-is-two-packages) |
| `starlark_worker` | 1 | 79 | Sandbox process |

### Web

| Package | Files | Lines | Notes |
|---|---|---|---|
| `routes` | 32 | 10,184 | `filter_config` is also imported by workers |
| `app` | 1 | 163 | `create_app()` |
| `security`, `demo`, `doc_observer`, `template_filters` | 4 | 1,027 | Flask request handling |
| `utils`: `request_helpers`, `open_in_os`, `context`, `file_system` | 4 | (in `utils`) | No task imports them |
| `templates/` | 109 | – | |
| `static/` | 183 | – | Workers read some of these files |
| `p2p` | 25 | 5,078 | Runs only in the web process, but it is a network engine, not web UI. Keep it as its own package |

### Startup and tooling

| Package | Files | Lines | Notes |
|---|---|---|---|
| `__main__`, `launcher`, `setup`, `shortcuts`, `download_assets` | 5 | 1,014 | Launching and installing. The web process also downloads assets |
| `scripts` | 26 | 1,383 | Runtime scripts and migrations |

### `background_tasks` is two packages

Much of `background_tasks` is not task code. Other packages import it, which creates
import cycles: `sync` and `site_agents` both depend on `background_tasks`, and it depends
on both of them.

| Part | Used from outside by | Belongs in |
|---|---|---|
| `automation_sandbox/` (15 modules) | `site_agents`, `sync`, `routes` | Shared, as `yaffo/automation/` |
| `events`, `schedule`, `automation_config`, `automation_dispatch`, `automation_runs` | `routes`, `sync`, `site_agents`, `p2p` | Shared, as `yaffo/automation/` |
| `progress_reporter`, `schedule_scope`, `registry` | Only the automation code above, and tasks | Shared, as `yaffo/automation/` |
| `config`, which creates the queue object | `routes`, `utils`, `site_agents` | Shared, as `yaffo/task_queue.py` |
| `watcher_suppression` | `sync` | Shared |
| `tasks/`, `watcher`, `utils`, `periodic`, `event_filters`, `task_failures` | `routes` import task functions to enqueue work | Tasks |

`automation_dispatch` starts tasks, so moving it needs care: it must not pull the task
modules into everything that imports it.

## Moving web code to `yaffo.web`

```
yaffo/web/
  app.py               # create_app()
  security.py
  demo.py
  doc_observer.py
  template_filters.py
  helpers/             # request_helpers, open_in_os, context, file_system
  routes/
  templates/
  static/
```

This works well with Flask: `Flask(__name__)` finds `templates/` and `static/` next to the
module that creates it. URLs such as `/static/app.js` don't change, so pages, saved
widgets and generated HTML keep working.

### Fix first

Two places would otherwise make shared code depend on `yaffo.web`:

1. **`routes/filter_config.py`** mixes the filter registry and saved layout with a route.
   `automation_sandbox/automation_host.py` and `preferences.py` import the first two. Move
   the filter list and the rules for merging a saved layout to `filters/`, store the layout
   through the new `settings_repository`, and leave the route behind.
2. **Files in `static/` are read by shared code:** `themes.py` (theme tokens),
   `site_agents/widget_api.py` (`static/pages/widget_api.js`) and
   `site_agents/theme/prompt_generator/theme_system_prompt.py`. Each builds the path from
   its own location. Define one `STATIC_DIR` in `common.py` and use it in all three.

`i18n.py` and `translations/` stay shared and stay together. Workers use `i18n` for the
supported locales and the saved language, which tells the AI which language to answer in.

`themes.py` stays shared. Workers generate, save and list custom themes, and read the
built-in theme CSS as examples. Only applying a theme to a page is web work.

Shared modules can keep `lazy_gettext` labels. It only marks the text, and the web app
translates it when a page is rendered. Workers have no Babel setup, so they must not rely
on translated text; they save codes, and the web app translates them.

### What refers to the old paths

About 150 tracked files mention the web folders or modules. Most are updated by search and
replace:

| Where | What |
|---|---|
| Python | `yaffo.routes` and `yaffo.app` imports in the app, `scripts/`, `deploy/demo/seed_demo.py` and tests, including string targets in `monkeypatch` and `patch` |
| Build | `yaffo.spec` data paths, `pyproject.toml` package data, `packaging/make_icons.sh` |
| Frontend tools | `tsconfig.json` (43 paths), `eslint.config.js`, `vitest.config.js`, `package.json`, `tests_js/` |
| Translations | `babel.cfg`, and the static locale and vendor paths in `tasks.py` |
| App startup | `FLASK_APP` in `tasks.py` and `yaffo_ui_tests/lib/services/isolated_runner.ts` |
| Test baselines | `tests/yaffo/i18n_hardcoded_baseline.json` |
| Doc screenshots | 25 `*.lock.json` files store a hash of each source file, keyed by path. Both need updating, or every guide page will look changed and be captured again (see [How to do the move](#how-to-do-the-move)) |
| Docs | Development docs, then rebuild the assistant's bundle |

Keep a one-line `yaffo/app.py` that re-exports `create_app` until nothing outside the repo
uses `yaffo.app:create_app`.

### How to do the move

`scripts/refactor/move_packages.py` does the move. Its default is a dry run on a temporary
copy, and `--apply` changes the checkout. If
the branch changes in the meantime, rerun the script instead of resolving conflicts.

1. **[rope](https://github.com/python-rope/rope) moves the modules** and rewrites their
   imports. Run it with `uvx --with rope`; it doesn't need to be a project dependency.
2. **An exact replace updates module names in strings**, which rope leaves alone. They
   are almost all `monkeypatch.setattr("yaffo.routes...")` targets in tests: about 70 of
   the 280 or so module names in test strings.
3. **An exact replace updates file paths** in the config files and tests listed above.
4. **The script updates the lock files:** rename the keys, and recompute a file's hash
   only when nothing but its imports changed. Any other difference is a real change that
   should trigger a new capture.
5. **Print whatever is left** that still mentions an old name, to fix by hand.

Trials on scratch clones moved everything in both plans. Rope left no old imports, but on
`utils` and `domain` it made a few wrong edits, such as rewriting `import time`. The script
corrects these, and stops if any file's imports change by more than the renames. The
Python, Vitest and UI unit test results were the same as before the move. Rebuild the
assistant's bundle afterwards, and update the package names in `test_import_rules.py`.

All 25 lock files already contain stale hashes, so every guide page will be flagged for new
screenshots whatever the move does.

To check the result:

- the import graph before and after matches, apart from the renames;
- no old names remain, except the `yaffo/app.py` shim;
- the test suites and the packaged app pass, as listed under [Order](#order).

The worker also imports two modules by name, through `DEFAULT_BOOTSTRAP` and
`DEFAULT_QUEUE_REF` in `taskq/worker.py`. Update those strings
if their modules move. Queued work is safe: the queue stores a task's function name, not its
module.

## Replacing `utils` and `domain`

Neither name says what the code does, and face code is split between them. Both packages
go away. Their files move to:

| New package | Files |
|---|---|
| `faces` | `face_analysis`, `compare_utils` (as `similarity`), `face_clusters`, `life_stages` |
| `indexing` | `index_photos`, `index_video`, `index_errors`, `index_jobs`, `index_jobs_dto`, `file_sync`, `thumbnail_marker`, `thumbnail_repair` |
| `media` | `image`, `photo_dates`, `write_metadata`, `exiftool_path`, `ffmpeg_path`, `platform_checks` |
| `labeling` | `image_classifier`, `clip_tokenizer/` with its vocabulary file |
| `geo` | `geo` (as `distance`), `reverse_geocode` |
| `filters` | `media_filter_params`, and the filter list and saved layout from `routes/filter_config.py` |
| `web/helpers` | `context`, `file_system`, `open_in_os`, `request_helpers` |
| Directly under `yaffo/` | `time` (as `clock`), `settings` (as `app_settings`), `safe_paths`, `job_codes` |

`time` is renamed because it shares a name with Python's own module, and `settings` so it
isn't confused with `config.py`.

Move the files whole, using the same script as the web move. `index_photos.py` also holds
exiftool, date and thumbnail code that belongs in `media`, but splitting it is a later
change, so that this one stays a pure move.

About 140 Python files import from these packages, and about 100 strings name their
modules, almost all in tests. These paths outside Python also need updating, and most
would not fail a Python test:

- `yaffo.spec`: the tokenizer's vocabulary file, without which labeling fails in the
  packaged app
- `.github/workflows/playwright.yml` and `playwright-auto-heal.yml`: cache keys that hash
  the indexing and face files. A missing path is ignored, so the cache would stop
  noticing changes to them
- `deploy/yaffo_peer/files/remote-setup.sh`: imports the tokenizer
- `yaffo_ui_tests/user_doc_automation/spec.yaml` and 3 lock files: the source files each
  guide page depends on
- `THIRD_PARTY_LICENSES.txt`, and comments in `static/` and `tests_js/`

Don't add a new `utils` or `domain`. A helper goes in the package it serves, or directly
under `yaffo/` if several packages need it.

## Import rules

Once the code is grouped, one test can enforce the directions using the import graph:

| Package | May import |
|---|---|
| Shared | Shared only |
| Tasks | Shared |
| Web, `p2p` | Shared. Work is queued through `task_refs`, never by importing a task |
| `entrypoints/` | Anything, except that `task_host.py` must not import task modules |
| Everything else | Not `entrypoints/`, apart from `yaffo/__main__.py` |

Start the test with today's violations listed as known exceptions, so no new ones appear
while the list shrinks. `utils/index_jobs.py` and `utils/thumbnail_repair.py` are on it:
both are shared code but import tasks to start them.

## Order

The work is done in six stages, one after another. Each stage is a single commit on
`feature/coreml-face-recognition`. Pieces within a stage can be built in parallel, each in
its own git worktree, and are combined before the commit.

| Stage | Pieces | In parallel? | Risk |
|---|---|---|---|
| **A. Prepare** | 1. Import rules test, with today's exceptions<br>2. New `filters` package from `filter_config`, `settings_repository`, and `STATIC_DIR`<br>3. The migration script | Yes, all 3 | Low |
| **B. Move files** | 1. Web code to `yaffo.web`<br>2. `utils` and `domain` to the named packages | No, in this order | Medium: many files, and the packaged app needs a check |
| **C. Foundations** | 1. `bootstrap.py` and the four entry points, then the watcher<br>2. Queue support for `TaskRef` and for passing every task a `TaskContext` with a `session_factory`, and the queue object in `yaffo/task_queue.py` | Yes, both | Medium |
| **D. Convert tasks** | The four task groups below | Yes, all 4 | Medium |
| **E. Finish** | 1. Move the startup code that shared code uses<br>2. Split `background_tasks` into `yaffo/automation/` and `yaffo/tasks/`<br>3. Installing and launching code to `yaffo/install/` | No, in this order | Medium |
| **F. `lib`** | 1. Shared code to `yaffo/lib/`<br>2. A test that keeps ambient globals out of it | No, in this order | Medium: about 450 Python files import shared code |

**Stage B** can't be split, because both moves rewrite import lines in many of the same
files. It contains only moves and the path changes they need, with no behavior changes.
Nothing else should be in progress while it runs.

**Stage C** keeps the existing `python -m` paths and `YAFFO_ROLE` values working. The old
way of declaring tasks also keeps working until stage D has converted them all.

The queue object moves in this stage because routes and shared code read the queue's
status through it, which `TaskRef` doesn't replace. `DEFAULT_QUEUE_REF` in
`taskq/worker.py` names it, so it changes too.

**Stage D** splits the 26 tasks into groups:

1. Indexing, importing and thumbnails
2. AI generation and the assistant
3. Faces, labels and locations
4. Duplicates, sync, automations and scheduled tasks

Each group converts its tasks completely: it uses the `TaskContext`, adds the `TaskRef`
declarations, and updates the routes and shared code that queue them. A few files, such as
`task_refs.py` and `routes/utilities/automations.py`, are shared between groups and need
small merges. The old way of declaring tasks is removed at the end of the stage, along with
the global `SessionFactory`, which nothing uses by then.

**Stage E** removes `background_tasks` and the last two import exceptions:

- `yaffo/automation/` holds the shared parts: events, schedules, dispatch, runs, and the
  script sandbox (`automation/sandbox/`). It also has `watcher_suppression`, which `sync`
  uses.
- `yaffo/tasks/` holds what only the background processes load: the watcher, the periodic
  task list and helpers. The task functions are one level down, in
  `yaffo/tasks/implementations/`. Importing that package registers every task, so the
  host must be able to import `yaffo.tasks.periodic` without loading it.
- `yaffo/install/` holds `setup`, `shortcuts`, `launcher` and `download_assets`.
  `yaffo/launcher.py` stays as a forwarder, because desktop shortcuts that people have
  already installed run `python -m yaffo.launcher`.
- `scripts.db.migrate` and the assistant's diagnostics now share
  `yaffo/db/migration_files.py`. `face_analysis` imported `download_assets` only for a
  function that nothing called, so that function is gone.

**Stage F** moves the shared packages and modules into `yaffo/lib/`, including
`task_queue.py` and `task_refs.py`, because shared code queues work through both. `lib` states a rule:
code in it loads in every process and is handed its dependencies. It is not a place for
leftovers, so everything in it still belongs to a named package or module. These stay
outside:

| Stays outside | Why |
|---|---|
| `taskq` | It contains the host and the worker, which are processes of their own. Code in `lib` does import its queueing half |
| `p2p` | It runs only in the web process |
| `bootstrap.py` | Only the entry points create engines |
| `scripts` | Migrations are loaded by file path, and `yaffo.spec` names them |
| `version.py`, `_build_info.py` | The build scripts write `_build_info.py` by path |
| `translations/`, `assistant_knowledge/`, `resources/` | Data, which build tools find by path |

`tests/yaffo/test_lib_ambient_globals.py` fails when code in `lib` uses `db.session` or a
Flask global such as `current_app`. Two modules still do, down from seven. They are
exceptions that can only shrink:

| Module | Uses |
|---|---|
| `i18n`, `distance_units` | `db.session` when no session is passed in |
| `sync/peer_client` | Whether there is a Flask app, and behaves differently if so |

Fixing those changes behavior, so it is a follow-up. The
[settings repository](#follow-up-one-repository-for-settings) covers most of the first row.

### Checks before each commit

- The full Python suite passes, along with Ruff and the import rules test. The test's list
  of exceptions only gets shorter.
- After stages B and D, the Vitest and Playwright suites pass too.
- After stages B, E and F, build the macOS app, open it, index a few photos and label one. A
  missed data path in `yaffo.spec` shows up only there.
- Development docs that name moved files are updated, and the assistant's bundle is
  rebuilt.

## Follow-up: one repository for settings

Not part of the stages, because it changes how code works. Do it after stage F.

`db/repositories/settings_repository.py` reads and writes any `ApplicationSettings` row.
Each package declares its settings as a typed `Setting` (name, default, and how to convert
the text), next to the rules for the value. Stage A adds it, with the filter layout as its
first user.

Convert the other settings to it one at a time: distance units, language, the current
theme, `app_settings`, and the routes and modules that query `ApplicationSettings`
directly. `session` is always required, which removes the optional `session` arguments that
fall back to `db.session`.

- Custom themes store one row each, so they also need a way to list rows by name prefix.
  Convert them last.
- API keys stay in the operating system's keychain.
- `save` commits, as today's save functions do. Changing that is a separate decision.

## Follow-up: other runtime dependencies

Database sessions are now passed in. This is an inventory of what the code still looks up
for itself (December 2026), found by scanning for module-level state, import-time reads,
and calls to outside services. "Test patches" counts the places where tests replace a
global because there is no parameter to pass, which is a good sign of where injection
would pay off. The counts are approximate.

### A bug this found

**A worker could stop finding faces until it restarted.** Fixed. On a first launch the web
process downloads the face model while the workers are already running. A worker that got a
photo too early remembered the failure and never looked again, until it was recycled after
100 tasks (up to 1,000 photos). It now checks for each photo. It needed someone to start
indexing before the first download finished.

`get_theme` also kept a cached copy of the theme in the web process. Every theme change
happens in that process today, so it caused no bug, but a change made in a worker would not
have shown. The cache is gone.

**Photos indexed during those first downloads missed data for good.** Fixed. They were saved
without faces, or without the metadata ExifTool reads, and videos without a poster. They
counted as indexed, so File Sync did not go back to them. The workers now start only when those downloads have ended; see
[Waiting for the first download](#waiting-for-the-first-download).

### Inject these

In priority order. Each has a [proposed interface](#proposed-interfaces) below.

| # | Dependency | Today | Becomes | Test patches |
|---|---|---|---|---|
| 1 | Face and label models | Were module globals in `faces/face_analysis.py` and `labeling/image_classifier.py` | **Done:** `FaceDetector`, `LabelModel` | 29 |
| 2 | ExifTool and ffmpeg | Were looked up on each call, with three globals that only tests set | **Done:** `ExifTool`, `Ffmpeg` | 39 |
| 3 | Secrets | `keyring` was called directly in three modules, each with its own error handling | **Done:** `SecretStore`, with `ApiKeys` on top | 23 |
| 4 | Connection to the P2P engine | `default_transport()` picks in-process or HTTP by checking for a Flask app | **Done:** `Transport` is a required argument | – |
| 5 | Demo mode | `runtime_mode` asked Flask if there was an app context, and otherwise read an environment variable. `taskq` imported it, so the queue library depended on `lib` | **Done:** `RunMode` | 4 |
| 6 | Current theme | `get_theme` read `db.session` for itself | **Done:** `get_theme(session)` | – |
| 7 | AI model clients | Were built inside the five `create_*_agent` functions, so tests replaced those whole functions | **Done:** `ModelClients` | 17 |
| 8 | Data folder | `ROOT_DIR` imported by 13 modules, each building its own paths | **Done:** `DataDir` | 5 |
| 9 | Moving files to the trash | `send2trash` called in four places | **Done:** a `trash` argument | 4 |

Item 4 also clears an entry from the exceptions in `test_lib_ambient_globals.py`. The other two
left, `i18n` and `distance_units`, go with the settings repository work.

### Inject these when already changing the code

| Dependency | Today | Suggestion |
|---|---|---|
| Database tuning | `lib/db/__init__.py` reads three `config.toml` values when it is imported, and applies them to every engine in the process | Pass them to `create_session_factory` and `create_app` |
| Place names | `reverse_geocode` calls Nominatim directly, and `web/routes/api.py` has its own copy of the client for searching | One `Geocoder` with `reverse` and `search`. It would also be the place to respect Nominatim's one request per second |
| Discovered AI models | `providers._discovered_models`, a global that is refreshed as a side effect of reading the catalog | Return the catalog and pass it to `get_model` |

### Leave these alone

| Dependency | Why |
|---|---|
| Clock (about 120 calls in 49 files) | Passing it everywhere costs more than it gives. Take `now` as a parameter only where the logic depends on it, such as schedules and expiry |
| `task_queue` object | It is the same in every process and opens nothing until used, and tests have the `queued` fixture |
| Bundled files (`BUNDLE_ROOT`, `STATIC_DIR`, `RESOURCES_DIR`) | They ship with the app and never move |
| A general `FileSystem` object | `pathlib` is already that interface, and tests use a real temporary folder. Share the [file helpers](#files) and pass paths instead |
| Loggers | Looking them up by name is how Python logging is meant to work |
| `_event_chain` in `automation/events.py` | A `ContextVar` that is set for each run on purpose |
| `db`, `babel` | Flask extensions, bound to the app by `create_app` |
| Subprocess and browser calls in `web/` and `install/` | Used by one process only |

### Proposed interfaces

The models, the tools, secrets, demo mode, the theme and the AI model clients are built.
Only the lower-priority ones are not. The rules they
share:

- **Creating one does nothing.** No file is read, no model loaded and no keychain opened
  until a method needs it. An entry point can create all of them cheaply.
- **Installed is not loaded.** `is_installed()` checks for files on disk, so any process
  can ask. Loading happens inside the first call that needs the model, and callers never
  see it.
- **A missing asset is looked for again on every call,** because downloads can finish
  while the process is running.
- **Concrete classes,** except `SecretStore`, which has more than one implementation.

#### Models

```python
# yaffo/lib/model_errors.py
class ModelUnavailable(Exception): ...
class ModelNotInstalled(ModelUnavailable): ...   # may arrive later; look again next time
class ModelLoadFailed(ModelUnavailable): ...     # the files are there but don't load

# yaffo/lib/faces/face_analysis.py
class FaceDetector:
    def __init__(self, model_dir: Path) -> None: ...
    def is_installed(self) -> bool: ...
    def detect(self, image_rgb: np.ndarray, settings: DetectionSettings) -> list[DetectedFace]: ...

# yaffo/lib/labeling/image_classifier.py
class LabelModel:
    def __init__(self, model_dir: Path) -> None: ...
    def is_installed(self) -> bool: ...
    def embed_image(self, image_rgb: np.ndarray) -> np.ndarray: ...       # (512,)
    def embed_texts(self, texts: list[str]) -> np.ndarray: ...            # (N, 512)
```

- `FaceDetector` keeps today's behavior inside: the CoreML to CPU fallback, reloading when
  the settings change, and trying a broken model only once.
- `detect` raises where `detect_faces` returns `[]`, so "no faces" and "no model" stop
  looking the same. `index_photo` and `index_video` catch `ModelUnavailable`, log it, and
  save the item without faces, as they do now.
- The CLIP tokenizer stays a cached function. It reads a bundled file that never changes.

#### ExifTool and ffmpeg

```python
# yaffo/lib/media/exiftool.py
class ExifTool:
    def __init__(self, asset_dir: Path) -> None: ...
    @property
    def path(self) -> Path | None: ...            # looked up each time; Settings shows it
    def is_installed(self) -> bool: ...
    def read(self, path: Path) -> dict | None: ...
    def read_batch(self, paths: list[Path]) -> dict[Path, dict | None]: ...
    def read_tags(self, path: Path, tags: list[str], timeout: float | None = None) -> dict: ...
    def write(self, args: list[str]) -> None: ...

# yaffo/lib/media/ffmpeg.py
class Ffmpeg:
    def __init__(self, ffmpeg_dir: Path) -> None: ...
    @property
    def path(self) -> Path | None: ...
    def is_installed(self) -> bool: ...
    def grab_frame(self, video: Path, offset_seconds: float, out_path: Path) -> bool: ...
```

- `read` and `read_batch` return `None` for a file they can't read, because indexing goes on
  without metadata. `read_tags` and `write` raise.
- `write_photo_metadata` takes an `ExifTool`, and the video functions in `index_video.py`
  take an `Ffmpeg`. A sync run gets its `ExifTool` in `RunContext`.
- These are two objects because most callers need only one.
- The assistant's diagnostics create their own from the `DataDir` they are given, as they do
  for the models. They only ask what is installed and re-read one capture date.

#### Secrets

```python
# yaffo/lib/secrets.py
class SecretUnavailable(Exception): ...

class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...   # raises SecretUnavailable
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...      # no error if it isn't there

class KeychainSecrets: ...     # the app
class FileSecrets: ...         # UI-test sandbox: a JSON file, shared between processes
class InMemorySecrets: ...     # tests
class NoSecrets: ...           # demo mode: `get` returns None, `set` and `delete` raise

def secret_store(environ: Mapping[str, str]) -> SecretStore: ...   # the app's, or the sandbox's

# yaffo/lib/site_agents/api_keys.py
class ApiKeys:
    def __init__(self, secrets: SecretStore, environ: Mapping[str, str]) -> None: ...
    def get(self, provider_id: str) -> str | None: ...     # environment first, then the store
    def set(self, provider_id: str, key: str) -> None: ...
    def clear(self, provider_id: str) -> None: ...
    def source(self, provider_id: str) -> str | None: ...  # "environment" or "keychain"; Settings shows it
```

- **Names must not change.** Existing keychain entries use the service `yaffo` with the
  provider's `keychain_key`, a connection's `secret_ref`, or `p2p_device_key:<data dir>`.
  A changed name would sign users out and give the device a new identity.
- **Only `ApiKeys` caches,** for five minutes as today, to limit keychain prompts. The
  store itself must not: one process can refresh an OAuth token that another then needs.
- `ApiKeys.get` treats `SecretUnavailable` as no key, as today. Sync lets it through, so
  a run can report the problem. Sync also keeps its JSON encoding, on top of the store.
- Saving a key also clears that provider's model list in the database. The settings route
  does that, because it has the session.
- A custom sync service's preset holds the *name* of the user's OAuth app secret.
  `ProviderPreset.app_credentials(store)` reads it, so loading an adapter needs no store.
- `p2p/identity.py` keeps its key in the store through `StoredIdentity`, unless
  `YAFFO_P2P_KEY_FILE` names a file (a bare PEM with strict permissions) or the sandbox asks
  for one in memory. If the store can't be read, sharing stays off. Before, a new key was
  made, which could have replaced the device's identity and unpaired its peers.
- The Python tests run with an empty keychain, set in `tests/yaffo/conftest.py`, so a test
  that builds the whole app can't ask for this machine's keys.

#### Connection to the P2P engine

```python
# yaffo/lib/sync/peer_client.py: Transport, http_transport and in_process_transport exist
class PeerClient:
    def __init__(self, transport: Transport) -> None: ...      # no default
```

**Done.** The web process always uses `in_process_transport(app)`, and workers always use
`http_transport(data_dir)`. If the engine is off, the internal API itself says so.

Loading an adapter still takes no arguments. Whoever loaded one calls
`handler.connect(transport)` before using it: a sync run, a preview, or the page that lists
the choices. Only `PeerSource` does anything with it.

#### Demo mode

```python
# yaffo/lib/run_mode.py
@dataclass(frozen=True)
class RunMode:
    demo: bool
    def reject(self, operation: str) -> None: ...              # raises in demo mode

# yaffo/taskq/core.py
class TaskQueue:
    before_enqueue: Callable[[], None] | None = None           # create_app sets it in demo mode
```

About 30 places check it, including `p2p_repository`, the assistant's settings and file
browsing. They back up the route rules in `web/demo.py`:

- `NoSecrets`, with no environment, replaces the API key checks.
- `before_enqueue` replaces the check in `taskq`.
- The rest take a `RunMode` argument. It has no default, so a caller can't forget it. Routes
  get it from `web_services().run_mode`, and the P2P engine is given it when it starts.
- `create_app` refuses to start if the services and the `DEMO_MODE` setting disagree.

The demo runs only the web process, so the host, workers and watcher no longer check for it.

#### Current theme

```python
# yaffo/lib/themes.py
def get_theme(session: Session) -> str: ...
def set_theme(theme: str, session: Session) -> None: ...
```

#### AI model clients

```python
# yaffo/lib/site_agents/model_clients/factory.py
@dataclass(frozen=True)
class AgentLimits:                                             # from config.toml [ai]
    max_iterations: int = 25
    max_output_tokens: int = 64_000

class ModelClients:
    def __init__(self, limits: AgentLimits, log_dir: Path) -> None: ...
    def create(
        self, *, model: str, api_key: str, system_prompt: str, providers: list[ToolProvider],
        log_feature: str, conversation_log_dir: Path | None = None,
    ) -> ModelClient: ...
```

- The five `create_*_agent` functions take a `ModelClients`. A test passes
  `ScriptedModelClients` from `tests/yaffo/fakes.py`, and the real agent, prompt and tools run.
- The key stays an argument. The caller has already read it, to report a missing key.
- The Anthropic and OpenAI clients share their setup, timing and logging in
  `BaseModelClient`. Their cost calculations differ (one counts cached tokens
  separately, the other includes them), so each keeps its own.

#### Files

**Done.** Before this, "write a temporary file, then rename it" was written six times, and
the careful helpers for the user's photos were in `sync/files.py`, where only sync, sharing
and hashing used them.

```python
# yaffo/lib/files.py: plain functions, nothing to inject
def write_atomic(path: Path, data: bytes | str, mode: int | None = None) -> None: ...
def temp_path(folder: Path, tag: str | None = None) -> Path: ...
def numbered_name(name: str, n: int) -> str: ...
def place_copy(
    source: Path, folder: Path, name: str,
    mtime: float | None = None, temp_tag: str | None = None,
) -> Path: ...
def move_into_place(temp: Path, folder: Path, name: str) -> Path: ...
def replace_file(source: Path, destination: Path, temp_tag: str | None = None) -> None: ...
def move_file(source: Path, folder: Path, name: str) -> Path: ...     # never overwrites
```

- What is specific to sync, such as cleaning up after a crashed run, stays in
  `sync/files.py`.
- `p2p/identity` keeps its own version, which also refuses links and sets permissions
  before writing.
- `move_into_place` only renames, so it works within one drive. `move_file` also works
  across drives: it copies, puts the copy in place, and then deletes the source.
- Remove Duplicates and the automation functions that rename or move files use `move_file`.
  Automations used `Path.rename`, which on macOS and Linux silently replaces a file that has
  the same name: moving a photo into a folder that already had an `IMG_1.jpg` destroyed that
  one. The moved file is now named `IMG_1 (2).jpg`.

Moving to the trash is the exception that is injected, as `trash: Callable[[Path], None]`,
so a test can't put a real file in the Trash. `move_to_trash` is in `yaffo/lib/trash.py`,
apart from `files.py`, because `config.py` imports `files.py` in every process.

#### Data folder

```python
# yaffo/lib/data_dir.py
@dataclass(frozen=True)
class DataDir:
    root: Path
    assets: Path                              # YAFFO_ASSET_DIR, or the same as root

    @property
    def database(self) -> Path: ...           # also queue_database, config_file, backups,
                                              # web_log, background_log, watcher_log,
                                              # model_logs, assistant_logs, models, ffmpeg
    def status_file(self, role: str) -> Path: ...
```

**Done.** Each name is written once. Before, `model_logs` appeared in the code that writes
it, in diagnostics and in the uninstaller, and nothing kept them the same. The uninstaller had
already fallen behind: until December 2026 it left `assistant_model_logs`, which holds the
assistant's conversations.

`common.DATA_DIR` is this install's. The entry points pass it on, and tasks and routes get it
from their services. Only what is needed while modules are being imported still reads it
directly: `config.toml`, the log file names and the queue's file. Most other modules take the
path they need; diagnostics, setup, migrations and the downloads use several, so they take
the whole object.

#### Lower priority

```python
class Geocoder:                                                # yaffo/lib/geo/geocoder.py
    def reverse(self, lat: float, lon: float) -> str | None: ...       # raises GeocoderRateLimited
    def search(self, query: str, limit: int = 5) -> list[Place]: ...

@dataclass(frozen=True)
class DatabaseTuning:                                          # from config.toml [database]
    synchronous: str = "NORMAL"
    busy_timeout_ms: int = 30_000
    slow_query_ms: int = 0

class ModelCatalog:                                            # returned by `cached_models(session)`
    def get(self, model_id: str) -> Model | None: ...
    def all(self) -> list[Model]: ...
```

`Geocoder` keeps to one request per second within a process, which replaces the
automation's own throttle.

### How each process gets them

| | Web | Worker | Host | Watcher |
|---|---|---|---|---|
| `FaceDetector`, `LabelModel` | `is_installed()` only | Yes | – | – |
| `ExifTool`, `Ffmpeg` | `is_installed()` and `path` | Yes | – | – |
| `SecretStore`, `ApiKeys` | Yes | Yes | – | – |
| `Transport` | In-process | HTTP | – | – |
| `RunMode` | Yes | – | – | – |
| `ModelClients` | – | Yes | – | – |
| `DataDir` | Yes | Yes | Yes | Yes |
| `trash` | Yes | Yes | – | – |

Demo mode runs only the web process, so the others don't need a `RunMode`.

**Tasks.** `TaskContext` becomes generic, so `taskq` can carry the services without
importing Yaffo code, and tasks still get them typed:

```python
# yaffo/taskq/core.py
@dataclass(frozen=True)
class TaskContext(Generic[S]):
    id: str
    session_factory: Callable[[], Session]
    services: S

# yaffo/tasks/services.py: here so that tasks can name the type without importing entrypoints
@dataclass(frozen=True)
class WorkerServices:
    data_dir: DataDir
    faces: FaceDetector
    labels: LabelModel
    exiftool: ExifTool
    ffmpeg: Ffmpeg
    model_clients: ModelClients
    api_keys: ApiKeys
    secrets: SecretStore
    peer_transport: Transport
    trash: Trash                              # Callable[[Path], None]

@task_queue.implements(INDEX_PHOTO)
def index_photo_task(job_id: str, file_paths: list[str], *, task: TaskContext[WorkerServices]) -> None:
    exif = task.services.exiftool.read_batch([Path(path) for path in file_paths])
    ...
    index_photo(path, thumbnail_dir, task.services.faces, detection, exif[path])
```

The worker's `build()` creates `WorkerServices`, inside the child process, so nothing has
to be pickled. A task takes what it needs and passes that on. It never passes
`task.services` further down, as with the [other conventions](#conventions).

**Routes.** `create_app` takes a `WebServices` dataclass and keeps it in `app.extensions`.
Routes read it through one helper in `yaffo/web/`, and pass plain arguments to `lib`.

**Tests** pass a small fake, for example a detector that returns fixed faces. Immediate
mode gets its services the same way as its session factory today.

### Waiting for the first download

**Done,** in `yaffo/entrypoints/web.py`. The web process runs the downloads, so it is the one that knows if a download is still
going or has failed. On a launch where `FaceDetector`, `ExifTool` or `Ffmpeg` isn't installed, it
starts the host only when those downloads have ended, whether they worked or not. Work
queued before then runs once the host starts. The other launches don't wait.

If a download failed, the host starts anyway and items are indexed without faces,
metadata or video posters, with a warning in the log. A download that receives nothing for 60
seconds fails, so a stalled connection can't hold up the host forever.

### Suggested order

1. **Done.** `FaceDetector` and `LabelModel`, with `task.services` to carry them. Routes
   get theirs from `web_services()` in `yaffo/web/services.py`. Both objects also have a
   `path`, which the Settings page shows.
2. **Done.** `ExifTool` and `Ffmpeg`, in `task.services` and `web_services()`.
3. **Done.** Waiting for the first download, which uses `is_installed()` from the face model and both tools.
4. **Done.** `get_theme(session)`, `ModelClients`, `SecretStore` with `ApiKeys`, and `RunMode`.
5. **Done.** The peer transport.
6. **Done.** `lib/files.py` and `trash`, then `DataDir`.
7. The lower-priority ones, when their code is being changed anyway.

## Decisions

- **Every task receives a `TaskContext`.** Uniform is simpler than opt-in, even though it
  changes more signatures.
- **`p2p` stays in the web process.** It does not get a process of its own.
- **The web process imports the minimum it needs.** It queues tasks through declarations
  and never loads their code.

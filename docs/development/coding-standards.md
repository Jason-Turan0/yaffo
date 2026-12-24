# Coding Standards

These standards apply to Python, Jinja, CSS, JavaScript, DTOs, and browser
interaction patterns in Yaffo.

## General Code

- Do not use code comments to describe what you changed. Use comments only for
  complicated or unconventional code.
- Use type hints for generated Python code.
- The target platforms are Windows and macOS. Use `pathlib.Path` and other
  server-side path abstractions instead of OS-specific string manipulation.
- Developer and build automation scripts belong in `/scripts`.
- `yaffo/scripts/` is reserved for runtime scripts packaged with the
  application.
- Place imports at the top of the file. Do not use local imports inside
  functions or methods unless there is a compelling circular-import or startup
  boundary reason. Ruff enforces this (`PLC0415`): an intentional one needs
  `# noqa: PLC0415` and a comment above it that says why.

## DRY and Template Organization

Do not duplicate CSS styles across templates. Use centralized stylesheets or
shared style blocks.

Use Jinja template inheritance for shared page structure and create reusable
template fragments for repeated UI.

Preferred locations:

- `templates/components/` for small reusable UI elements.
- `templates/macros/` for reusable Jinja macros with logic.

Extract a component when:

- the same HTML/CSS pattern appears in two or more templates;
- a UI element has consistent behavior across multiple pages;
- a complex structure benefits from parameterization.

Common reusable component candidates:

- form fields;
- card layouts;
- modals;
- navigation;
- alert and notification patterns.

## Reuse Guidelines

- Put shared Python logic in the package it serves, such as `yaffo/lib/faces` or
  `yaffo/lib/indexing`. Don't add a general `utils` package.
- `yaffo/lib/` is for code that loads in every process: the web app, the workers and
  the watcher. Code that only one of them uses goes in `yaffo/web/`, `yaffo/tasks/` or
  `yaffo/p2p/`. `tests/yaffo/test_import_rules.py` checks the direction of imports.
- Use custom route decorators for common route behavior when that pattern is
  already present or clearly reduces repetition.
- Put reusable database queries in repositories or query helpers rather than
  scattering ad hoc route queries.
- Use JavaScript modules and avoid inline scripts for repeated client behavior.

## Dependency Injection (Refactor Goal)

This is a direction, not a description of the code today. Follow it in new code, and
move existing code toward it when you are already changing it.

The same Python code runs in several processes. Each has its own composition root: the
one place that creates the process's dependencies and hands them to the rest of the
code. There are four:

| Process | Composition root | Database sessions |
|---|---|---|
| Web app | `yaffo/entrypoints/web.py`, which calls `create_app()` in `yaffo/web/app.py` | Flask-SQLAlchemy `db.session`; needs an app context |
| Task queue host | `yaffo/entrypoints/task_host.py` | Its own session factory, used only when a task fails; must never import task modules |
| Task worker (several, started by the host) | `yaffo/entrypoints/task_worker.py` | Its own session factory, given to tasks as `task.session_factory`; no app context. Also creates `task.services` |
| File watcher | `yaffo/entrypoints/watcher.py` | Its own session factory; no app context |

The Starlark sandbox (`yaffo/starlark_worker.py`) is a fifth process, but it
deliberately imports no app code and receives everything over its pipe. Keep it that
way.

Each root creates its engine and session factory with `yaffo/bootstrap.py` and passes
them on. Tasks get theirs from the worker, as `task.session_factory`. The
[refactoring proposal](dependency-injection-refactor.md) explains the design.

Shared code that reaches for `db.session`, `current_app`, or another ambient global
therefore works in one runtime and fails in the other.

Rules:

- Shared code (everything in `yaffo/lib/`) takes what it needs as parameters: a `Session`, a settings object, or a client.
  It does not look them up.
- Composition roots, and the edges listed above, do the wiring. Routes pass
  `db.session`; tasks and the watcher pass a session from their session factory.
- Prefer passing plain values over a session. A function that needs two settings
  takes those settings, not the means to query them.
- Use plain function and constructor parameters. Do not add a DI framework or a
  global service locator.
- Do not catch the "working outside of application context" `RuntimeError` to fall
  back to a default. That turns a wiring mistake into silently wrong behavior.
- Test shared code without an app context, so a hidden dependency on one fails.
  `tests/yaffo/test_lib_ambient_globals.py` fails when code in `yaffo/lib/` starts using
  `db.session` or a Flask global. Its list of exceptions only shrinks.

Example: face detection used to query `db.session` for its settings and swallow the
`RuntimeError`. Workers have no app context, so they always indexed with the defaults
and ignored the saved settings. Now `index_photo_task` loads the settings with its own
session and passes them down as a required argument:

```python
detection = get_current_detection_settings(task.session_factory)
index_photo(path, thumbnail_dir, detection)
```

## Logging

Every module gets its logger the same way:

```python
logger = get_logger(__name__)      # yaffo/lib/logging_config.py
```

The module doesn't choose the file. The process does, once, by calling
`configure_logging()` in its entry point:

| Process | File |
|---|---|
| Web app, setup, migrations and downloads | `yaffo.log` |
| Task host and its workers | `background_tasks.log` |
| File watcher | `watcher.log` |

Importing Yaffo opens no log file. A test or script that doesn't call
`configure_logging()` writes none, and only its warnings and errors reach the console.

## DTOs and Wire Contracts

Anything a route returns or streams that the client parses structurally is a wire
contract, not an ad hoc dictionary. This includes JSON bodies, NDJSON stream
records, and browser-facing widget payloads.

Rules:

- ORM models never cross the wire. SQLAlchemy entities are persistence shapes
  only.
- Serialize at the route boundary with a model `to_dict()` or a named DTO.
- A structurally parsed payload must have a named type or constructor, not
  scattered inline dict literals.
- Keep model-facing and browser-facing shapes distinct. Do not overload one type
  for different audiences.
- DTOs live with the layer that owns the contract, not under `routes/`.
- Use `schemas.py`, `serializers.py`, or `dto.py`; never name a DTO module
  `models`.
- When a DTO is "the model minus some columns," use drift-guard tests instead of
  restating the field list without protection.
- Standard error envelope: `{"error": "message"}` plus the HTTP status. Do not
  also send a `success` boolean.
- Standard acknowledgements: `204` or redirect.

For an example drift guard, see `tests/yaffo/site_agents/test_schemas.py`, where
`WidgetDraft` is asserted against `Widget` columns minus the persistence set.

## Global JavaScript Components

### Browser-Local Timestamps

App-generated timestamps such as job run times, pairing times, and `created_at` /
`started_at` / `completed_at` fields are stored as UTC. Do not render those as
final server-formatted text, because deployed servers may run in UTC while the
user's browser is local. Render them with the `local_datetime` macro, which emits
a server-rendered fallback plus a `data-local-datetime` UTC ISO value; global
JavaScript formats those values in the browser's timezone on initial load and
after HTMX swaps.

Camera/media capture timestamps (`MediaItem.date_taken`) are camera-local wall
clock values, not UTC instants. Keep those server-rendered with `format_date`
without browser timezone conversion.

### Notifications

The global notification component is available as `window.notification`:

```javascript
notification.success('Operation completed!');
notification.error('Name is required');
notification.failure('Could not scan the media folder');
notification.warning('Please review this');
notification.info('Just so you know');
notification.show('Message', 'success', 5000);
```

Use `failure()` when something went wrong that the user may want help with: a
scan, sync, or automation run that failed, a file that won't open, a save the
server rejected unexpectedly. It shows an error toast with the assistant's "Ask
Yaffo" button. Use `error()` for validation and other messages the user can act
on themselves ("Name is required", "Select a person first"); those get no button.

The backward-compatible `showNotification('Message', 'error')` function is also
available.

The component is included through `base.html` via:

- `static/notification.js`
- `static/notification.css`

### Confirm Dialog

Use `window.PHOTO_ORGANIZER.confirmDialog` instead of native `confirm()` or
`alert()`:

```javascript
const confirmed = await window.PHOTO_ORGANIZER.confirmDialog({
    title: 'Delete Item',
    message: 'This action cannot be undone.',
    confirmText: 'Delete',
    cancelText: 'Cancel',
    confirmClass: 'btn-danger'
});
```

The confirm dialog is promise-based, supports custom button text and classes,
supports multiline messages with `\n`, and dismisses through Cancel, backdrop
click, or Escape.

### Modals

All modals share one skeleton from `static/components/modal.css`:

```html
<div class="modal">
  <div class="modal-content">
    <div class="modal-header"></div>
    <div class="modal-body thin-scrollbar"></div>
    <div class="modal-actions"></div>
  </div>
</div>
```

Rules:

- `.modal-body` is the only scroll region.
- Do not add ad hoc scroll wrappers.
- Do not restyle modal titles inside a modal.
- Form modals use `render_modal()` from `components/modal.html`.
- Info/help modals use `render_info_modal()` from `components/info_modal.html`.
- Confirmations use the global confirm dialog.
- Default width is 500px; use `size_class="modal-lg"` for 720px content-heavy
  modals.
- Subheadings inside modal bodies use `<h3 class="modal-section-title">`, never
  bare `h3`.
- Modal macros accept unique ids and derive element ids from them.
- Wire modal behavior with
  `window.PHOTO_ORGANIZER.COMPONENTS.modal.init(id)`.

### APP_CONFIG

`APP_CONFIG` exposes Flask routes to JavaScript:

```javascript
APP_CONFIG.urls.api_faces_update;

const url = APP_CONFIG.buildUrl('person_update', { person_id: 123 });
```

Use `APP_CONFIG.buildUrl()` for parameterized routes instead of hardcoding URLs
in JavaScript. Blueprint endpoints appear with the dot replaced by an underscore:
`api.faces_update` is `APP_CONFIG.urls.api_faces_update`.

## Web Routes and the API

Every request passes an app-wide check (`yaffo/web/security.py`): the `Host` must be a
loopback name or one listed in `web.allowed_hosts` / `YAFFO_WEB_ALLOWED_HOSTS`, and
a POST, PUT, PATCH, or DELETE sent by another site's page (`Sec-Fetch-Site:
cross-site`/`same-site`, or a mismatched `Origin`) is refused. Routes don't need
their own cross-site protection; see
[Web Routes and Request Security](web-routes-and-request-security.md).

Never accept a filesystem path from the browser for something that acts on the
computer (opening, revealing, deleting). Name the file by id and look the path up
on the server, as `POST /api/openings` does.

### What goes in `/api/`

The `api` blueprint (`yaffo/web/routes/api.py`) holds a resource only if both are true:

- **More than one page uses it.** A JavaScript module counts once for each page
  that loads it.
- **It's independent of any page's UI.** It's library data (photos, faces, tags,
  places) and returns plain data, not markup or a shape built for one page.

Everything else is a page route under the page's own prefix (`/assistant/…`,
`/settings/…`, `/faces/…`), named `<area>_<thing>`, using whatever method and body
is simplest for that page.

### API conventions

- **Paths name resources.** Plural collections (`/api/faces`), members by id
  (`/api/media/41`), sub-resources nested (`/api/tags/<name>/values`). No verbs.
- **The method says what happens.** `GET` reads; `POST` to a collection creates
  (`201`, or `202` when the work happens after the response); `PUT` replaces;
  `PATCH` changes the given fields; `DELETE` removes (`204`, also when already
  gone).
- **Actions become state or new resources.** Favoriting sets a photo's
  `favorite`; assigning sets faces' `person_id`; opening a file creates an
  opening. Send the wanted state, never a toggle.
- **Batches are a PATCH of the collection** with the member ids:
  `{"ids": [12, 13], "person_id": 7}`.
- **JSON in and out.** A body that isn't `application/json` gets `415`.
- **One error shape:** `{"error": "<translated message>", "code": "<stable
  code>"}` with `400`, `404`, `409`, or `415`.
- **No version in the path**, and endpoints are named `api.<resource>_<role>`.

## HTMX vs JavaScript Modules

Use HTMX when the server owns the state and the browser only re-renders what the
server sends. Good cases include:

- progress polling;
- pagination and list navigation;
- simple toggle/delete fragments.

Use a namespaced JavaScript module when the interaction has meaningful
in-progress client state. Good cases include:

- editable lists;
- multi-step wizards;
- drag and drop;
- maps;
- live widgets;
- canvas or other rich tools.

HTMX swaps replace DOM nodes, so they discard focus, scroll, in-flight input, and
listeners attached to swapped content. That is fine for server-owned fragments
and costly for client-owned interactions.

Avoid simulating client state through `hx-vals` round trips or route `action`
discriminators. That shape is usually a sign the interaction belongs in a
JavaScript module.

### Self-Polling Fragment Pattern

`yaffo/web/templates/fragments/job_status_fragment.html` is the reference shape. A
self-polling fragment renders its own polling attributes only while it is not
finished:

```html
<div class="job-card" id="job-{{ job.id }}"
     {% if not is_finished %}
     hx-get="{{ url_for('job_fragment', job_id=job.id) }}"
     hx-trigger="every 5s"
     hx-swap="outerHTML"
     {% endif %}>
    <div class="progress-bar" style="width: {{ progress }}%"></div>
    <div class="progress-text">{{ "%.2f"|format(progress) }}%</div>
    {% if show_cancel %}
    <button class="btn btn-danger btn-sm"
            hx-post="{{ url_for('job_cancel', job_id=job.id) }}"
            hx-target="#job-{{ job.id }}" hx-swap="outerHTML">Cancel</button>
    {% endif %}
</div>
```

Guidelines:

- Return a whole fragment, not a partial.
- Use `hx-target` plus `hx-swap="outerHTML"` when replacing the target.
- Self-terminate polling by omitting polling attributes once work is done.
- Keep fragments with both polling and actions small, and make actions
  idempotent.
- Do not use inline JavaScript in templates. `hx-vals='js:...'` counts as inline
  JavaScript.
- Keep styling in CSS files.

## Passing Template Variables to JavaScript

Use namespaced modules with initialization functions. Template data is passed as
arguments, and module state stays inside the initializer closure.

Template:

```html
{% block scripts %}
<script src="{{ url_for('static', filename='utilities/index_photos.js') }}"></script>
<script>
window.PHOTO_ORGANIZER.initIndexPhotos(
    {{ unindexed_photos | tojson }},
    {{ orphaned_photos | tojson }},
    window.APP_CONFIG
);
</script>
{% endblock %}
```

Module:

```javascript
window.PHOTO_ORGANIZER = window.PHOTO_ORGANIZER || {};

window.PHOTO_ORGANIZER.initIndexPhotos = (unindexedPhotos, orphanedPhotos, config) => {
    const startSync = async () => {
        const syncButton = document.getElementById('sync-button');
        const url = config.buildUrl('sync_photos');
    };

    const syncButton = document.getElementById('sync-button');
    if (syncButton) {
        syncButton.addEventListener('click', startSync);
    }

    return { startSync };
};
```

Rules:

- Use the `window.PHOTO_ORGANIZER` namespace for modules.
- Initializers accept data as parameters.
- Pass `window.APP_CONFIG` as the last parameter.
- Use closures for private functions and data.
- Return public methods only when tests or another module need them.
- Use arrow functions unless nearby code uses another established style.

Avoid:

- inline `onclick` attributes with JSON data;
- separate global variables such as `window.pageData`;
- data attributes for complex objects;
- global standalone functions;
- hardcoded API URLs when `APP_CONFIG` can build the route;
- native `alert()` and `confirm()`.

"""Entry point for `python -m yaffo` and the packaged (PyInstaller) app.

One frozen binary plays every role, selected by the YAFFO_ROLE env var, because a
PyInstaller app's `sys.executable` is the app itself and its bootloader ignores
`-m`/`-c` — so a child process is started by re-executing this same entry with a
role set, not by invoking a module path:

- (unset) "web": serve the Flask app and supervise the host + watcher children.
- "host":    run the task-queue host (which itself spawns workers via multiprocessing).
- "watcher": run the filesystem watcher.
- "starlark": run the sandbox that evaluates automation scripts.

Each role but the sandbox, which imports no app code, has its own module in
`yaffo/entrypoints/`, imported only when picked so that a process loads just its own code.

`multiprocessing.freeze_support()` must run first: in a spawned task worker the
bootloader/freeze_support intercept startup and run the worker, never reaching main().
"""
from __future__ import annotations

import multiprocessing
import os


def main() -> None:
    role = os.environ.get("YAFFO_ROLE", "web")
    # Imported here on purpose: each process loads only its own code.
    if role == "starlark":
        from yaffo.starlark_worker import main as run  # noqa: PLC0415
    elif role == "host":
        from yaffo.entrypoints.task_host import main as run  # noqa: PLC0415
    elif role == "watcher":
        from yaffo.entrypoints.watcher import main as run  # noqa: PLC0415
    else:
        from yaffo.entrypoints.web import main as run  # noqa: PLC0415
    run()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()

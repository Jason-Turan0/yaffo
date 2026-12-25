"""Entry point of the web process: serve the Flask app via waitress (a production WSGI
server, not the Flask dev server), run migrations, and supervise the host + watcher
children."""
from __future__ import annotations

import atexit
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass

from flask import Flask
from PIL import Image
from waitress import serve

from yaffo.lib.common import DATA_DIR, RESOURCES_DIR
from yaffo.lib.config import get as get_config
from yaffo.lib.config import get_int as get_config_int
from yaffo.lib.data_dir import DataDir
from yaffo.install.download_assets import (
    download_search_model,
    download_exiftool,
    download_ffmpeg,
    download_insightface,
)
from yaffo.lib.logging_config import WEB_LOG_FILE, configure_logging, get_logger
from yaffo.lib.run_mode import RunMode, demo_requested
from yaffo.p2p.service import start_p2p_service
from yaffo.scripts.db.migrate import run_migrations
from yaffo.web.app import create_app
from yaffo.web.services import WebServices, build_web_services

HOST = os.environ.get("YAFFO_WEB_HOST") or str(get_config("web", "host", "127.0.0.1"))


def _web_port() -> int:
    """config.toml [web] port, overridable via YAFFO_WEB_PORT — the override
    exists so a second instance (p2p pairing tests) can run beside the first
    without editing its config."""
    try:
        return int(os.environ["YAFFO_WEB_PORT"])
    except (KeyError, ValueError):
        return get_config_int("web", "port", 5001)


def _web_threads() -> int:
    default = 4 if demo_requested(os.environ) else 8
    try:
        value = int(os.environ["YAFFO_WEB_THREADS"])
    except (KeyError, ValueError):
        if demo_requested(os.environ):
            return default
        return get_config_int("web", "threads", default)
    return value if value >= 1 else default


PORT = _web_port()
WEB_THREADS = _web_threads()

logger = get_logger(__name__)

# The downloads that indexing needs, by their name in `_start_asset_downloads`.
EXIFTOOL = "exiftool"
FACE_MODEL = "insightface"
FFMPEG = "ffmpeg"


def _bind_listen_socket() -> socket.socket | None:
    """Bind the web port before anything else, as the single-instance guard.

    A second launch (shortcut clicked while Yaffo is running) must not migrate the
    database or start a second task host + watcher. Owning the port is the lock: if
    the bind fails, another instance has it, and None is returned. Listening right
    away means a browser opened during a slow startup queues in the backlog and is
    answered once waitress starts, instead of being refused.
    """
    family, socktype, proto, _, sockaddr = socket.getaddrinfo(HOST, PORT, type=socket.SOCK_STREAM)[0]
    sock = socket.socket(family, socktype, proto)
    if sys.platform == "win32":
        # Windows SO_REUSEADDR would let a second process bind the same port.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        # POSIX SO_REUSEADDR only allows rebinding past TIME_WAIT after a restart.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(sockaddr)
        sock.listen(1024)
    except OSError:
        sock.close()
        return None
    return sock


def _start_asset_downloads(data_dir: DataDir) -> dict[str, threading.Thread]:
    """Download or update each asset in the background. Returns the threads by asset name;
    each one ends whether its download worked or not."""
    def run(name: str, fn: Callable[[DataDir], None]) -> None:
        try:
            fn(data_dir)
        except Exception:
            logger.exception("failed to download %s asset package", name)

    threads = {}
    for name, fn in (
        (EXIFTOOL, download_exiftool),
        (FACE_MODEL, download_insightface),
        ("search model", download_search_model),
        (FFMPEG, download_ffmpeg),
    ):
        threads[name] = threading.Thread(target=run, args=(name, fn), daemon=True, name=f"download-{name}")
        threads[name].start()
    return threads


def _missing_for_indexing(services: WebServices) -> list[str]:
    """The downloads that indexing needs and that aren't installed: the first launch, or an
    earlier download that failed. A photo or video indexed without them is saved without its
    metadata, faces or poster, and File Sync doesn't go back to it."""
    installed = {
        EXIFTOOL: services.exiftool.is_installed(),
        FACE_MODEL: services.faces.is_installed(),
        FFMPEG: services.ffmpeg.is_installed(),
    }
    return [name for name, ok in installed.items() if not ok]


def _child_cmd() -> list[str]:
    """Command to re-launch `yaffo/__main__.py` for a child role. Frozen: just the app
    binary (args ignored; role travels via env). Dev: `python -m yaffo`."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "yaffo"]


class BackgroundProcesses:
    """The host and watcher child processes. The host may start late, from another thread,
    so stopping also keeps a child that hasn't started yet from starting."""

    def __init__(self) -> None:
        self._procs: list[subprocess.Popen] = []
        self._stopped = False
        self._lock = threading.Lock()

    def start(self, role: str) -> None:
        with self._lock:
            if self._stopped:
                return
            try:
                self._procs.append(subprocess.Popen(_child_cmd(), env={**os.environ, "YAFFO_ROLE": role}))
                logger.info(f"started {role}")
            except Exception:
                logger.exception(f"failed to start {role}")

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            for proc in self._procs:
                if proc.poll() is None:
                    proc.terminate()


def _start_background(services: WebServices, wait_for: list[threading.Thread]) -> BackgroundProcesses:
    """Start the watcher now, and the host once the `wait_for` downloads have ended. Work
    queued before then runs when the host starts."""
    background = BackgroundProcesses()
    background.start("watcher")
    if not wait_for:
        background.start("host")
        return background

    def start_host() -> None:
        for thread in wait_for:
            thread.join()
        if missing := _missing_for_indexing(services):
            logger.warning(f"starting the host without {', '.join(missing)}, which couldn't be downloaded")
        background.start("host")

    logger.info(f"the host will start after {', '.join(thread.name for thread in wait_for)}")
    threading.Thread(target=start_host, daemon=True, name="start-host").start()
    return background


def _create_tray_icon(background: BackgroundProcesses, url: str):
    """Create a cross-platform system tray icon. The icon run loop is started later,
    after the web server is listening in a background thread."""
    # Imported here on purpose: it fails where there is no display; the caller then serves
    # without a tray icon.
    import pystray  # noqa: PLC0415

    icon_path = RESOURCES_DIR / "branding" / "menubar.png"
    image = (
        Image.open(icon_path).convert("RGBA")
        if icon_path.exists()
        else Image.new("RGBA", (44, 44), (0, 0, 0, 0))
    )

    def open_yaffo(icon, item) -> None:
        webbrowser.open(url)

    def quit_yaffo(icon, item) -> None:
        background.stop()
        icon.stop()

    return pystray.Icon(
        "yaffo",
        image,
        "Yaffo",
        menu=pystray.Menu(
            pystray.MenuItem("Open Yaffo", open_yaffo, default=True),
            pystray.MenuItem("Quit Yaffo", quit_yaffo),
        ),
    )


@dataclass(frozen=True)
class WebDeps:
    app: Flask
    services: WebServices


def build(data_dir: DataDir, startup_error: Exception | None = None) -> WebDeps:
    """The Flask app, which creates its own engine and per-request sessions
    (`db.session`)."""
    services = build_web_services(data_dir, RunMode(demo=demo_requested(os.environ)))
    return WebDeps(app=create_app(data_dir.database, startup_error=startup_error, services=services),
                   services=services)


def flask_app() -> Flask:
    """For `flask run` (FLASK_APP), which development and the UI tests use instead of
    `main`."""
    configure_logging(WEB_LOG_FILE)
    return build(DATA_DIR).app


def main() -> None:
    configure_logging(WEB_LOG_FILE)
    url = f"http://{HOST}:{PORT}"
    sock = _bind_listen_socket()
    if sock is None:
        logger.info(f"{HOST}:{PORT} is already in use; assuming Yaffo is running and opening {url}")
        if not demo_requested(os.environ):
            webbrowser.open(url)
        return

    # A failed migration used to kill the process with a traceback and no UI at all.
    # Serve the error screen instead — and start nothing else: background workers and
    # p2p would only pile more failures onto a database whose shape we can't trust.
    try:
        run_migrations(DATA_DIR)
        startup_error = None
    except Exception as error:  # noqa: BLE001 - reported to the user as a page, not a crash
        logger.exception("database migrations failed; starting in recovery mode")
        startup_error = error

    if startup_error is not None:
        app = build(DATA_DIR, startup_error).app
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
        logger.error(f"serving the database error page at {url}")
        serve(app, sockets=[sock], threads=WEB_THREADS)
        return

    deps = build(DATA_DIR)
    app = deps.app
    start_p2p_service(app, deps.services.secrets, deps.services.run_mode, DATA_DIR.root)

    if app.config["DEMO_MODE"]:
        logger.info(f"serving Yaffo demo at {url} without task host, watcher, or asset downloads")
        serve(app, sockets=[sock], threads=WEB_THREADS)
        return

    missing = _missing_for_indexing(deps.services)  # before the downloads change the answer
    downloads = _start_asset_downloads(DATA_DIR)
    background = _start_background(deps.services, [downloads[name] for name in missing])
    atexit.register(background.stop)
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    try:
        tray_icon = _create_tray_icon(background, url)
    except Exception:
        logger.info(f"serving Yaffo at {url} (no system tray)")
        serve(app, sockets=[sock], threads=WEB_THREADS)
        return

    logger.info(f"serving Yaffo at {url} (system tray)")
    threading.Thread(
        target=serve, args=(app,),
        kwargs={"sockets": [sock], "threads": WEB_THREADS},
        daemon=True,
    ).start()
    tray_icon.run()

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
from dataclasses import dataclass
from pathlib import Path

from flask import Flask
from PIL import Image
from waitress import serve

from yaffo.lib.common import DB_PATH, RESOURCES_DIR
from yaffo.lib.config import get as get_config
from yaffo.lib.config import get_int as get_config_int
from yaffo.install.download_assets import (
    download_clip,
    download_exiftool,
    download_ffmpeg,
    download_insightface,
)
from yaffo.lib.logging_config import get_logger
from yaffo.p2p.service import start_p2p_service
from yaffo.scripts.db.migrate import run_migrations
from yaffo.web.app import create_app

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
    default = 4 if os.environ.get("YAFFO_DEMO_MODE") == "1" else 8
    try:
        value = int(os.environ["YAFFO_WEB_THREADS"])
    except (KeyError, ValueError):
        if os.environ.get("YAFFO_DEMO_MODE") == "1":
            return default
        return get_config_int("web", "threads", default)
    return value if value >= 1 else default


PORT = _web_port()
WEB_THREADS = _web_threads()

logger = get_logger(__name__, "webapp")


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


def _start_asset_downloads() -> None:
    def run(name: str, fn) -> None:
        try:
            fn()
        except Exception:
            logger.exception("failed to download %s asset package", name)

    for name, fn in (
        ("exiftool", download_exiftool),
        ("insightface", download_insightface),
        ("clip", download_clip),
        ("ffmpeg", download_ffmpeg),
    ):
        threading.Thread(target=run, args=(name, fn), daemon=True, name=f"download-{name}").start()


def _child_cmd() -> list[str]:
    """Command to re-launch `yaffo/__main__.py` for a child role. Frozen: just the app
    binary (args ignored; role travels via env). Dev: `python -m yaffo`."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "yaffo"]


def _start_background() -> list[subprocess.Popen]:
    procs: list[subprocess.Popen] = []
    for role in ("host", "watcher"):
        try:
            procs.append(subprocess.Popen(_child_cmd(), env={**os.environ, "YAFFO_ROLE": role}))
            logger.info(f"started {role}")
        except Exception:
            logger.exception(f"failed to start {role}")
    return procs


def _stop_background(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()


def _create_tray_icon(procs: list[subprocess.Popen], url: str):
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
        _stop_background(procs)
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


def build(db_path: Path, startup_error: Exception | None = None) -> WebDeps:
    """The Flask app, which creates its own engine and per-request sessions
    (`db.session`)."""
    return WebDeps(app=create_app(db_path, startup_error=startup_error))


def main() -> None:
    url = f"http://{HOST}:{PORT}"
    sock = _bind_listen_socket()
    if sock is None:
        logger.info(f"{HOST}:{PORT} is already in use; assuming Yaffo is running and opening {url}")
        if os.environ.get("YAFFO_DEMO_MODE") != "1":
            webbrowser.open(url)
        return

    # A failed migration used to kill the process with a traceback and no UI at all.
    # Serve the error screen instead — and start nothing else: background workers and
    # p2p would only pile more failures onto a database whose shape we can't trust.
    try:
        run_migrations()
        startup_error = None
    except Exception as error:  # noqa: BLE001 - reported to the user as a page, not a crash
        logger.exception("database migrations failed; starting in recovery mode")
        startup_error = error

    if startup_error is not None:
        app = build(DB_PATH, startup_error).app
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
        logger.error(f"serving the database error page at {url}")
        serve(app, sockets=[sock], threads=WEB_THREADS)
        return

    app = build(DB_PATH).app
    start_p2p_service(app)

    if app.config["DEMO_MODE"]:
        logger.info(f"serving Yaffo demo at {url} without task host, watcher, or asset downloads")
        serve(app, sockets=[sock], threads=WEB_THREADS)
        return

    _start_asset_downloads()
    procs = _start_background()
    atexit.register(_stop_background, procs)
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    try:
        tray_icon = _create_tray_icon(procs, url)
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

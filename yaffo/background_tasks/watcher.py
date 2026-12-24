import threading
import time
from pathlib import Path
from typing import NamedTuple

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver, ObservedWatch

from yaffo.background_tasks.tasks import SessionFactory
from yaffo.background_tasks.watcher_suppression import should_suppress, sweep_expired
from yaffo.common import MEDIA_EXTENSIONS
from yaffo.process_status import write_status
from yaffo.db.repositories.media_repository import move_media_item_path
from yaffo.logging_config import get_logger
from yaffo.indexing.index_jobs import enqueue_index_jobs
from yaffo.indexing.index_photos import delete_media_items_by_paths, delete_media_items_under_dir
from yaffo.db.repositories.media_dir_repository import get_media_dirs
from yaffo.app_settings import get_thumbnail_dir
from yaffo.indexing.thumbnail_marker import in_marked_thumbnail_dir

from cachetools import cached, TTLCache

logger = get_logger(__name__, 'watcher')

SETTLE_SECONDS = 10.0   # a file must be quiet this long before we touch it
POLL_INTERVAL = 5.0    # how often the flusher checks for settled files


class DirOp(NamedTuple):
    src: Path
    dest: Path | None   # None when the directory was deleted rather than moved


class FileMove(NamedTuple):
    src: Path
    dest: Path


class Drained(NamedTuple):
    adds: list[Path]
    deletes: list[Path]
    dir_ops: list[DirOp]
    file_moves: list[FileMove]


def _is_indexable(
    path: Path,
    ignored_dirs: list[Path] | None = None,
    marked_dirs: dict[Path, bool] | None = None,
) -> bool:
    if path.suffix.lower() not in MEDIA_EXTENSIONS:
        return False
    if path.name.startswith("."):
        return False
    ignored_dirs = ignored_dirs or []
    if any(ignored in path.parents for ignored in ignored_dirs):
        return False
    # Read live (no cache across events): the settings move writes the marker into
    # the new dir before moving files in, while _get_thumbnail_dir is still stale.
    return not in_marked_thumbnail_dir(path, marked_dirs)


class _DebouncedHandler(FileSystemEventHandler):
    """Records file events; a separate flusher enqueues files once they settle.

    Watchdog dispatches events on a single thread, so the handler must not block
    or do real work. It only stamps paths; draining/enqueuing happens elsewhere.
    """

    def __init__(self, ignored_dirs: list[Path] | None = None) -> None:
        self._pending_adds: dict[Path, float] = {}
        self._pending_deletes: dict[Path, float] = {}
        self._pending_dir_ops: dict[Path, tuple[Path | None, float]] = {}
        self._pending_file_moves: dict[Path, tuple[Path, float]] = {}  # dest -> (src, ts)
        self._lock = threading.Lock()
        self.ignored_dirs = ignored_dirs or []

    def _mark_add(self, raw_path: str) -> None:
        path = Path(raw_path)
        if not _is_indexable(path, self.ignored_dirs):
            return
        with self._lock:
            self._pending_deletes.pop(path, None)
            self._pending_adds[path] = time.monotonic()

    def _mark_delete(self, raw_path: str) -> None:
        path = Path(raw_path)
        if not _is_indexable(path, self.ignored_dirs):
            return
        with self._lock:
            self._pending_adds.pop(path, None)
            self._pending_deletes[path] = time.monotonic()

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._mark_add(event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._mark_add(event.src_path)

    def _mark_dir_op(self, src_path: str, dest_path: str | None) -> None:
        src = Path(src_path)
        dest = Path(dest_path) if dest_path is not None else None
        with self._lock:
            self._pending_dir_ops[src] = (dest, time.monotonic())

    def _mark_file_move(self, src_path: str, dest_path: str, ) -> None:
        """A file rename/move within the watched tree. Recorded as a (src, dest) pair
        so the flusher can update the photo in place (preserving its id/faces/tags)
        rather than deleting the old row and re-indexing the new path from scratch."""
        src, dest = Path(src_path), Path(dest_path)
        if not _is_indexable(src, self.ignored_dirs) and not _is_indexable(dest, self.ignored_dirs):
            return
        with self._lock:
            # Supersede any add/delete already queued for these exact paths.
            for path in (src, dest):
                self._pending_adds.pop(path, None)
                self._pending_deletes.pop(path, None)
            self._pending_file_moves[dest] = (src, time.monotonic())

    def on_deleted(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            self._mark_dir_op(event.src_path, None)
        else:
            self._mark_delete(event.src_path)

    def on_moved(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            self._mark_dir_op(event.src_path, event.dest_path)
        else:
            self._mark_file_move(event.src_path, event.dest_path)

    def drain_settled(self) -> Drained:
        now = time.monotonic()
        adds: list[Path] = []
        deletes: list[Path] = []
        dir_ops: list[DirOp] = []
        file_moves: list[FileMove] = []
        with self._lock:
            for path, last_seen in list(self._pending_adds.items()):
                if now - last_seen < SETTLE_SECONDS:
                    continue
                del self._pending_adds[path]
                if path.exists():
                    adds.append(path)
            for path, last_seen in list(self._pending_deletes.items()):
                if now - last_seen < SETTLE_SECONDS:
                    continue
                del self._pending_deletes[path]
                if not path.exists():
                    deletes.append(path)
            for src, (dest, last_seen) in list(self._pending_dir_ops.items()):
                if now - last_seen < SETTLE_SECONDS:
                    continue
                del self._pending_dir_ops[src]
                dir_ops.append(DirOp(src=src, dest=dest))
            for dest, (src, last_seen) in list(self._pending_file_moves.items()):
                if now - last_seen < SETTLE_SECONDS:
                    continue
                del self._pending_file_moves[dest]
                file_moves.append(FileMove(src=src, dest=dest))
        return Drained(adds=adds, deletes=deletes, dir_ops=dir_ops, file_moves=file_moves)


def _enqueue(paths: list[Path]) -> None:
    session = SessionFactory()
    try:
        enqueue_index_jobs(session, [str(p) for p in paths])
    finally:
        session.close()
        SessionFactory.remove()


def _filter_self_writes(adds: list[Path]) -> list[Path]:
    """Drop paths yaffo itself just wrote (loop guard, Mechanism 2): a matching
    self-write is consumed and the path skipped, so the watcher doesn't re-index its
    own metadata/content write and loop back through `photo_indexed`. A path with no
    recorded self-write (a real external add/edit) passes through unchanged."""
    return [p for p in adds if not should_suppress(p)]


def _remove(paths: list[Path]) -> None:
    session = SessionFactory()
    try:
        count = delete_media_items_by_paths(session, [str(p) for p in paths])
        if count:
            logger.info(f"Removed {count} deleted photo(s) from the index")
    finally:
        session.close()
        SessionFactory.remove()


def _remove_dir(directory: Path) -> None:
    session = SessionFactory()
    try:
        count = delete_media_items_under_dir(session, str(directory))
        if count:
            logger.info(f"Removed {count} photo(s) under moved/deleted directory {directory}")
    finally:
        session.close()
        SessionFactory.remove()


def _under_watched(path: Path, watched: set[Path]) -> bool:
    return any(path == media_dir or media_dir in path.parents for media_dir in watched)


def _existing_media_items_under(directory: Path, ignored_dirs: list[Path] | None = None) -> list[Path]:
    if not directory.exists():
        return []
    marked_dirs: dict[Path, bool] = {}
    return [p for p in directory.rglob("*") if p.is_file() and _is_indexable(p, ignored_dirs, marked_dirs)]


def _resolve_dir_ops(
    dir_ops: list[DirOp],
    watched: set[Path],
    ignored_dirs: list[Path] | None = None,
) -> tuple[list[Path], list[Path]]:
    """Translate settled directory moves/deletes into concrete file work.

    Returns (paths_to_index, dirs_to_remove). A directory's old location is
    always removed from the index. Its new location is re-indexed only when the
    move landed inside a watched media dir (a move out of the tree just deletes).
    """
    paths_to_index: list[Path] = []
    dirs_to_remove: list[Path] = []
    for op in dir_ops:
        dirs_to_remove.append(op.src)
        if op.dest is not None and _under_watched(op.dest, watched):
            paths_to_index.extend(_existing_media_items_under(op.dest, ignored_dirs))
    return paths_to_index, dirs_to_remove


def _move_in_index(
    file_moves: list[FileMove],
    watched: set[Path],
    ignored_dirs: list[Path] | None = None,
) -> tuple[list[Path], list[Path]]:
    """Apply settled file moves to the index in place, preserving the photo's id (and
    its faces/tags) instead of deleting + re-indexing.

    A move whose destination is an indexable photo still inside a watched media dir
    updates the photo's stored path; if nothing was indexed at the source, the
    destination is returned for a fresh index. A move out of the watched tree (or onto
    a non-photo / now-missing destination) removes the source. Returns
    (paths_to_index, paths_to_remove) for the caller to enqueue / remove.
    """
    paths_to_index: list[Path] = []
    paths_to_remove: list[Path] = []
    session = SessionFactory()
    try:
        for move in file_moves:
            if _is_indexable(move.dest, ignored_dirs) and move.dest.exists() and _under_watched(move.dest, watched):
                if move_media_item_path(session, str(move.src), str(move.dest)):
                    logger.debug(f"Moved photo in index: {move.src} -> {move.dest}")
                else:
                    paths_to_index.append(move.dest)  # not previously indexed; index fresh
            else:
                paths_to_remove.append(move.src)  # left the library
    finally:
        session.close()
        SessionFactory.remove()
    return paths_to_index, paths_to_remove

@cached(cache=TTLCache(maxsize=1, ttl=300))
def _desired_media_dirs() -> set[Path]:
    """Currently-configured media dirs that exist on disk."""
    session = SessionFactory()
    try:
        configured = get_media_dirs(session)
    finally:
        session.close()
        SessionFactory.remove()

    desired = set()
    for media_dir in configured:
        if media_dir.exists():
            desired.add(media_dir)
        else:
            logger.warning(f"Media directory does not exist, skipping: {media_dir}")
    return desired


# maxsize=1 because we only ever cache one directory path. ttl=300 is 5 minutes.
@cached(cache=TTLCache(maxsize=1, ttl=300))
def _get_thumbnail_dir() -> Path | None:
    """Currently-configured thumbnail that exist on disk."""
    session = SessionFactory()
    try:
        thumbnail_dir = get_thumbnail_dir(session)
    finally:
        session.close()
        SessionFactory.remove()

    if thumbnail_dir is None:
        return None

    if not thumbnail_dir.exists():
        logger.warning(f"Thumbnail dir does not exist, skipping: {thumbnail_dir}")
        return None

    return thumbnail_dir


def _reconcile_watches(
    observer: BaseObserver,
    handler: FileSystemEventHandler,
    watches: dict[Path, ObservedWatch],
    desired: set[Path],
) -> None:
    """Add/remove observer watches so they match the desired set, in place."""
    for path in set(watches) - desired:
        observer.unschedule(watches.pop(path))
        logger.info(f"Stopped watching {path}")
    for path in desired - set(watches):
        watches[path] = observer.schedule(handler, str(path), recursive=True)
        logger.info(f"Watching {path}")


def main() -> None:
    handler = _DebouncedHandler()
    observer = Observer()
    watches: dict[Path, ObservedWatch] = {}

    desired = _desired_media_dirs()
    if not desired:
        logger.info("No media directories configured yet; waiting for configuration.")
    _reconcile_watches(observer, handler, watches, desired)
    observer.start()
    started_at = time.time()
    write_status("watcher", started_at)
    try:
        while True:
            time.sleep(POLL_INTERVAL)
            # A transient failure in one poll — e.g. a SQLite "disk I/O error" when the
            # disk briefly stalls (system sleep during a long idle wait) — must not kill
            # the watcher process, because the supervisor treats a child exit as a
            # signal to shut the whole app down. Sessions are per-call (closed in their
            # own finally), so the next tick recovers with a fresh session.
            try:
                write_status("watcher", started_at, healthy=observer.is_alive() and
                             all(emitter.is_alive() for emitter in observer.emitters))
                sweep_expired()  # drop stale self-write suppressions (loop guard, Mechanism 2)

                desired = _desired_media_dirs()
                if desired != set(watches):
                    _reconcile_watches(observer, handler, watches, desired)

                thumbnail_dir = _get_thumbnail_dir()
                ignored_dirs = [thumbnail_dir] if thumbnail_dir else []
                handler.ignored_dirs = ignored_dirs

                result = handler.drain_settled()
                to_index, dirs_to_remove = _resolve_dir_ops(result.dir_ops, set(watches), ignored_dirs)
                move_adds, move_removes = _move_in_index(result.file_moves, set(watches), ignored_dirs)

                adds = _filter_self_writes(list(dict.fromkeys(result.adds + to_index + move_adds)))
                if adds:
                    _enqueue(adds)
                deletes = list(dict.fromkeys(result.deletes + move_removes))
                if deletes:
                    _remove(deletes)
                for directory in dirs_to_remove:
                    _remove_dir(directory)
            except Exception:
                logger.error("watcher poll failed; retrying next tick", exc_info=True)
    except KeyboardInterrupt:
        logger.info("Watcher shutting down")
    finally:
        write_status("watcher", started_at, healthy=False)
        observer.stop()
        observer.join()


if __name__ == '__main__':
    main()

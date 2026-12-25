import atexit
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from types import MethodType

from platformdirs import user_data_dir

# `common.DATA_DIR` must never be the library of whoever runs the tests. The fixtures below
# and `create_app`'s required arguments keep tests away from it; this is the backstop. Set
# before anything imports yaffo.lib.common, which reads it once. ExifTool and ffmpeg are
# only run, so tests may use the installed ones.
os.environ.setdefault("YAFFO_ASSET_DIR", os.environ.get("YAFFO_DATA_DIR") or user_data_dir("yaffo", "Jason Turan"))
_DATA_DIR = tempfile.mkdtemp(prefix="yaffo_pytest_")
os.environ["YAFFO_DATA_DIR"] = _DATA_DIR
atexit.register(shutil.rmtree, _DATA_DIR, ignore_errors=True)

# Some tests build the whole app, or run it in another process, with its usual secret store.
# An empty keychain keeps them from asking for the keys on this machine. Set before
# anything imports keyring, which reads it once.
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")

import pytest

from yaffo.lib.task_queue import task_queue
from yaffo.taskq import Pipeline, Signature, TaskQueue
from yaffo.taskq.core import Result
from yaffo.taskq.signatures import iter_signatures


@dataclass
class QueuedWork:
    """The pipelines code queued, in order."""
    pipelines: list[Pipeline] = field(default_factory=list)

    @property
    def signatures(self) -> list[Signature]:
        return [sig for pipeline in self.pipelines for sig in iter_signatures(pipeline.links)]

    @property
    def calls(self) -> list[tuple]:
        """`(task name, *args)` for each queued call."""
        return [(sig.task_name, *sig.args) for sig in self.signatures]

    @property
    def locks(self) -> list[str | None]:
        return [sig.lock_name for sig in self.signatures]


@pytest.fixture(autouse=True)
def queued(tmp_path, monkeypatch) -> QueuedWork:
    """Records work queued on the app's queue instead of queueing it, in every test, and
    gives code that reads the queue an empty one. Ask for `queued` to check what was
    queued, or for `real_queue` to have the work queued or run."""
    work = QueuedWork()

    def record(pipeline: Pipeline, delay: float = 0) -> Result:
        if task_queue.before_enqueue is not None:
            task_queue.before_enqueue()
        work.pipelines.append(pipeline)
        return Result(f"queued-{len(work.pipelines)}")

    monkeypatch.setattr(task_queue, "filename", str(tmp_path / "task-queue.db"))
    monkeypatch.setattr(task_queue, "_store", None)
    monkeypatch.setattr(task_queue, "before_enqueue", None)
    monkeypatch.setattr(task_queue, "_enqueue_pipeline", record)
    return work


@pytest.fixture
def real_queue(queued, monkeypatch) -> TaskQueue:
    """The app's queue doing its real work, on a queue file in the test's own folder. Set
    `immediate` on it to run tasks at once."""
    monkeypatch.setattr(task_queue, "_enqueue_pipeline", MethodType(TaskQueue._enqueue_pipeline, task_queue))
    return task_queue

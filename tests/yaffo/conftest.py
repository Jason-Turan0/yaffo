import os
from dataclasses import dataclass, field

# Some tests build the whole app, or run it in another process, with its usual secret store.
# An empty keychain keeps them from asking for the keys on this machine. Set before
# anything imports keyring, which reads it once.
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")

import pytest

from yaffo.lib.task_queue import task_queue
from yaffo.taskq import Pipeline, Signature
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


@pytest.fixture
def queued(monkeypatch) -> QueuedWork:
    """Records work queued on the app's queue instead of queueing it."""
    work = QueuedWork()

    def record(pipeline: Pipeline, delay: float = 0) -> Result:
        work.pipelines.append(pipeline)
        return Result(f"queued-{len(work.pipelines)}")

    monkeypatch.setattr(task_queue, "_enqueue_pipeline", record)
    return work

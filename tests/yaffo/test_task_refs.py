"""Every task declared in yaffo.lib.task_refs has exactly one implementation, and queueing
work loads no task code.

What a process loads is checked in a fresh interpreter, because other tests in this one
have already imported task modules.
"""
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from yaffo.lib import task_refs
from yaffo.tasks.periodic import PERIODIC_TASKS
from yaffo.taskq import TaskRef

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

# Loads what a worker loads and prints each registered task with its declaration.
_LIST_TASKS = """
import importlib, json
from dataclasses import asdict
from yaffo.taskq.worker import DEFAULT_BOOTSTRAP, DEFAULT_QUEUE_REF

importlib.import_module(DEFAULT_BOOTSTRAP)
module, attr = DEFAULT_QUEUE_REF.split(":")
registry = getattr(importlib.import_module(module), attr).registry
print("\\n" + json.dumps({
    name: asdict(entry.ref) for name, entry in registry.items()
}))
"""


def _run_python(code: str, data_dir: Path) -> str:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "YAFFO_DATA_DIR": str(data_dir),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().splitlines()[-1]


def _declared() -> list[TaskRef]:
    return [value for value in vars(task_refs).values() if isinstance(value, TaskRef)]


def _problems(declared: list[TaskRef], registered: dict[str, TaskRef]) -> list[str]:
    """`registered` maps each task a worker knows to its declaration. A second
    implementation already fails when it registers."""
    problems = [f"{name}: declared {count} times" for name, count in Counter(ref.name for ref in declared).items()
                if count > 1]
    for ref in declared:
        if ref.name not in registered:
            problems.append(f"{ref.name}: no implementation in a module that workers import")
        elif registered[ref.name] != ref:
            problems.append(f"{ref.name}: implements a different declaration")
    names = {ref.name for ref in declared}
    problems += [f"{name}: implemented, but not declared in yaffo.lib.task_refs"
                 for name in registered if name not in names]
    return problems


@pytest.fixture(scope="module")
def registered(tmp_path_factory: pytest.TempPathFactory) -> dict[str, TaskRef]:
    tasks = json.loads(_run_python(_LIST_TASKS, tmp_path_factory.mktemp("data")))
    return {name: TaskRef(**ref) for name, ref in tasks.items()}


def test_every_declared_task_has_one_implementation(registered: dict[str, TaskRef]) -> None:
    assert not _problems(_declared(), registered)


def test_every_periodic_task_is_registered(registered: dict[str, TaskRef]) -> None:
    assert {name for name, _cron in PERIODIC_TASKS} <= set(registered)


def test_the_check_finds_each_problem() -> None:
    ref = TaskRef("a")
    assert _problems([ref], {"a": ref}) == []
    assert _problems([ref, TaskRef("a", priority=1)], {"a": ref})[0] == "a: declared 2 times"
    assert _problems([ref], {}) == ["a: no implementation in a module that workers import"]
    assert _problems([ref], {"a": TaskRef("a", lock_name="x")}) == ["a: implements a different declaration"]
    assert _problems([], {"a": ref}) == ["a: implemented, but not declared in yaffo.lib.task_refs"]


def test_the_queue_and_declarations_load_no_task_code(tmp_path: Path) -> None:
    loaded = json.loads(_run_python(
        "import json, sys, yaffo.lib.task_queue, yaffo.lib.task_refs; print(json.dumps(sorted(sys.modules)))", tmp_path))
    heavy = ("yaffo.lib.automation", "yaffo.tasks", "yaffo.lib.db", "yaffo.taskq.host", "yaffo.taskq.worker",
             "cv2", "onnxruntime", "sqlalchemy")
    assert "yaffo.lib.task_queue" in loaded
    assert [name for name in loaded if name.startswith(heavy)] == []


def test_the_web_app_loads_no_task_code(tmp_path: Path) -> None:
    loaded = json.loads(_run_python(
        "import json, sys, yaffo.web.app; print(json.dumps(sorted(sys.modules)))", tmp_path))
    tasks_code = ("yaffo.tasks.implementations", "yaffo.taskq.host", "yaffo.taskq.worker")
    assert "yaffo.web.app" in loaded
    assert [name for name in loaded if name.startswith(tasks_code)] == []

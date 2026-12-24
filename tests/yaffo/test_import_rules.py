"""Enforces which parts of `yaffo` may import which.

The rules come from "Import rules" in
docs/development/dependency-injection-refactor.md. The import graph is read from the
source, so nothing is imported, and imports inside functions count too. Modules
imported by a computed name (`importlib.import_module`) are not seen; the only one
today is the task worker loading its task modules.

Only `yaffo/__main__.py` may import `yaffo.entrypoints`, with one exception: the modules in
`MAIN_BLOCK_ENTRYPOINTS` import theirs inside `if __name__ == "__main__":`, so that
`python -m <module>` still starts the process. Importing such a module doesn't run that
block, and the same import anywhere else in it is a violation.

Every module belongs to one category (`CATEGORIES`), and each category may import only
the categories in `ALLOWED`. Imports that break a rule today are in `KNOWN_EXCEPTIONS`.
That list only shrinks: a new violation fails, and so does an entry that is no longer
needed.
"""

import ast
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import NamedTuple

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
TASK_MODULES = "yaffo.background_tasks.tasks"
# The task queue host has to survive crashes in native code that tasks load.
HOST_MODULES = ("yaffo.taskq.host", "yaffo.entrypoints.task_host")
SANDBOX_MODULE = "yaffo.starlark_worker"

SHARED = "shared"
TASKS = "tasks"
WEB = "web"
P2P = "p2p"
ENTRYPOINTS = "entrypoints"
MAIN = "__main__"
STARTUP = "startup and tooling"
SANDBOX = "sandbox"

# A name covers everything below it, and the longest matching name wins. Both the
# current and the planned layout are listed; delete a name once its code has moved.
CATEGORIES: dict[str, tuple[str, ...]] = {
    SHARED: (
        "yaffo",  # Only yaffo/__init__.py: a new top-level module needs its own entry.
        "yaffo._build_info",
        "yaffo.app_settings",
        "yaffo.bootstrap",
        "yaffo.clock",
        "yaffo.common",
        "yaffo.config",
        "yaffo.db",
        "yaffo.distance_units",
        "yaffo.faces",
        "yaffo.filters",
        "yaffo.geo",
        "yaffo.i18n",
        "yaffo.indexing",
        "yaffo.job_codes",
        "yaffo.labeling",
        "yaffo.logging_config",
        "yaffo.media",
        "yaffo.process_status",
        "yaffo.runtime_mode",
        "yaffo.safe_paths",
        "yaffo.site_agents",
        "yaffo.sync",
        "yaffo.task_queue",
        "yaffo.task_refs",
        "yaffo.themes",
        "yaffo.version",
        # Shared code may queue work, so only the queue's host and worker are tasks code.
        "yaffo.taskq",
        # The parts of background_tasks that move to yaffo.automation in stage E.
        "yaffo.background_tasks.automation_config",
        "yaffo.background_tasks.automation_dispatch",
        "yaffo.background_tasks.automation_runs",
        "yaffo.background_tasks.automation_sandbox",
        "yaffo.background_tasks.events",
        "yaffo.background_tasks.progress_reporter",
        "yaffo.background_tasks.registry",
        "yaffo.background_tasks.schedule",
        "yaffo.background_tasks.schedule_scope",
        "yaffo.background_tasks.watcher_suppression",
        # Re-exports the queue object from yaffo.task_queue.
        "yaffo.background_tasks.config",
        # Planned.
        "yaffo.automation",
    ),
    TASKS: (
        "yaffo.background_tasks",
        "yaffo.taskq.host",
        "yaffo.taskq.worker",
    ),
    WEB: (
        "yaffo.app",  # Re-exports create_app.
        "yaffo.web",
    ),
    P2P: ("yaffo.p2p",),
    ENTRYPOINTS: ("yaffo.entrypoints",),
    MAIN: ("yaffo.__main__",),
    STARTUP: (
        "yaffo.download_assets",
        "yaffo.launcher",
        "yaffo.scripts",
        "yaffo.setup",
        "yaffo.shortcuts",
    ),
    SANDBOX: (SANDBOX_MODULE,),
}

# Startup and tooling modules run before or outside the app's processes, so they may use
# shared code but not web or tasks code, and nothing but the entry points should need
# them. `__main__` is separate because it starts every process, so it may import anything.
ALLOWED: dict[str, set[str]] = {
    SHARED: {SHARED},
    TASKS: {TASKS, SHARED},
    WEB: {WEB, P2P, SHARED},
    P2P: {P2P, SHARED},
    ENTRYPOINTS: set(CATEGORIES) - {MAIN},
    MAIN: set(CATEGORIES),
    STARTUP: {STARTUP, SHARED},
    SANDBOX: set(),
}

FIX_BY_IMPORTED = {
    SHARED: "Pass the value in over the sandbox's pipe instead.",
    TASKS: (
        "To queue work, use its declaration in yaffo.task_refs. "
        "To run the code directly, move it into a shared package."
    ),
    WEB: "Move the part you need into a shared package, or pass its result in as an argument.",
    P2P: "Pass what you need in as an argument, or move it into a shared package.",
    ENTRYPOINTS: "Take the dependency as a parameter. Only yaffo/__main__.py picks an entry point.",
    MAIN: "Move the part you need into a shared package.",
    STARTUP: "Move the part you need into a shared package.",
    SANDBOX: "Start the sandbox as a process instead of importing it.",
}

# (importer, imported), grouped by what removes them.
KNOWN_EXCEPTIONS: dict[str, set[tuple[str, str]]] = {
    "Stage D: queue work through yaffo.task_refs, and move code that routes run directly": {
        ("yaffo.background_tasks.automation_dispatch", "yaffo.background_tasks.tasks.run_automation"),
        ("yaffo.background_tasks.automation_dispatch", "yaffo.background_tasks.tasks.sync_run"),
        ("yaffo.background_tasks.events", "yaffo.background_tasks.tasks.dispatch_event"),
        ("yaffo.web.routes.api", "yaffo.background_tasks.tasks.assign_faces_to_person"),
        ("yaffo.web.routes.assistant", "yaffo.background_tasks.tasks.assistant_run"),
        ("yaffo.web.routes.pages", "yaffo.background_tasks.tasks"),
        ("yaffo.web.routes.people", "yaffo.background_tasks.tasks.assign_faces_to_person"),
        ("yaffo.web.routes.settings", "yaffo.background_tasks.tasks.classify_labels_automation"),
        ("yaffo.web.routes.themes_page", "yaffo.background_tasks.tasks.generate_theme"),
        ("yaffo.web.routes.utilities.automations", "yaffo.background_tasks.tasks.generate_automation"),
        ("yaffo.web.routes.utilities.remove_duplicates", "yaffo.background_tasks.tasks"),
        ("yaffo.web.routes.utilities.sync_services", "yaffo.background_tasks.tasks.generate_adapter"),
        ("yaffo.indexing.index_jobs", "yaffo.background_tasks.tasks.complete_job"),
        ("yaffo.indexing.index_jobs", "yaffo.background_tasks.tasks.import_photo"),
        ("yaffo.indexing.index_jobs", "yaffo.background_tasks.tasks.index_stage"),
        ("yaffo.indexing.thumbnail_repair", "yaffo.background_tasks.tasks.regenerate_thumbnails"),
    },
    "Stage E: the parts of startup code that shared code needs move into shared code": {
        ("yaffo.site_agents.assistant.tool_providers.diagnostics.diagnostics", "yaffo.scripts.db.migrate"),
        ("yaffo.faces.face_analysis", "yaffo.download_assets"),
    },
}


# `python -m <module>` commands that start a process, and the entry point each one runs.
MAIN_BLOCK_ENTRYPOINTS = {
    ("yaffo.taskq.host", "yaffo.entrypoints.task_host"),
    ("yaffo.background_tasks.watcher", "yaffo.entrypoints.watcher"),
}
# What the queue host is given instead of importing it.
NOT_IMPORTED_BY_HOST = ("yaffo.background_tasks", "yaffo.site_agents")


class Import(NamedTuple):
    module: str
    # False inside a function, `if TYPE_CHECKING:` or `if __name__ == "__main__":`
    at_import_time: bool
    in_main_block: bool = False


Graph = dict[str, set[Import]]


MAIN_BLOCK_TEST = ast.unparse(ast.parse('__name__ == "__main__"'))


def _import_nodes(
    node: ast.AST, at_import_time: bool = True, in_main_block: bool = False,
) -> Iterator[tuple[ast.stmt, bool, bool]]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        at_import_time = False
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            yield child, at_import_time, in_main_block
        elif isinstance(child, ast.If) and ast.unparse(child.test) in (
            "TYPE_CHECKING", "typing.TYPE_CHECKING", MAIN_BLOCK_TEST,
        ):
            is_main = ast.unparse(child.test) == MAIN_BLOCK_TEST
            yield from _import_nodes(ast.Module(child.body, []), False, in_main_block or is_main)
            yield from _import_nodes(ast.Module(child.orelse, []), at_import_time, in_main_block)
        elif not isinstance(child, ast.expr):
            yield from _import_nodes(child, at_import_time, in_main_block)


def _imported_names(node: ast.stmt, package: str, known: set[str]) -> Iterator[str]:
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom):
        base = node.module or ""
        if node.level:
            parents = package.split(".")
            base = ".".join(parents[: len(parents) - node.level + 1] + ([base] if base else []))
        for alias in node.names:
            submodule = f"{base}.{alias.name}"
            yield submodule if submodule in known else base


def _build_graph(package_dir: Path) -> Graph:
    files: dict[str, Path] = {}
    for path in package_dir.rglob("*.py"):
        parts = path.relative_to(package_dir.parent).with_suffix("").parts
        files[".".join(parts[:-1] if path.name == "__init__.py" else parts)] = path
    # Some packages have no __init__.py.
    known = set(files) | {parent for module in files for parent in _parents(module)}

    root = package_dir.name
    graph: Graph = {}
    for module, path in files.items():
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        graph[module] = {
            Import(name, at_import_time, in_main_block)
            for node, at_import_time, in_main_block in _import_nodes(ast.parse(path.read_text(encoding="utf-8")))
            for name in _imported_names(node, package, known)
            if _is_under(name, root)
        }
    return graph


@cache
def _graph() -> Graph:
    return _build_graph(REPO_ROOT / "yaffo")


def _parents(module: str) -> list[str]:
    parts = module.split(".")
    return [".".join(parts[:length]) for length in range(1, len(parts))]


def _is_under(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _category(module: str) -> str | None:
    by_name = {name: category for category, names in CATEGORIES.items() for name in names}
    # The top-level package itself is not a match for the modules in it.
    candidates = [module, *reversed(_parents(module)[1:])]
    return next((by_name[name] for name in candidates if name in by_name), None)


def _violations() -> set[tuple[str, str]]:
    categories = {module: _category(module) for module in _graph()}
    return {
        (importer, imported.module)
        for importer, imports in _graph().items()
        for imported in imports
        if (source := categories[importer]) and (target := _category(imported.module))
        and target not in ALLOWED[source]
        and not (imported.in_main_block and (importer, imported.module) in MAIN_BLOCK_ENTRYPOINTS)
    }


def _loaded_with(start: str, graph: Graph) -> dict[str, list[str]]:
    """Every module that importing `start` loads, with the chain of imports leading to it.

    Python also runs the `__init__` of each parent package, so those count.
    """
    chains = {start: [start]}
    queue = [start]
    for module in queue:
        imported = [item.module for item in graph.get(module, ()) if item.at_import_time]
        for name in sorted(imported) + [module]:
            for loaded in [*_parents(name), name]:
                if loaded not in chains:
                    chains[loaded] = [*chains[module], loaded]
                    queue.append(loaded)
    return chains


def _describe_violation(importer: str, imported: str) -> str:
    source, target = _category(importer), _category(imported)
    allowed = ", ".join(sorted(ALLOWED[source])) or "no yaffo code"
    return (
        f"{importer} imports {imported}\n"
        f"    Rule: '{source}' code may import only: {allowed}. {imported} is '{target}'.\n"
        f"    Fix: {FIX_BY_IMPORTED[target]}"
    )


def test_every_module_has_a_category() -> None:
    uncategorized = sorted(module for module in _graph() if _category(module) is None)
    assert not uncategorized, (
        f"No category for: {', '.join(uncategorized)}\n"
        f"Add each module, or its package, to CATEGORIES in {Path(__file__).name}, under the "
        "code that uses it: 'web' or 'tasks' if only that process does, otherwise 'shared'."
    )


def test_no_new_import_violations() -> None:
    known = set().union(*KNOWN_EXCEPTIONS.values())
    new = sorted(_violations() - known)
    assert not new, (
        "Imports that break the rules in docs/development/dependency-injection-refactor.md:\n\n"
        + "\n\n".join(_describe_violation(*pair) for pair in new)
        + "\n\nDon't add these to KNOWN_EXCEPTIONS; that list only shrinks."
    )


def test_known_exceptions_still_occur() -> None:
    violations = _violations()
    stale = [
        f"{importer} -> {imported}\n    in group: {group}"
        for group, pairs in KNOWN_EXCEPTIONS.items()
        for importer, imported in sorted(pairs - violations)
    ]
    assert not stale, (
        "These imports no longer break a rule. Delete them from KNOWN_EXCEPTIONS in "
        f"{Path(__file__).name} (or update the names, if the modules only moved):\n\n" + "\n".join(stale)
    )


def test_host_never_loads_task_modules() -> None:
    hosts = [module for module in HOST_MODULES if module in _graph()]
    assert hosts, f"None of {HOST_MODULES} exists. Update HOST_MODULES with the host's new name."

    chains = [
        chain
        for host in hosts
        for module, chain in _loaded_with(host, _graph()).items()
        if _is_under(module, TASK_MODULES)
    ]
    # An import inside one of the host's own functions would load them later.
    chains += [
        [host, item.module]
        for host in hosts
        for item in _graph()[host]
        if not item.at_import_time and _is_under(item.module, TASK_MODULES)
    ]
    assert not chains, (
        "The task queue host must never load task modules, because it has to survive the crashes "
        "they cause. Break one import in this chain, or move it into the function that a worker "
        "runs:\n    " + "\n    -> ".join(min(chains, key=len))
    )


def test_host_is_given_what_it_needs() -> None:
    imported = sorted(
        item.module for item in _graph()["yaffo.taskq.host"]
        if any(_is_under(item.module, package) for package in NOT_IMPORTED_BY_HOST)
    )
    assert not imported, (
        f"yaffo.taskq.host imports {', '.join(imported)}. Pass what it needs to Host in "
        "yaffo/entrypoints/task_host.py instead."
    )


def test_main_block_entrypoints_still_exist() -> None:
    found = {
        (module, item.module)
        for module, imports in _graph().items()
        for item in imports
        if item.in_main_block and _category(item.module) == ENTRYPOINTS
    }
    assert found == MAIN_BLOCK_ENTRYPOINTS, "Update MAIN_BLOCK_ENTRYPOINTS to match the code."


def test_starlark_sandbox_imports_no_app_code() -> None:
    loaded = set(_loaded_with(SANDBOX_MODULE, _graph())) - {"yaffo", SANDBOX_MODULE}
    loaded |= {item.module for item in _graph()[SANDBOX_MODULE]}
    assert not loaded, (
        f"{SANDBOX_MODULE} runs untrusted code, so it must import no yaffo code, but it loads: "
        f"{', '.join(sorted(loaded))}\nPass what it needs over its pipe instead. If "
        "yaffo/__init__.py is what imports these, remove the import there."
    )


def test_import_graph_resolves_each_kind_of_import(tmp_path: Path) -> None:
    sources = {
        "__init__.py": "",
        "sub/__init__.py": "from . import sibling\nNAME = 1",
        "sub/sibling.py": "from ..other import value\nfrom .. import other",
        "other.py": "import app.sub.sibling\nfrom app.sub import NAME\nimport os",
        "lazy.py": (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n    from app import other\n"
            "try:\n    import app.sub\nexcept ImportError:\n    pass\n"
            "class C:\n    def f(self):\n        from app.sub import sibling\n"
        ),
        "script.py": "if __name__ == '__main__':\n    import app.lazy\nelse:\n    import app.other\n",
    }
    for name, source in sources.items():
        path = tmp_path / "app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    graph = _build_graph(tmp_path / "app")

    assert graph == {
        "app": set(),
        "app.sub": {Import("app.sub.sibling", True)},
        "app.sub.sibling": {Import("app.other", True)},
        "app.other": {Import("app.sub.sibling", True), Import("app.sub", True)},
        "app.lazy": {
            Import("app.other", False),
            Import("app.sub", True),
            Import("app.sub.sibling", False),
        },
        "app.script": {Import("app.lazy", False, in_main_block=True), Import("app.other", True)},
    }
    assert set(_loaded_with("app.sub.sibling", graph)) == {"app", "app.sub", "app.sub.sibling", "app.other"}

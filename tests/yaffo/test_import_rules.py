"""Enforces which parts of `yaffo` may import which.

The rules come from "Import rules" in
docs/development/dependency-injection-refactor.md. The import graph is read from the
source, so nothing is imported, and imports inside functions count too. Modules
imported by a computed name (`importlib.import_module`) are not seen; the only one
today is the task worker loading its task modules.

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
        "yaffo.common",
        "yaffo.config",
        "yaffo.db",
        "yaffo.distance_units",
        "yaffo.domain",
        "yaffo.i18n",
        "yaffo.logging_config",
        "yaffo.process_status",
        "yaffo.runtime_mode",
        "yaffo.site_agents",
        "yaffo.sync",
        "yaffo.themes",
        "yaffo.utils",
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
        # Creates the queue object. Moves to yaffo.task_queue in stage C.
        "yaffo.background_tasks.config",
        # Planned.
        "yaffo.app_settings",
        "yaffo.automation",
        "yaffo.bootstrap",
        "yaffo.clock",
        "yaffo.faces",
        "yaffo.filters",
        "yaffo.geo",
        "yaffo.indexing",
        "yaffo.job_codes",
        "yaffo.labeling",
        "yaffo.media",
        "yaffo.safe_paths",
        "yaffo.task_queue",
        "yaffo.task_refs",
    ),
    TASKS: (
        "yaffo.background_tasks",
        "yaffo.taskq.host",
        "yaffo.taskq.worker",
    ),
    WEB: (
        "yaffo.app",
        "yaffo.demo",
        "yaffo.doc_observer",
        "yaffo.routes",
        "yaffo.security",
        "yaffo.template_filters",
        "yaffo.utils.context",
        "yaffo.utils.file_system",
        "yaffo.utils.open_in_os",
        "yaffo.utils.request_helpers",
        # Planned.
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
        "To queue work, use its declaration in yaffo.task_refs once that exists (stage C). "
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
        ("yaffo.routes.api", "yaffo.background_tasks.tasks.assign_faces_to_person"),
        ("yaffo.routes.assistant", "yaffo.background_tasks.tasks.assistant_run"),
        ("yaffo.routes.pages", "yaffo.background_tasks.tasks"),
        ("yaffo.routes.people", "yaffo.background_tasks.tasks.assign_faces_to_person"),
        ("yaffo.routes.settings", "yaffo.background_tasks.tasks.classify_labels_automation"),
        ("yaffo.routes.themes_page", "yaffo.background_tasks.tasks.generate_theme"),
        ("yaffo.routes.utilities.automations", "yaffo.background_tasks.tasks.generate_automation"),
        ("yaffo.routes.utilities.remove_duplicates", "yaffo.background_tasks.tasks"),
        ("yaffo.routes.utilities.sync_services", "yaffo.background_tasks.tasks.generate_adapter"),
        ("yaffo.utils.index_jobs", "yaffo.background_tasks.tasks.complete_job"),
        ("yaffo.utils.index_jobs", "yaffo.background_tasks.tasks.import_photo"),
        ("yaffo.utils.index_jobs", "yaffo.background_tasks.tasks.index_stage"),
        ("yaffo.utils.thumbnail_repair", "yaffo.background_tasks.tasks.regenerate_thumbnails"),
    },
    "Stage E: the parts of startup code that shared code needs move into shared code": {
        ("yaffo.site_agents.assistant.tool_providers.diagnostics.diagnostics", "yaffo.scripts.db.migrate"),
        ("yaffo.utils.face_analysis", "yaffo.download_assets"),
    },
}


class Import(NamedTuple):
    module: str
    at_import_time: bool  # False inside a function or `if TYPE_CHECKING:`


Graph = dict[str, set[Import]]


def _import_nodes(node: ast.AST, at_import_time: bool = True) -> Iterator[tuple[ast.stmt, bool]]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        at_import_time = False
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            yield child, at_import_time
        elif isinstance(child, ast.If) and ast.unparse(child.test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING"):
            for stmt in child.body:
                yield from _import_nodes(ast.Module([stmt], []), False)
            yield from _import_nodes(ast.Module(child.orelse, []), at_import_time)
        elif not isinstance(child, ast.expr):
            yield from _import_nodes(child, at_import_time)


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
            Import(name, at_import_time)
            for node, at_import_time in _import_nodes(ast.parse(path.read_text(encoding="utf-8")))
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
    }
    assert set(_loaded_with("app.sub.sibling", graph)) == {"app", "app.sub", "app.sub.sibling", "app.other"}

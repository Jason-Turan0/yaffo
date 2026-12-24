"""Move Yaffo's modules to the layout in docs/development/dependency-injection-refactor.md.

    uvx --python 3.13 --with rope python scripts/refactor/move_packages.py lib
    uvx --python 3.13 --with rope python scripts/refactor/move_packages.py lib --apply

The plans run in this order: `web`, `packages`, `finish`, `lib`. All are done. They can run together, or separately with a
commit in between. The default is a dry run, which does the whole job on a temporary copy
and reports the result. `--apply` changes this checkout, refuses to start unless it is
clean, and stages (but does not commit) the result.

rope moves the modules and rewrites their imports. Exact, boundary-aware replacements then
update module names in strings and file paths in text files. Anything that still mentions
an old name is printed at the end, to be handled by hand.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from rope.base import libutils
from rope.base.fscommands import FileSystemCommands
from rope.base.project import Project
from rope.refactor.move import MoveModule
from rope.refactor.rename import Rename

REPO = Path(__file__).resolve().parents[2]

# --- What moves -------------------------------------------------------------------------

UTILS_TO: dict[str, list[str]] = {
    "faces": ["face_analysis"],
    "indexing": ["index_photos", "index_video", "index_errors", "index_jobs", "index_jobs_dto",
                 "file_sync", "thumbnail_marker", "thumbnail_repair"],
    "media": ["image", "photo_dates", "write_metadata", "exiftool_path", "ffmpeg_path",
              "platform_checks"],
    "labeling": ["image_classifier"],
    "geo": ["reverse_geocode"],
}

# Old path -> new path, relative to the repo root. A path without a suffix is a folder.
PLANS: dict[str, dict[str, str]] = {
    "web": {
        "yaffo/app.py": "yaffo/web/app.py",
        "yaffo/security.py": "yaffo/web/security.py",
        "yaffo/demo.py": "yaffo/web/demo.py",
        "yaffo/doc_observer.py": "yaffo/web/doc_observer.py",
        "yaffo/template_filters.py": "yaffo/web/template_filters.py",
        "yaffo/routes": "yaffo/web/routes",
        "yaffo/templates": "yaffo/web/templates",
        "yaffo/static": "yaffo/web/static",
        **{f"yaffo/utils/{name}.py": f"yaffo/web/helpers/{name}.py"
           for name in ("request_helpers", "open_in_os", "context", "file_system")},
    },
    "packages": {
        **{f"yaffo/utils/{name}.py": f"yaffo/{package}/{name}.py"
           for package, names in UTILS_TO.items() for name in names},
        "yaffo/utils/clip_tokenizer": "yaffo/labeling/clip_tokenizer",
        "yaffo/utils/geo.py": "yaffo/geo/distance.py",
        "yaffo/utils/time.py": "yaffo/clock.py",
        "yaffo/utils/settings.py": "yaffo/app_settings.py",
        "yaffo/utils/safe_paths.py": "yaffo/safe_paths.py",
        "yaffo/utils/job_codes.py": "yaffo/job_codes.py",
        "yaffo/domain/compare_utils.py": "yaffo/faces/similarity.py",
        "yaffo/domain/face_clusters.py": "yaffo/faces/face_clusters.py",
        "yaffo/domain/life_stages.py": "yaffo/faces/life_stages.py",
        "yaffo/domain/media_filter_params.py": "yaffo/filters/media_filter_params.py",
    },
    "finish": {
        "yaffo/background_tasks/automation_sandbox": "yaffo/automation/sandbox",
        **{f"yaffo/background_tasks/{name}.py": f"yaffo/automation/{name}.py"
           for name in ("automation_config", "automation_dispatch", "automation_runs", "events",
                        "progress_reporter", "registry", "schedule", "schedule_scope",
                        "watcher_suppression")},
        # Importing this package registers every task, so the host must not load it by
        # importing yaffo.tasks.periodic. Hence a subpackage.
        "yaffo/background_tasks/tasks": "yaffo/tasks/implementations",
        **{f"yaffo/background_tasks/{name}.py": f"yaffo/tasks/{name}.py"
           for name in ("event_filters", "job_completion", "periodic", "task_failures",
                        "task_reads", "watcher")},
        **{f"yaffo/{name}.py": f"yaffo/install/{name}.py"
           for name in ("download_assets", "launcher", "setup", "shortcuts")},
    },
    "lib": {
        **{f"yaffo/{name}": f"yaffo/lib/{name}"
           for name in ("automation", "db", "faces", "filters", "geo", "indexing", "labeling",
                        "media", "site_agents", "sync")},
        **{f"yaffo/{name}.py": f"yaffo/lib/{name}.py"
           for name in ("app_settings", "clock", "common", "config", "distance_units", "i18n",
                        "job_codes", "logging_config", "process_status", "runtime_mode",
                        "safe_paths", "task_queue", "task_refs", "themes")},
    },
}
PLAN_ORDER = ["web", "packages", "finish", "lib"]
# Nothing is renamed here and every import is absolute, so exact replacement is enough.
# It also keeps the order of imports, which rope can change.
PLANS_WITHOUT_ROPE = {"lib"}
GONE_FOLDERS = ("yaffo/utils", "yaffo/domain", "yaffo/background_tasks")
# In yaffo/utils, rope takes `import time` for the sibling time.py, and would point the
# standard library's users at the new module. Moved with an exact replace instead.
WITHOUT_ROPE = {"yaffo/utils/time.py"}
DATA_FOLDERS = {"yaffo/templates", "yaffo/static"}  # moved as files, not as Python
REMOVED_FOLDERS = {"web": [], "packages": ["yaffo/utils", "yaffo/domain"],
                   "finish": ["yaffo/background_tasks"], "lib": []}  # must end up gone
APP_SHIM = "from yaffo.web.app import create_app as create_app  # kept for `yaffo.app:create_app` users\n"

LAUNCHER_SHIM = '''"""The name that installed desktop shortcuts run: `python -m yaffo.launcher`."""
from yaffo.install.launcher import main

if __name__ == "__main__":
    main()
'''

# --- What is left alone -----------------------------------------------------------------

LOCK_SUFFIX = ".lock.json"
SKIP_PREFIXES = (
    "yaffo/assistant_knowledge/",     # generated
    "yaffo/scripts/db/migrations/",   # historical comments (rope still fixes real imports)
    "yaffo/translations/", "messages.pot",  # reference comments; refreshed by extraction
    "docs/development/dependency-injection-refactor.md",  # names old and new on purpose
    "scripts/refactor/",
)
SKIP_PATTERN = re.compile(r"/static/vendor/|\.cast$|(^|/)package-lock\.json$")


def is_skipped(path: str) -> bool:
    return path.startswith(SKIP_PREFIXES) or bool(SKIP_PATTERN.search(path))


class MigrationError(Exception):
    pass


@dataclass
class Report:
    moved: int = 0
    text_edits: dict[str, int] = field(default_factory=dict)
    special_edits: list[str] = field(default_factory=list)
    lock_recomputed: int = 0
    lock_renamed: int = 0
    lock_stale: dict[str, int] = field(default_factory=dict)  # source file -> lock files
    warnings: list[str] = field(default_factory=list)


# --- Helpers ----------------------------------------------------------------------------

def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def project_files(root: Path) -> list[str]:
    """Tracked and new files, without ignored ones."""
    names = git(root, "ls-files", "-z", "-co", "--exclude-standard").split("\0")
    return sorted({n for n in names if n and (root / n).is_file() and not (root / n).is_symlink()})


def read_text(path: Path) -> str | None:
    """Text with its line endings intact, or None for a binary file."""
    data = path.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def write_text(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def module_name(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".")


def is_python_move(src: str) -> bool:
    return src not in DATA_FOLDERS


def sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def new_path(path: str, moves: dict[str, str]) -> str:
    for src, dst in moves.items():
        if path == src or path.startswith(src + "/"):
            return dst + path[len(src):]
    return path


# --- Python moves (rope) ----------------------------------------------------------------

def make_package(root: Path, folder: str) -> None:
    path = root / folder
    path.mkdir(exist_ok=True)
    if not (path / "__init__.py").exists():
        (path / "__init__.py").write_text("")


def rewrite_local_imports(root: Path, moves: dict[str, str]) -> None:
    """Fix `from yaffo.utils import a, b` inside functions, which rope gets wrong.

    rope leaves the import and adds a top-level one, so what the function was careful to
    load late is loaded at startup. Written out here first, rope has nothing to change.
    """
    targets = {module_name(s): module_name(d) for s, d in moves.items() if s.endswith(".py")}
    for name in project_files(root):
        if not name.endswith(".py") or name.startswith("scripts/refactor/"):
            continue
        source = (root / name).read_bytes().decode("utf-8")
        lines = source.splitlines(keepends=True)
        changed = False
        for node in ast.walk(ast.parse(source, name)):
            if not (isinstance(node, ast.ImportFrom) and node.col_offset and node.lineno == node.end_lineno):
                continue
            new = [(targets.get(f"{node.module}.{a.name}", ""), a.asname, a.name) for a in node.names]
            # A renamed module without an alias also needs its uses renamed: rope's job.
            if not all(target and (alias or target.endswith("." + leaf)) for target, alias, leaf in new):
                continue
            indent = lines[node.lineno - 1][:node.col_offset]
            lines[node.lineno - 1] = "".join(
                f"{indent}from {target.rpartition('.')[0]} import {target.rpartition('.')[2]}"
                f"{f' as {alias}' if alias else ''}\n" for target, alias, _ in new)
            changed = True
        if changed:
            write_text(root / name, "".join(lines))


def rewrite_package_imports(root: Path, moves: dict[str, str]) -> None:
    """`from yaffo import themes` -> `from yaffo.lib import themes`, for modules that keep their name."""
    targets = {Path(s).stem: module_name(d).rpartition(".")[0] for s, d in moves.items()}

    def replace(match: re.Match[str]) -> str:
        parents = {targets.get(name.split(" as ")[0].strip()) for name in match[2].split(",")}
        if parents == {None}:
            return match[0]
        if len(parents) > 1:
            raise MigrationError(f"split this import first: {match[0].strip()}")
        return f"{match[1]}from {parents.pop()} import {match[2]}"

    for name in project_files(root):
        if name.endswith(".py") and not name.startswith("scripts/refactor/"):
            text = (root / name).read_bytes().decode("utf-8")
            updated = re.sub(r"(?m)^([ \t]*)from yaffo import ([\w, ]+)", replace, text)
            if updated != text:
                write_text(root / name, updated)


def move_without_rope(root: Path, moves: dict[str, str], everything: bool = False) -> None:
    chosen = {s: d for s, d in moves.items() if everything or s in WITHOUT_ROPE}
    if not chosen:
        return
    if everything:
        rewrite_package_imports(root, chosen)
    replacer = Replacer(chosen)
    for name in project_files(root):
        if name.endswith(".py") and not name.startswith("scripts/refactor/"):
            text = (root / name).read_bytes().decode("utf-8")
            updated = replacer.module_re.sub(lambda m: replacer.modules[m[0]], text)
            if updated != text:
                write_text(root / name, updated)
    for src, dst in chosen.items():
        shutil.move(root / src, root / dst)


def move_python(root: Path, moves: dict[str, str], use_rope: bool = True) -> None:
    for dst in moves.values():
        parts = Path(dst).parts
        for depth in range(2, len(parts)):
            make_package(root, "/".join(parts[:depth]))
    move_without_rope(root, moves, everything=not use_rope)
    if not use_rope:
        return
    # rope takes a folder without __init__.py (yaffo/domain, yaffo/db/repositories) for a
    # source root, and rewrites imports of its modules as top-level ones. Give it one.
    folders = {(root / n).parent for n in project_files(root) if n.startswith("yaffo/") and n.endswith(".py")}
    placeholders = [f / "__init__.py" for f in sorted(folders) if not (f / "__init__.py").exists()]
    for placeholder in placeholders:
        placeholder.touch()
    project = Project(root, fscommands=FileSystemCommands(), ropefolder=None,
                      ignored_resources=["*.pyc", "*~", ".git", "node_modules", "venv", ".venv",
                                         ".claude", "p2p-poc", "hub", "__pycache__"])
    try:
        for src, dst in moves.items():
            if not is_python_move(src) or src in WITHOUT_ROPE:
                continue
            # Rename first: the new name never clashes in the old folder.
            if Path(src).name != Path(dst).name:
                renamed = str(Path(src).with_name(Path(dst).name))
                changes = Rename(project, project.get_resource(src)).get_changes(
                    Path(dst).stem, resources=python_resources(root, project))
                project.do(changes)
                src = renamed
            changes = MoveModule(project, project.get_resource(src)).get_changes(
                project.get_resource(str(Path(dst).parent)), resources=python_resources(root, project))
            project.do(changes)
    finally:
        project.close()
        for placeholder in placeholders:
            placeholder.unlink()


def python_resources(root: Path, project: Project) -> list:
    resources = []
    for name in project_files(root):
        if name.endswith(".py") and not name.startswith(("p2p-poc/", "hub/", "scripts/refactor/")):
            resource = libutils.path_to_resource(project, root / name)
            if resource is not None and resource.exists():
                resources.append(resource)
    return resources


# --- Text replacement -------------------------------------------------------------------

def any_of(names: list[str]) -> str:
    # (?!) never matches; an empty alternation would match everywhere.
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) or "(?!)"


class Replacer:
    """Exact replacements of old module names and paths, each in a single pass."""

    def __init__(self, moves: dict[str, str]) -> None:
        # Modules in utils and domain are also written without .py: utils/geo.haversine_meters.
        gone = {s: d for s, d in moves.items() if s.startswith(tuple(f"{f}/" for f in GONE_FOLDERS))}
        bare = {s.removesuffix(".py"): d.removesuffix(".py") for s, d in gone.items()}
        self.paths = {**moves, **bare}
        self.modules = {module_name(s): module_name(d) for s, d in moves.items() if is_python_move(s)}
        # `yaffo.app` is also the product's domain name, so it needs something after it that
        # only a module has. The lookbehind keeps out demo.yaffo.app and https://yaffo.app.
        # `yaffo.db` is also the database's file name, so it needs a submodule or an import.
        module_names = [m for m in self.modules if m not in ("yaffo.app", "yaffo.db")]
        alternatives = any_of(module_names)
        if "yaffo.app" in self.modules:
            alternatives += r"|yaffo\.app(?=:create_app|\.[a-z]+_|\s+import\b)"
        if "yaffo.db" in self.modules:
            alternatives += r"|yaffo\.db(?=\.[a-z]|\s+import\b)|(?<=import )yaffo\.db"
        self.module_re = re.compile(rf"(?<![\w./@-])(?:{alternatives})(?!\w)")
        # tests/yaffo/routes and friends mirror the package but don't move, and /opt/yaffo is
        # a folder on the servers in deploy/.
        self.path_re = re.compile(rf"(?<![\w.-])(?<!tests/)(?<!/opt/)(?:{any_of(list(self.paths))})(?![\w-])")
        # "yaffo" / "static" and 'yaffo', 'static'
        self.segment_res = [(self._segments(src), Path(dst).parts) for src, dst in moves.items()]
        # utils/image.py on its own, usually in a comment. Only for names that disappear:
        # static/x.js and routes/x.py still read correctly inside web/.
        self.short = {s.removeprefix("yaffo/"): d.removeprefix("yaffo/") for s, d in {**gone, **bare}.items()}
        self.short_re = re.compile(rf"(?<![\w./-])(?:{any_of(list(self.short))})(?![\w-])")
        # utils.geo and compare_utils, in Python comments and docs. rope has done the code.
        self.dotted = {s.replace("/", "."): d.replace("/", ".") for s, d in self.short.items() if not s.endswith(".py")}
        if "yaffo/domain/compare_utils.py" in moves:
            self.dotted["compare_utils"] = "similarity"
        self.dotted_re = re.compile(rf"(?<![\w./-])(?:{any_of(list(self.dotted))})(?!\w)")
        # `path: routes/x.py` in the UI test specs is resolved from yaffo/.
        package_relative = {s.removeprefix("yaffo/"): d.removeprefix("yaffo/") for s, d in moves.items()}
        self.spec_paths = package_relative
        self.spec_path_re = re.compile(
            rf"(?m)^(\s*(?:- )?path:\s*[\"']?)({any_of(list(package_relative))})(?![\w-])")

    @staticmethod
    def _segments(src: str) -> re.Pattern[str]:
        first, *rest = Path(src).parts
        pattern = rf"(?P<q>[\"']){first}(?P=q)"
        for index, part in enumerate(rest):
            sep = r"(?P<sep>\s*[/,]\s*)" if index == 0 else r"(?P=sep)"
            pattern += rf"{sep}(?P=q){re.escape(part)}(?P=q)"
        # "tests" / "yaffo" / "utils" stays where it is.
        return re.compile(rf"(?<!\"tests\" / )(?<!'tests', )(?<!\"tests\", ){pattern}")

    def apply(self, name: str, text: str) -> tuple[str, int]:
        total = 0

        def run(pattern: re.Pattern[str], repl) -> None:
            nonlocal text, total
            text, count = pattern.subn(repl, text)
            total += count

        if name.startswith("yaffo_ui_tests/") and name.endswith((".yaml", ".md")):
            run(self.spec_path_re, lambda m: m[1] + self.spec_paths[m[2]])
        run(self.path_re, lambda m: self.paths[m[0]])
        run(self.module_re, lambda m: self.modules[m[0]])
        run(self.short_re, lambda m: self.short[m[0]])
        if name.endswith((".py", ".md")):
            run(self.dotted_re, lambda m: self.dotted[m[0]])
        for pattern, parts in self.segment_res:
            run(pattern, lambda m, parts=parts: m["sep"].join(f"{m['q']}{p}{m['q']}" for p in parts))
        return text, total


def replace_text(root: Path, moves: dict[str, str], report: Report) -> None:
    replacer = Replacer(moves)
    for name in project_files(root):
        if is_skipped(name) or name.endswith(LOCK_SUFFIX):
            continue
        text = read_text(root / name)
        if text is None:
            continue
        updated, count = replacer.apply(name, text)
        if count:
            write_text(root / name, updated)
            report.text_edits[name] = report.text_edits.get(name, 0) + count


# --- Edits that need more than a rename -------------------------------------------------

def edit(root: Path, name: str, pattern: str, repl: str, report: Report, *, count: int = 1) -> None:
    """Regex edit that must match exactly `count` times, so a changed file is noticed."""
    text = read_text(root / name)
    if text is None:
        raise MigrationError(f"{name}: not a text file")
    updated, found = re.subn(pattern, repl, text)
    if found != count:
        raise MigrationError(f"{name}: expected {count} match(es) of {pattern!r}, found {found}")
    write_text(root / name, updated)
    report.special_edits.append(f"{name} ({found})")


def special_edits_web(root: Path, report: Report) -> None:
    # Paths to static/ and templates/ built from a location in yaffo/. Either there is one
    # STATIC_DIR in common.py, or shared modules each still build their own.
    from_yaffo = r'(__file__\)[^\n]*?/ )(?<!"web" / )"(static|templates)"'
    static_dir = r'(?m)^(\s*STATIC_DIR\b[^\n]*?/ )"static"'
    common = (root / "yaffo/common.py").read_text(encoding="utf-8")
    has_static_dir = len(re.findall(r"(?m)^\s*STATIC_DIR\b[^=\n]*=", common))
    if has_static_dir:
        edit(root, "yaffo/common.py", static_dir, r'\1"web" / "static"', report, count=has_static_dir)
    found = 0
    for name in project_files(root):
        if not name.endswith(".py") or name.startswith("scripts/refactor/"):
            continue
        # In tests only `yaffo.__file__` is a location inside yaffo/.
        pattern = from_yaffo if name.startswith("yaffo/") else r"(yaffo\." + from_yaffo[1:]
        text = read_text(root / name) or ""
        matches = [m for m in re.finditer(pattern, text)]
        if matches:
            edit(root, name, pattern, r'\1"web" / "\2"', report, count=len(matches))
            found += name.startswith("yaffo/")
    if not has_static_dir and not found:
        raise MigrationError("no STATIC_DIR in yaffo/common.py and no static path built from __file__")

    # Moved one folder down, but it still means the yaffo package.
    edit(root, "yaffo/web/doc_observer.py",
         r"(?m)^_PACKAGE_ROOT = Path\(__file__\)\.resolve\(\)\.parent {4}",
         "_PACKAGE_ROOT = Path(__file__).resolve().parents[1]", report)
    # Maps a /static/... URL back to its source file.
    edit(root, "yaffo_ui_tests/lib/user_doc_automation/observe.ts",
         r"`yaffo\$\{url\.pathname\}`", "`yaffo/web${url.pathname}`", report)
    edit(root, "yaffo_ui_tests/lib/user_doc_automation/generate.ts",
         r"(\$\{options\.appRoot\}/)(routes|templates|static)/", r"\1web/\2/", report, count=3)
    edit(root, "pyproject.toml", r'(?m)^(    ")(static|templates)/', r"\1web/\2/", report, count=2)


def special_edits_packages(root: Path, report: Report) -> None:
    edit(root, "pyproject.toml", r'(?m)^(    ")utils/clip_tokenizer/', r"\1labeling/clip_tokenizer/", report)


def special_edits_finish(root: Path, report: Report) -> None:
    """Nothing beyond the renames."""


def special_edits_lib(root: Path, report: Report) -> None:
    # One folder further down, but still the repo root and the yaffo package.
    edit(root, "yaffo/lib/common.py", r"(BUNDLE_ROOT = Path\(__file__\)\.resolve\(\)\.)parents\[1\]",
         r"\1parents[2]", report)
    edit(root, "yaffo/lib/common.py", r'(Path\(__file__\)\.resolve\(\)\.)parent( / "resources")',
         r"\1parents[1]\2", report)
    edit(root, "yaffo/lib/automation/sandbox/starlark_runner.py",
         r"(Path\(__file__\)\.resolve\(\)\.)parents\[3\]", r"\1parents[4]", report)
    edit(root, "pyproject.toml", r'(?m)^(    ")(site_agents|sync|labeling)/', r"\1lib/\2/", report, count=4)


SPECIAL_EDITS = {"web": special_edits_web, "packages": special_edits_packages,
                 "finish": special_edits_finish, "lib": special_edits_lib}
HANDLED_FILE_PATHS = {"yaffo/web/doc_observer.py", "yaffo/labeling/clip_tokenizer/tokenizer.py"}


# --- Doc screenshot lock files ----------------------------------------------------------

def lock_files(root: Path) -> list[Path]:
    return [root / n for n in project_files(root) if n.endswith(LOCK_SUFFIX)]


def fresh_lock_entries(root: Path) -> dict[Path, set[str]]:
    """Per lock file, the sources whose recorded hash matches their content right now."""
    fresh = {}
    for path in lock_files(root):
        hashes = json.loads(path.read_text(encoding="utf-8")).get("dependencyHashes", {})
        fresh[path] = {name for name, value in hashes.items() if value and value == sha256(root / name)}
    return fresh


def dump_lock(lock: dict) -> str:
    # Same bytes as JSON.stringify(lock, null, 4) + "\n" in yaffo_ui_tests.
    return json.dumps(lock, indent=4, ensure_ascii=False) + "\n"


def update_locks(root: Path, moves: dict[str, str], fresh: dict[Path, set[str]], report: Report) -> None:
    for path, matched in fresh.items():
        original = path.read_text(encoding="utf-8")
        lock = json.loads(original)
        if dump_lock(lock) != original:
            raise MigrationError(f"{path.relative_to(root)}: would not survive being rewritten")
        for kind in ("static", "templates", "routes"):
            names = lock.get("observed", {}).get(kind)
            if names is not None:
                lock["observed"][kind] = sorted(new_path(n, moves) for n in names)
        hashes = {}
        for name, value in lock.get("dependencyHashes", {}).items():
            renamed = new_path(name, moves)
            report.lock_renamed += renamed != name
            if name in matched:
                # It matched before, and this script is all that has touched it since.
                current = sha256(root / renamed)
                if current is None:
                    raise MigrationError(f"{path.name}: {renamed} is missing after the move")
                report.lock_recomputed += current != value
                value = current
            else:
                report.lock_stale[renamed] += 1
            hashes[renamed] = value
        if "dependencyHashes" in lock:
            lock["dependencyHashes"] = dict(sorted(hashes.items()))
        write_text(path, dump_lock(lock))


# --- Running a plan ---------------------------------------------------------------------

def check_ready(root: Path, moves: dict[str, str]) -> None:
    missing = [s for s in moves if not (root / s).exists()]
    taken = [d for d in moves.values() if (root / d).exists()]
    if missing or taken:
        raise MigrationError(
            f"this plan doesn't fit the tree (already applied, or files changed?)\n"
            f"  missing: {missing}\n  already there: {taken}")


def remove_leftover_folder(root: Path, folder: str, report: Report) -> None:
    """Remove an emptied folder. Even a stray __pycache__ would keep it importable."""
    path = root / folder
    if not path.exists():
        return
    init = path / "__init__.py"
    if init.exists() and not init.read_text().strip():
        init.unlink()
    for cache in path.rglob("__pycache__"):
        shutil.rmtree(cache)
    (path / ".DS_Store").unlink(missing_ok=True)
    rest = sorted(str(p.relative_to(root)) for p in path.rglob("*") if p.is_file())
    if rest:
        report.warnings.append(f"{folder}/ still holds files the plan doesn't list: {', '.join(rest)}")
    else:
        shutil.rmtree(path)


def run_plan(root: Path, plan: str, report: Report) -> None:
    moves = PLANS[plan]
    fresh = fresh_lock_entries(root)
    report.lock_stale = defaultdict(int)  # the previous plan's, under older names
    moved_files = [n for n in project_files(root) if new_path(n, moves) != n]
    report.moved += len(moved_files)

    imports = import_table(root)
    if plan not in PLANS_WITHOUT_ROPE:
        rewrite_local_imports(root, moves)
    move_python(root, moves, use_rope=plan not in PLANS_WITHOUT_ROPE)
    for src, dst in moves.items():
        if src in DATA_FOLDERS:
            shutil.move(root / src, root / dst)
        # rope leaves __pycache__ behind when it is ignored.
        elif not src.endswith(".py"):
            remove_leftover_folder(root, src, report)
    for folder in REMOVED_FOLDERS[plan]:
        remove_leftover_folder(root, folder, report)

    SPECIAL_EDITS[plan](root, report)
    replace_text(root, moves, report)
    check_same_imports(root, moves, imports)
    if plan == "web":
        (root / "yaffo/app.py").write_text(APP_SHIM)
    if plan == "finish":
        (root / "yaffo/launcher.py").write_text(LAUNCHER_SHIM)
    update_locks(root, moves, fresh, report)

    for name in moved_files:
        target = new_path(name, moves)
        if not (root / target).is_file():
            raise MigrationError(f"{name} did not arrive at {target}")
        if target.endswith(".py") and target not in HANDLED_FILE_PATHS and "__file__" in (root / target).read_text():
            report.warnings.append(f"{target} moved and uses __file__: check the path it builds")
    check_imports(root, moves)


def import_table(root: Path) -> dict[str, set[tuple[str, bool]]]:
    """Per Python file: everything it imports, and whether that happens inside a function."""
    table: dict[str, set[tuple[str, bool]]] = {}

    def visit(node: ast.AST, local: bool, package: list[str], found: set[tuple[str, bool]]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Import):
                found.update((alias.name, local) for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                base = package[:len(package) - child.level + 1] if child.level else []
                module = ".".join([*base, *([child.module] if child.module else [])])
                found.update((f"{module}.{alias.name}", local) for alias in child.names)
            inside = local or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            visit(child, inside, package, found)

    for name in project_files(root):
        if name.endswith(".py"):
            found = table[name] = set()
            visit(ast.parse((root / name).read_bytes(), name), False, list(Path(name).parent.parts), found)
    return table


def check_same_imports(root: Path, moves: dict[str, str], before: dict[str, set[tuple[str, bool]]]) -> None:
    """Fail unless every file imports what it did before, apart from the renames."""
    renames = sorted(((module_name(s), module_name(d)) for s, d in moves.items() if is_python_move(s)),
                     key=lambda pair: len(pair[0]), reverse=True)

    def renamed(target: str) -> str:
        for old, new in renames:
            if target == old or target.startswith(old + "."):
                return new + target[len(old):]
        return target

    after = import_table(root)
    problems = []
    for name, imports in before.items():
        if name in {f"{folder}/__init__.py" for folder in GONE_FOLDERS}:
            continue
        expected = {(renamed(target), local) for target, local in imports}
        actual = after.get(new_path(name, moves), set())
        if expected != actual:
            problems.append(f"{new_path(name, moves)}: lost {sorted(expected - actual)}, "
                            f"gained {sorted(actual - expected)}")
    if problems:
        raise MigrationError("imports changed by more than the renames:\n  " + "\n  ".join(problems))


def check_imports(root: Path, moves: dict[str, str]) -> None:
    """Fail if any import still names an old module."""
    old = {module_name(s) for s in moves if is_python_move(s)} - {"yaffo.app"}
    old |= {f.replace("/", ".") for f in GONE_FOLDERS if not (root / f).exists()}
    stale = []
    for name in project_files(root):
        if not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse((root / name).read_bytes(), name)):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
                if node.module == "yaffo.app" and name != "yaffo/app.py" and "yaffo/app.py" in moves:
                    stale.append(f"{name}:{node.lineno} yaffo.app")
            else:
                continue
            stale += [f"{name}:{node.lineno} {n}" for n in names
                      if any(n == o or n.startswith(o + ".") for o in old)]
    if stale:
        raise MigrationError("imports of old modules remain:\n  " + "\n  ".join(sorted(set(stale))))


# --- What is left for a person ----------------------------------------------------------

def leftovers(root: Path, plans: list[str]) -> tuple[dict[str, list[str]], dict[str, list[str]], dict[str, int]]:
    """(full old names, short forms such as `utils.geo`, counts in files skipped on purpose)."""
    moves = {s: d for plan in plans for s, d in PLANS[plan].items()}
    tops = {s.split("/")[1].removesuffix(".py") for s in moves if s.count("/") == 1} - {"app"}
    if "packages" in plans:
        tops |= {"utils", "domain"}
    if "finish" in plans:
        tops |= {"background_tasks"}
    folders = sorted(t for t in tops if f"yaffo/{t}.py" not in moves)
    names = any_of(sorted(tops))
    full = re.compile(
        rf"(?<![\w.@-])(?<!tests/)yaffo/(?:{names})(?![\w-])"
        rf"|(?<![\w./@-])yaffo\.(?:{names})(?![\w-])"
        rf"|[\"']yaffo[\"']\s*[/,]\s*[\"'](?:{names})(?:\.py)?[\"']"
        rf"|from yaffo import [^\n]*\b(?:{names})\b"
        r"|(?<![\w./@-])yaffo\.app(?=:create_app|\.[a-z]+_|\s+import\b)|(?<![\w.-])(?<!tests/)yaffo/app\.py"
        r"|[\"']yaffo\.app[\"']")
    stems = [Path(s).stem for s in moves if s.count("/") > 1]
    renamed = [Path(s).stem for s, d in moves.items() if Path(s).stem != Path(d).stem
               and Path(s).stem not in {"time", "settings", "geo"}]
    short_forms = [rf"(?<![\w./-])(?:{any_of(folders)})/",
                   rf"[├└]── (?:{any_of(sorted(tops))})(?:/|\.py)"]
    if stems:
        short_forms.append(rf"(?<![\w./-])(?:utils|domain)\.(?:{any_of(stems)})(?!\w)")
    if renamed:
        short_forms.append(rf"(?<![\w-])(?:{any_of(renamed)})(?!\w)")
    short = re.compile("|".join(short_forms))

    full_hits, short_hits, skipped = defaultdict(list), defaultdict(list), defaultdict(int)
    for name in project_files(root):
        if name == "yaffo/app.py" or name.startswith("scripts/refactor/"):
            continue
        text = read_text(root / name)
        if text is None:
            continue
        if is_skipped(name):
            if count := len(full.findall(text)):
                skipped[name] = count
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if match := (full.search(line) or short.search(line)):
                start = max(0, match.start() - 60)
                shown = f"{number}: {line[start:match.end() + 80].strip()}"
                (full_hits if full.search(line) else short_hits)[name].append(shown)
    return full_hits, short_hits, skipped


def print_group(title: str, hits: dict[str, list[str]]) -> None:
    print(f"\n{title}: {sum(map(len, hits.values()))} lines in {len(hits)} files")
    for name, lines in hits.items():
        print(f"  {name}")
        for line in lines:
            print(f"    {line}")


def print_report(root: Path, plans: list[str], report: Report) -> None:
    print(f"Moved {report.moved} files. Text replacements: "
          f"{sum(report.text_edits.values())} in {len(report.text_edits)} files.")
    print("Special edits: " + ", ".join(report.special_edits))
    print(f"Lock files: {report.lock_renamed} keys renamed, {report.lock_recomputed} hashes recomputed, "
          f"{sum(report.lock_stale.values())} were already stale and stay so:")
    for name, count in sorted(report.lock_stale.items()):
        print(f"  {name} (in {count} lock files)")
    print("\ngit's view: " + git(root, "diff", "--cached", "-M", "--shortstat").strip())
    summary = git(root, "diff", "--cached", "-M", "--summary").splitlines()
    unpaired = [line.strip() for line in summary if line.startswith((" delete mode", " create mode"))]
    print(f"Renames detected: {sum(line.startswith(' rename') for line in summary)}. Not paired:")
    for line in unpaired:
        print(f"  {line}")

    full, short, skipped = leftovers(root, plans)
    print_group("Old names still mentioned (fix by hand)", full)
    print_group("Short forms, possibly fine as they are", short)
    print(f"\nSkipped on purpose: {sum(skipped.values())} mentions in {len(skipped)} files")
    for name, count in skipped.items():
        print(f"  {name}: {count}")
    if report.warnings:
        print("\nWARNINGS")
        for warning in report.warnings:
            print(f"  {warning}")


def run(root: Path, plans: list[str]) -> None:
    report = Report()
    for plan in plans:
        check_ready(root, PLANS[plan])
        run_plan(root, plan, report)
    git(root, "add", "-A")
    print_report(root, plans, report)


def dry_run(plans: list[str], keep: bool) -> None:
    """Do the real thing on a copy of the tracked files, so the report is the real one."""
    folder = Path(tempfile.mkdtemp(prefix="yaffo-move-")).resolve()
    copy = folder / "yaffo-copy"
    try:
        for name in git(REPO, "ls-files", "-z").split("\0"):
            if name and (REPO / name).is_file():
                (copy / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / name, copy / name)
        git(copy, "init", "-q")
        git(copy, "add", "-A", "-f")
        git(copy, "-c", "user.name=dry-run", "-c", "user.email=dry-run@localhost", "-c", "commit.gpgsign=false",
            "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "before")
        run(copy, plans)
        print("\nDry run: nothing was changed. Use --apply to do it.")
        if keep:
            print(f"The result is in {copy}")
    finally:
        if not keep:
            shutil.rmtree(folder)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("plans", nargs="+", choices=PLAN_ORDER)
    parser.add_argument("--apply", action="store_true", help="change this checkout (default: dry run)")
    parser.add_argument("--keep", action="store_true", help="keep the dry run's copy, to look at")
    args = parser.parse_args()
    plans = [p for p in PLAN_ORDER if p in args.plans]
    if args.apply and (status := git(REPO, "status", "--porcelain")):
        print(f"error: the working tree is not clean, so nothing was changed:\n{status}", file=sys.stderr)
        return 1
    try:
        if args.apply:
            run(REPO, plans)
        else:
            dry_run(plans, args.keep)
    except MigrationError as error:
        print(f"error: {error}", file=sys.stderr)
        if args.apply and git(REPO, "status", "--porcelain"):
            # The tree was clean at the start, so everything in it now is this script's.
            print("The move stopped partway. `git reset --hard && git clean -fd` undoes it.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

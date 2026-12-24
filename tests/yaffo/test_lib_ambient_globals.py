"""Keeps Flask's ambient globals out of `yaffo.lib`.

Code in `lib` loads in every process, and only the web app has an app context. Code that
looks up `db.session` or `current_app` works there and fails in a worker or the watcher,
so `lib` takes a session or a value as a parameter instead. See "Dependency Injection" in
docs/development/coding-standards.md.
"""
import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

LIB = Path(__file__).resolve().parents[2] / "yaffo" / "lib"
FLASK_GLOBALS = {"current_app", "g", "has_app_context", "has_request_context", "request", "session"}

# Modules that still use one. This only shrinks: don't add to it.
KNOWN_EXCEPTIONS = {
    "distance_units.py": {"db.session"},
    "i18n.py": {"db.session", "flask.has_request_context", "flask.request"},
    "runtime_mode.py": {"flask.current_app", "flask.has_app_context"},
    "site_agents/assistant/settings.py": {"db.session"},
    "site_agents/llm_config.py": {"db.session"},
    "sync/peer_client.py": {"flask.current_app", "flask.has_app_context"},
    "themes.py": {"db.session"},
}


def _ambient_globals(source: str) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "flask":
            found |= {f"flask.{alias.name}" for alias in node.names if alias.name in FLASK_GLOBALS}
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if (node.value.id, node.attr) == ("db", "session"):
                found.add("db.session")
            elif node.value.id == "flask" and node.attr in FLASK_GLOBALS:
                found.add(f"flask.{node.attr}")
    return found


def _in_lib() -> dict[str, set[str]]:
    found = {
        path.relative_to(LIB).as_posix(): _ambient_globals(path.read_text(encoding="utf-8"))
        for path in LIB.rglob("*.py")
    }
    return {name: names for name, names in found.items() if names}


def test_lib_uses_no_new_ambient_globals() -> None:
    new = {
        name: sorted(extra) for name, names in _in_lib().items()
        if (extra := names - KNOWN_EXCEPTIONS.get(name, set()))
    }
    assert not new, (
        f"yaffo/lib code uses globals that exist only in the web app: {new}\n"
        "Take a Session or a plain value as a parameter instead. Routes pass db.session; tasks "
        "pass a session from task.session_factory."
    )


def test_known_exceptions_still_occur() -> None:
    found = _in_lib()
    stale = {
        name: sorted(gone) for name, names in KNOWN_EXCEPTIONS.items()
        if (gone := names - found.get(name, set()))
    }
    assert not stale, f"No longer used, so delete these from KNOWN_EXCEPTIONS: {stale}"


@pytest.mark.parametrize("source, expected", [
    ("from yaffo.lib.db import db\ndb.session.commit()", {"db.session"}),
    ("def f():\n    from flask import current_app, abort", {"flask.current_app"}),
    ("import flask\nflask.request.args", {"flask.request"}),
    ("def f(session):\n    session.commit()  # not db.session", set()),
    ("from flask import url_for", set()),
])
def test_finds_ambient_globals(source: str, expected: set[str]) -> None:
    assert _ambient_globals(source) == expected

"""Shared fixtures for Flask route tests.

Each test gets the real application wired up by `create_app()` but pointed at a
fresh, throwaway SQLite database (create_app otherwise targets the production
app.db), so route tests are isolated and order-independent. Secrets and API keys are
in memory: a test never sees the ones on this machine.
"""
from dataclasses import replace

import pytest

from tests.yaffo.fakes import NORMAL_MODE
from yaffo.web.app import create_app
from yaffo.lib.db import db
from yaffo.lib.common import DATA_DIR
from yaffo.lib.data_dir import DataDir
from yaffo.lib.secrets import InMemorySecrets
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.trash import no_trash
from yaffo.web.services import build_web_services


@pytest.fixture
def secrets() -> InMemorySecrets:
    """What the app keeps its secrets in, instead of the keychain."""
    return InMemorySecrets()


@pytest.fixture
def api_keys(secrets) -> ApiKeys:
    """No keys, so a route never starts a generation. A test that needs one sets it."""
    return ApiKeys(secrets, {})


@pytest.fixture
def app(tmp_path, secrets, api_keys):
    services = replace(build_web_services(DataDir(root=tmp_path, assets=DATA_DIR.assets), NORMAL_MODE),
                       secrets=secrets, api_keys=api_keys, trash=no_trash)
    application = create_app(db_path=tmp_path / "test.db", config={"TESTING": True}, services=services)
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture(autouse=True)
def queue_store(tmp_path, monkeypatch):
    """A throwaway task queue for routes that read it (the assistant poll, Run now's
    file-sync check), so tests never open the real per-user queue.db."""
    from yaffo.taskq.store import Store
    store = Store(str(tmp_path / "queue.db"))
    monkeypatch.setattr("yaffo.web.routes.assistant._queue_store", lambda: store)
    monkeypatch.setattr("yaffo.web.routes.utilities.automations._queue_store", lambda: store)
    return store


@pytest.fixture
def client(app):
    return app.test_client()

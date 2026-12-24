import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from yaffo.lib.db import db
from yaffo.lib.db.models import ApplicationSettings
from yaffo.lib.db.repositories import settings_repository
from yaffo.lib.db.repositories.settings_repository import Setting

pytestmark = pytest.mark.unit

LIMIT: Setting[int] = Setting("limit", "int", default=5, parse=int, serialize=str)


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _read(engine):
    with Session(engine) as session:
        return settings_repository.get(session, LIMIT)


def test_unsaved_setting_has_its_default(engine):
    assert _read(engine) == 5


def test_saved_value_is_committed_and_typed(engine):
    with Session(engine) as session:
        settings_repository.save(session, LIMIT, 7)
        settings_repository.save(session, LIMIT, 8)

    assert _read(engine) == 8
    with Session(engine) as session:
        row = session.query(ApplicationSettings).one()
        assert (row.name, row.type, row.value) == ("limit", "int", "8")


@pytest.mark.parametrize("value", [None, "many"])
def test_missing_or_unreadable_value_has_the_default(engine, value):
    with Session(engine) as session:
        session.add(ApplicationSettings(name="limit", type="int", value=value))
        session.commit()

    assert _read(engine) == 5


def test_clear_restores_the_default_and_leaves_other_settings(engine):
    with Session(engine) as session:
        session.add(ApplicationSettings(name="other", type="int", value="1"))
        settings_repository.save(session, LIMIT, 7)
        settings_repository.clear(session, LIMIT)

    assert _read(engine) == 5
    with Session(engine) as session:
        assert [row.name for row in session.query(ApplicationSettings)] == ["other"]

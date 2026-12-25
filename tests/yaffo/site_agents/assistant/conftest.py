import pytest

from tests.yaffo.fakes import web_test_services
from yaffo.web.app import create_app
from yaffo.lib.db import db


@pytest.fixture
def app(tmp_path):
    application = create_app(db_path=tmp_path / "test.db", services=web_test_services(tmp_path), config={"TESTING": True})
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()

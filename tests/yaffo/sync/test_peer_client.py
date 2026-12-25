"""PeerClient: HTTP discovery through the web heartbeat, the in-process transport
through the real internal routes, and error mapping."""
import json
import time

import pytest

from yaffo.web.app import create_app
from yaffo.web.services import peer_transport
from yaffo.lib.db import db
from yaffo.lib.sync.peer_client import PeerClient, PeerClientError, http_transport, in_process_transport
from tests.yaffo.fakes import data_folder, web_test_services

pytestmark = pytest.mark.unit


def test_no_heartbeat_means_offline(tmp_path):
    client = PeerClient(http_transport(data_dir=data_folder(tmp_path)))
    with pytest.raises(PeerClientError) as caught:
        client.status()
    assert caught.value.code == "peer_offline"


def test_a_stale_heartbeat_means_offline(tmp_path):
    (tmp_path / "web_status.json").write_text(json.dumps({
        "pid": 1, "started_at": 0, "beat_at": time.time() - 600, "healthy": True,
        "extra": {"internal_api": {"port": 5001, "version": 1}},
    }))
    with pytest.raises(PeerClientError) as caught:
        PeerClient(http_transport(data_dir=data_folder(tmp_path))).status()
    assert caught.value.code == "peer_offline"


def test_a_refused_connection_means_offline(tmp_path):
    (tmp_path / "web_status.json").write_text(json.dumps({
        "pid": 1, "started_at": 0, "beat_at": time.time(), "healthy": True,
        "extra": {"internal_api": {"port": 1, "version": 1}},
    }))
    with pytest.raises(PeerClientError) as caught:
        PeerClient(http_transport(data_dir=data_folder(tmp_path))).status()
    assert caught.value.code == "peer_offline"


@pytest.fixture
def app(tmp_path):
    application = create_app(db_path=tmp_path / "client.db", services=web_test_services(tmp_path), config={"TESTING": True})
    with application.app_context():
        db.create_all()
    return application


def test_in_process_calls_go_through_the_real_routes(app):
    client = PeerClient(in_process_transport(app))
    assert client.status() == {"available": False, "device_id": None, "hub_connected": False, "version": 1}
    with pytest.raises(PeerClientError) as caught:
        client.devices()
    assert caught.value.code == "engine_unavailable"


def test_a_route_reaches_the_engine_in_its_own_process(app):
    with app.app_context():
        client = PeerClient(peer_transport())
    assert client.status()["available"] is False  # no heartbeat, so HTTP would say peer_offline

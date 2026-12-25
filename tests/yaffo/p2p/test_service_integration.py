"""The Phase 2 exit-criteria test: two full Yaffo instances (two create_apps,
separate databases and identities) plus a local hub on loopback — pair, call
(relay + direct upgrade), presence, revocation, and re-pairing, end to end
through the P2PService facade the Flask routes will use."""
import asyncio
import hashlib
import re
import socket
import threading
import time

import pytest

from tests.yaffo.fakes import NORMAL_MODE, web_test_services
from yaffo.web.app import create_app
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    GRANT_SCOPE_ALBUM,
    GRANT_SCOPE_MEDIA_DIR,
    MEDIA_TYPE_PHOTO,
    MediaItem,
    SYNC_HANDLER_PEER_SOURCE,
    SyncAdapter,
    TRUST_STATE_REVOKED,
    TRUST_STATE_TRUSTED,
)
from yaffo.lib.db.repositories import album_repository, media_dir_repository, p2p_repository
from yaffo.p2p.identity import InMemorySecretStore
from yaffo.p2p.lan_discovery import LanCandidate
from yaffo.p2p.pairing import PairingError
from yaffo.p2p.service import P2PService, P2PServiceError
from yaffo.p2p.signaling import CallError
from yaffo.lib.sync import setup as sync_setup
from yaffo.lib.common import DATA_DIR
from yaffo.lib.sync.peer_client import in_process_transport
from yaffo.lib.trash import no_trash
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.sync.engine import run_sync
from yaffo.lib.sync.run_common import RunContext
from yaffo.lib import job_codes as codes
from yaffo.lib.secrets import InMemorySecrets

pytestmark = pytest.mark.integration


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeLanDiscovery:
    def __init__(self):
        self.candidates = {}
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def candidate_for(self, device_id):
        return self.candidates.get(device_id)

    def reachable_device_ids(self):
        return set(self.candidates)

    def mark_reachable(self, device_id):
        candidate = self.candidates.get(device_id)
        if candidate is not None:
            self.candidates[device_id] = LanCandidate(
                candidate.device_id,
                candidate.host,
                candidate.port,
                candidate.name,
                time.monotonic(),
            )


def _make_instance(tmp_path, name, hub_url, lan_discovery=None):
    app = create_app(db_path=tmp_path / f"{name}.db", services=web_test_services(tmp_path), config={"TESTING": True})
    with app.app_context():
        db.create_all()
    port = _free_udp_port()
    lan_discovery = lan_discovery or FakeLanDiscovery()
    service = P2PService(
        app,
        hub_url=hub_url,
        quic_port=port,
        bind_host="127.0.0.1",
        identity_store=InMemorySecretStore(),
        run_mode=NORMAL_MODE,
        lan_discovery_factory=lambda _identity, _port, _bind_host: lan_discovery,
    )
    service.start()
    app.extensions["p2p_service"] = service  # what entrypoints/web.py does in production
    return app, service


@pytest.fixture
def two_devices(tmp_path, loopback_hub):
    app_a, service_a = _make_instance(tmp_path, "a", loopback_hub.url)
    app_b, service_b = _make_instance(tmp_path, "b", loopback_hub.url)
    try:
        yield (app_a, service_a), (app_b, service_b)
    finally:
        service_a.stop()
        service_b.stop()
        for app in (app_a, app_b):
            with app.app_context():
                db.session.remove()


def _known_device(app, device_id):
    with app.app_context():
        device = p2p_repository.get_known_device(db.session, device_id)
        if device is None:
            return None
        return {
            "trust_state": device.trust_state,
            "pubkey": device.pubkey,
            "display_name": device.display_name,
            "last_seen_at": device.last_seen_at,
        }


def _pair(service_a, service_b):
    code = service_a.peering.generate_pairing_code()
    return service_b.peering.send_accept_pairing_code(code.encode())


def test_mutual_peer_import_links_existing_photos_without_pulling(two_devices, tmp_path, monkeypatch):
    (app_a, service_a), (app_b, service_b) = two_devices
    _pair(service_a, service_b)
    content = b"the same photo on both devices"
    sha1 = hashlib.sha1(content).hexdigest()
    libraries = {}
    for name, app in (("a", app_a), ("b", app_b)):
        root = tmp_path / f"library-{name}"
        root.mkdir()
        photo = root / "same.jpg"
        photo.write_bytes(content)
        with app.app_context():
            media_dir = media_dir_repository.add_media_dir(db.session, str(root))
            db.session.add(MediaItem(full_file_path=str(photo), media_type=MEDIA_TYPE_PHOTO, sha1=sha1))
            db.session.add(SyncAdapter(id=3, slug="builtin.peer_source", name="Paired device", role="source",
                                       provider="peer", is_preset=True, handler=SYNC_HANDLER_PEER_SOURCE,
                                       grants=[], doc_domains=[]))
            db.session.commit()
            libraries[name] = (root, media_dir.id)

    sync_ids = {}
    for name, app, other in (("a", app_a, service_b), ("b", app_b, service_a)):
        other_name = "b" if name == "a" else "a"
        with app.app_context():
            p2p_repository.create_grant(db.session, NORMAL_MODE, other.identity.device_id, GRANT_SCOPE_MEDIA_DIR,
                                        media_dir_id=libraries[name][1])
            sync = sync_setup.create_sync(db.session, f"From {other_name}", 3)
            sync_setup.set_import_root(db.session, sync, libraries[name][1], f"Imports/From {other_name}")
            sync_setup.set_options(db.session, sync, {
                "device": {"id": other.identity.device_id, "label": other_name},
                "scope": {"id": f"media_dir:{libraries[other_name][1]}", "label": other_name},
            })
            sync_setup.turn_on(db.session, sync)
            sync_ids[name] = sync.id

    def unexpected_pull(*args, **kwargs):
        pytest.fail("a photo already present on both devices must not be pulled")

    monkeypatch.setattr(service_a.peer_api, "start_pull", unexpected_pull)
    monkeypatch.setattr(service_b.peer_api, "start_pull", unexpected_pull)
    for name, app in (("a", app_a), ("b", app_b)):
        with app.app_context():
            result = run_sync(db.session, sync_ids[name], RunContext(
                exiftool=ExifTool(DATA_DIR.assets), secrets=InMemorySecrets(), peer_transport=in_process_transport(app),
                trash=no_trash,
                scratch_dir=tmp_path))
            assert result.outcome == codes.OUTCOME_SYNC_IMPORTED
            assert result.params["linked"] == 1 and result.params["imported"] == 0
        assert not list((libraries[name][0] / "Imports").rglob("*.jpg"))


def test_pairing_and_calls_use_lan_when_hub_is_unreachable(tmp_path):
    hub_url = f"ws://127.0.0.1:{_free_tcp_port()}"
    lan_a = FakeLanDiscovery()
    lan_b = FakeLanDiscovery()
    app_a, service_a = _make_instance(tmp_path, "a", hub_url, lan_discovery=lan_a)
    app_b, service_b = _make_instance(tmp_path, "b", hub_url, lan_discovery=lan_b)
    try:
        id_a = service_a.identity.device_id
        id_b = service_b.identity.device_id
        lan_a.candidates[id_b] = LanCandidate(id_b, "127.0.0.1", service_b._quic_port, "b", time.monotonic())
        lan_b.candidates[id_a] = LanCandidate(id_a, "127.0.0.1", service_a._quic_port, "a", time.monotonic())
        initial_b_candidate_updated_at = lan_b.candidates[id_a].updated_at

        result = _pair(service_a, service_b)

        assert result["peer_device_id"] == id_a
        assert result["via"] == "local"
        assert _known_device(app_a, id_b)["trust_state"] == TRUST_STATE_TRUSTED
        assert _known_device(app_b, id_a)["trust_state"] == TRUST_STATE_TRUSTED
        report = service_b.call(id_a)
        assert report["path"] == "local"
        assert report["relay"] is None
        assert report["response"]["type"] == "pong"
        assert lan_b.candidates[id_a].updated_at > initial_b_candidate_updated_at
        assert service_b.local_device_ids() == {id_a}
    finally:
        service_a.stop()
        service_b.stop()
        with app_a.app_context():
            db.session.remove()
        with app_b.app_context():
            db.session.remove()


def test_pair_call_revoke_end_to_end(two_devices, loopback_hub):
    (app_a, service_a), (app_b, service_b) = two_devices
    id_a = service_a.identity.device_id
    id_b = service_b.identity.device_id

    # --- pairing: the confirm rides the relay-first flow. It deliberately
    # skips the punch/direct upgrade because the one-shot trust exchange is
    # complete once the relay response lands.
    result = _pair(service_a, service_b)
    assert result["peer_device_id"] == id_a
    assert result["via"] == "relay"

    # Both sides recorded the other as trusted, with the right pubkeys.
    row_b_on_a = _known_device(app_a, id_b)
    row_a_on_b = _known_device(app_b, id_a)
    assert row_b_on_a["trust_state"] == TRUST_STATE_TRUSTED
    assert row_b_on_a["pubkey"] == service_b.identity.public_key_b64
    assert row_a_on_b["trust_state"] == TRUST_STATE_TRUSTED
    assert row_a_on_b["pubkey"] == service_a.identity.public_key_b64

    # --- presence: both hold open hub WebSockets, so each sees the other
    # online (a set, not None — None would mean "hub unreachable").
    assert id_b in service_a.connected_device_ids()
    assert id_a in service_b.connected_device_ids()

    # --- a relay-first call with the hole-punch upgrade (loopback: lands).
    report = service_b.call(id_a)
    assert report["relay"]["ok"] is True
    assert report["punch"]["ok"] is True
    assert report["direct"]["ok"] is True
    assert report["path"] == "direct"
    assert report["response"]["type"] == "pong"
    # A successful exchange is liveness evidence.
    assert _known_device(app_b, id_a)["last_seen_at"] is not None

    # An interactive request skips the punch wait entirely.
    report = service_b.call(id_a, attempt_upgrade=False)
    assert report["path"] == "relay"
    assert report["punch"] is None

    # --- completed calls close their relay sessions (BYE), so bursts of
    # short calls never pile up against the hub's per-device session cap.
    deadline = time.time() + 2
    while time.time() < deadline and loopback_hub.relay._sessions:
        time.sleep(0.05)
    assert loopback_hub.relay._sessions == {}

    # --- revocation: A flips its local trust store (the enforcement) and
    # the signed courtesy notice flips B's row for A to revoked.
    outcome = service_a.peering.send_revoke_peer(id_b)
    assert outcome["peer_notified"] is True
    assert _known_device(app_a, id_b)["trust_state"] == TRUST_STATE_REVOKED

    deadline = time.time() + 5
    while time.time() < deadline:
        row = _known_device(app_b, id_a)
        if row["trust_state"] == TRUST_STATE_REVOKED:
            break
        time.sleep(0.1)
    assert _known_device(app_b, id_a)["trust_state"] == TRUST_STATE_REVOKED

    # --- re-pairing (fresh code = fresh human consent) heals both sides.
    result = _pair(service_a, service_b)
    assert result["peer_device_id"] == id_a
    assert _known_device(app_a, id_b)["trust_state"] == TRUST_STATE_TRUSTED
    assert _known_device(app_b, id_a)["trust_state"] == TRUST_STATE_TRUSTED


def test_concurrent_calls_to_the_same_peer_all_succeed(two_devices):
    """The remote gallery loads several previews in parallel, so a burst of
    concurrent relay calls to ONE peer must all complete. Regression test for
    the answer-socket collision: the relay tells session sides apart by
    source address, so a callee answering every call from its single server
    socket cross-wires concurrent sessions (only the last-HELLO'd one gets
    its return traffic; the rest time out)."""
    from concurrent.futures import ThreadPoolExecutor

    (_app_a, service_a), (_app_b, service_b) = two_devices
    _pair(service_a, service_b)
    id_a = service_a.identity.device_id

    with ThreadPoolExecutor(max_workers=6) as pool:
        reports = list(pool.map(lambda _: service_b.call(id_a, attempt_upgrade=False), range(6)))

    assert all(report["response"]["type"] == "pong" for report in reports)
    assert all(report["path"] == "relay" for report in reports)


def test_pairing_code_is_single_use(two_devices):
    (_, service_a), (_, service_b) = two_devices
    code = service_a.peering.generate_pairing_code().encode()
    service_b.peering.send_accept_pairing_code(code)
    with pytest.raises(CallError, match="already-used"):
        service_b.peering.send_accept_pairing_code(code)


def test_tampered_code_grants_no_trust(two_devices):
    """A code whose device_id was swapped fails the self-authenticating-ID
    check before anything is dialed (and the cert pin would catch it later
    even if it weren't)."""
    import base64
    import json

    (app_a, service_a), (app_b, service_b) = two_devices
    code = service_a.peering.generate_pairing_code().encode()
    decoded = json.loads(base64.urlsafe_b64decode(code))
    decoded["device_id"] = "EVIL-0000-0000-0000"
    tampered = base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode()

    with pytest.raises(PairingError, match="does not match"):
        service_b.peering.send_accept_pairing_code(tampered)
    assert _known_device(app_b, "EVIL-0000-0000-0000") is None
    assert _known_device(app_b, service_a.identity.device_id) is None


def test_call_to_unknown_device_fails_cleanly(two_devices):
    (_, service_a), _ = two_devices
    with pytest.raises(CallError, match="not connected"):
        service_a.call("NOBODY-HOME-0000")


def test_expired_code_is_rejected_locally(two_devices):
    (_, service_a), (_, service_b) = two_devices
    code = service_a.peering.generate_pairing_code()
    code.expires_at = time.time() - 1
    with pytest.raises(PairingError, match="expired"):
        service_b.peering.send_accept_pairing_code(code.encode())


def test_revoking_unknown_device_raises(two_devices):
    (_, service_a), _ = two_devices
    with pytest.raises(P2PServiceError, match="not a known device"):
        service_a.peering.send_revoke_peer("NOBODY-HOME-0000")


def test_pair_and_revoke_entirely_through_the_ui_routes(two_devices):
    """The Phase 3 exit criteria: two instances pair, show each other
    online, and revoke — driven only through the routes the browser uses
    (generate code on A, paste on B, presence chips in the sidebar, revoke
    on A's device page, B's sidebar flips via the signed notice)."""
    (app_a, service_a), (app_b, service_b) = two_devices
    client_a, client_b = app_a.test_client(), app_b.test_client()
    id_a = service_a.identity.device_id
    id_b = service_b.identity.device_id

    # A: generate + display the pairing code (text + QR fragment).
    resp = client_a.post("/sharing/pairing-code")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "data:image/svg+xml" in body
    code = re.search(r'class="pairing-code-text"[^>]*>\s*([^<]+?)\s*</textarea>', body).group(1)

    # B: paste it. Pairing is confirmed by the toast naming A.
    resp = client_b.post("/sharing/pair", data={"code": code})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert "showNotification" in resp.headers.get("HX-Trigger", "")
    assert id_a in resp.headers["HX-Trigger"]

    # Presence chips: each side's sidebar shows the other device online, and
    # B can open A's device page.
    assert "chip chip-success" in client_a.get("/sharing/sidebar").get_data(as_text=True)
    sidebar_b = client_b.get("/sharing/sidebar").get_data(as_text=True)
    assert id_a in sidebar_b and "chip chip-success" in sidebar_b
    assert client_b.get(f"/sharing/devices/{id_a}").status_code == 200

    # A revokes B from B's device page; the re-rendered content flips immediately.
    resp = client_a.post(f"/sharing/devices/{id_b}/revoke")
    assert resp.status_code == 200
    assert "Revoked" in resp.get_data(as_text=True)

    # B's sidebar entry for A flips once the signed courtesy notice lands.
    deadline = time.time() + 5
    while time.time() < deadline:
        if "Revoked" in client_b.get("/sharing/sidebar").get_data(as_text=True):
            break
        time.sleep(0.1)
    assert "Revoked" in client_b.get("/sharing/sidebar").get_data(as_text=True)


def test_download_all_batch_rides_one_transfer_session(two_devices, loopback_hub, tmp_path):
    """The Phase 6 exit criterion for session reuse: a download-all batch —
    manifest paging plus every chunk of every file — opens exactly ONE
    transfer session (one connect_request at the hub), instead of the old
    one-relay-call-per-chunk behavior that pushed all bytes through the
    relay."""
    (app_a, service_a), (app_b, service_b) = two_devices
    _pair(service_a, service_b)

    library = tmp_path / "library-b"
    contents = {f"trip/photo{i}.jpg": bytes([65 + i]) * (3000 + i) for i in range(3)}
    with app_b.app_context():
        media_dir = media_dir_repository.add_media_dir(db.session, str(library))
        media_dir_id = media_dir.id
        for rel, blob in contents.items():
            path = library / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
            db.session.add(MediaItem(full_file_path=str(path), media_type=MEDIA_TYPE_PHOTO))
        db.session.commit()
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            service_a.identity.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir_id,
        )

    requests_before = len(loopback_hub.connect_requests)
    downloads = tmp_path / "downloads-a"
    batch_id = service_a.transfers.start_batch(
        service_b.identity.device_id,
        "deviceB",
        media_dir_id,
        "",
        "Everything",
        {},
        downloads,
        "library",
    )

    deadline = time.time() + 60
    rows = []
    while time.time() < deadline:
        rows = service_a.transfers.snapshot(service_b.identity.device_id)
        if rows and not rows[0]["active"]:
            break
        time.sleep(0.2)

    assert rows and rows[0]["id"] == batch_id
    assert rows[0]["state"] == "completed", rows[0]
    assert rows[0]["files_done"] == 3
    assert rows[0]["path"] in ("direct", "relay")

    for rel, blob in contents.items():
        landed = downloads / "deviceB" / "library" / rel
        assert landed.read_bytes() == blob, rel

    assert len(loopback_hub.connect_requests) - requests_before == 1


def test_album_grant_serves_exactly_its_membership(two_devices, tmp_path):
    """The Phase 7 exit criterion. B grants A an album; A lists and pulls it; removing
    an item from the album excludes it from A's NEXT listing (membership is resolved
    per request, like revocation); and the grant leaks nothing outside the album —
    not even a sibling file in the same folder."""
    (app_a, service_a), (app_b, service_b) = two_devices
    _pair(service_a, service_b)

    library = tmp_path / "library-b"
    contents = {
        "trip/in-album-1.jpg": b"a" * 1200,
        "trip/in-album-2.jpg": b"b" * 1300,
        "trip/not-in-album.jpg": b"c" * 1400,  # same folder, NOT a member
    }
    with app_b.app_context():
        media_dir_repository.add_media_dir(db.session, str(library))
        item_ids = {}
        for rel, blob in contents.items():
            path = library / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
            item = MediaItem(full_file_path=str(path), media_type=MEDIA_TYPE_PHOTO)
            db.session.add(item)
            db.session.flush()
            item_ids[rel] = item.id
        db.session.commit()

        album = album_repository.create_album(db.session, "Trip")
        album_id = album.id
        album_repository.add_items(
            db.session, album_id, [item_ids["trip/in-album-1.jpg"], item_ids["trip/in-album-2.jpg"]]
        )
        p2p_repository.create_grant(
            db.session, NORMAL_MODE, service_a.identity.device_id, GRANT_SCOPE_ALBUM, album_id=album_id
        )

    # A sees the album offered as a scope, sized by its membership.
    shared = service_a.list_shared.send(service_b.identity.device_id)
    album_scopes = [s for s in shared["scopes"] if s["scope_type"] == GRANT_SCOPE_ALBUM]
    assert len(album_scopes) == 1
    assert album_scopes[0]["album_id"] == album_id
    assert album_scopes[0]["name"] == "Trip"
    assert album_scopes[0]["file_count"] == 2

    # ...and listing it returns the members, each naming the media dir it lives in.
    listed = service_a.list_files.send(service_b.identity.device_id, album_id=album_id)
    names = sorted(f["relative_path"] for f in listed["files"])
    assert names == ["trip/in-album-1.jpg", "trip/in-album-2.jpg"]
    assert listed["total"] == 2
    assert all(f["media_dir_id"] for f in listed["files"])  # per-file: members can span dirs

    # The album grant authorizes its members ONLY — a sibling in the same folder, covered
    # by no grant, is refused even though A knows its id (ids are handles, not authority).
    with pytest.raises((CallError, P2PServiceError), match="no active share grant"):
        service_a.pull_preview.send(
            service_b.identity.device_id, item_ids["trip/not-in-album.jpg"]
        )

    # Removing an item from the album drops it from the NEXT listing: the serving
    # device re-decides membership on every request.
    with app_b.app_context():
        album_repository.remove_items(db.session, album_id, [item_ids["trip/in-album-1.jpg"]])

    listed = service_a.list_files.send(service_b.identity.device_id, album_id=album_id)
    assert [f["relative_path"] for f in listed["files"]] == ["trip/in-album-2.jpg"]

    # Revoking the album grant closes it entirely.
    with app_b.app_context():
        for grant in p2p_repository.list_active_grants(db.session, service_a.identity.device_id):
            p2p_repository.revoke_grant(db.session, NORMAL_MODE, grant.id)
    with pytest.raises((CallError, P2PServiceError), match="no active share grant"):
        service_a.list_files.send(service_b.identity.device_id, album_id=album_id)


def test_album_batch_pulls_only_its_members(two_devices, tmp_path):
    """An album batch really transfers: the peer resolves the album's membership at
    request time, each manifest names the media dir its file came from, and the bytes
    land under a folder named for the album."""
    (app_a, service_a), (app_b, service_b) = two_devices
    _pair(service_a, service_b)

    library = tmp_path / "library-b"
    contents = {
        "trip/a.jpg": b"a" * 2500,
        "holiday/b.jpg": b"b" * 2600,   # a DIFFERENT folder — an album spans them
        "trip/skip.jpg": b"c" * 2700,   # not a member
    }
    with app_b.app_context():
        media_dir_repository.add_media_dir(db.session, str(library))
        item_ids = {}
        for rel, blob in contents.items():
            path = library / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
            item = MediaItem(full_file_path=str(path), media_type=MEDIA_TYPE_PHOTO)
            db.session.add(item)
            db.session.flush()
            item_ids[rel] = item.id
        db.session.commit()
        album = album_repository.create_album(db.session, "Trip")
        album_id = album.id
        album_repository.add_items(
            db.session, album_id, [item_ids["trip/a.jpg"], item_ids["holiday/b.jpg"]]
        )
        p2p_repository.create_grant(
            db.session, NORMAL_MODE, service_a.identity.device_id, GRANT_SCOPE_ALBUM, album_id=album_id
        )

    downloads = tmp_path / "downloads-a"
    batch_id = service_a.transfers.start_batch(
        service_b.identity.device_id,
        "deviceB",
        "",           # no media dir: an album has no single one
        "",
        "Trip",
        {},
        downloads,
        "Trip",
        album_id=album_id,
    )

    deadline = time.time() + 60
    rows = []
    while time.time() < deadline:
        rows = service_a.transfers.snapshot(service_b.identity.device_id)
        if rows and not rows[0]["active"]:
            break
        time.sleep(0.2)

    assert rows and rows[0]["id"] == batch_id
    assert rows[0]["state"] == "completed", rows[0]["failed_files"]
    assert rows[0]["files_done"] == 2  # the members only

    assert (downloads / "deviceB" / "Trip" / "trip/a.jpg").read_bytes() == contents["trip/a.jpg"]
    assert (downloads / "deviceB" / "Trip" / "holiday/b.jpg").read_bytes() == contents["holiday/b.jpg"]
    assert not (downloads / "deviceB" / "Trip" / "trip/skip.jpg").exists()


def test_internal_api_drives_a_session_and_a_resumed_pull(two_devices, tmp_path, monkeypatch):
    """Peer sync's Phase 2 exit criterion: a local process, through A's
    /internal/p2p/v1 only, lists B's granted scope, opens a session, and pulls a
    file that resumes from a partial left by an earlier run."""
    import json as json_module

    import yaffo.p2p.puller as puller_module

    monkeypatch.setattr(puller_module, "DEFAULT_PULL_CHUNK_BYTES", 1024)
    (app_a, service_a), (app_b, service_b) = two_devices
    _pair(service_a, service_b)
    id_b = service_b.identity.device_id

    library = tmp_path / "library-b"
    blob = bytes(range(256)) * 12  # 3072 bytes: three chunks
    photo = library / "trip" / "photo.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(blob)
    with app_b.app_context():
        media_dir_id = media_dir_repository.add_media_dir(db.session, str(library)).id
        db.session.add(MediaItem(full_file_path=str(photo), media_type=MEDIA_TYPE_PHOTO))
        db.session.commit()
        p2p_repository.create_grant(db.session, NORMAL_MODE, service_a.identity.device_id, GRANT_SCOPE_MEDIA_DIR,
                                    media_dir_id=media_dir_id)

    imports = tmp_path / "pictures-a" / "Imports"
    imports.mkdir(parents=True)
    with app_a.app_context():
        media_dir_repository.add_media_dir(db.session, str(imports.parent))

    served_offsets = []
    original_handle = service_b.pull_file.handle

    def recording_handle(body):
        served_offsets.append(body.get("offset"))
        return original_handle(body)

    monkeypatch.setattr(service_b.pull_file, "handle", recording_handle)

    client = app_a.test_client()
    headers = {"X-Yaffo-Internal": "1"}
    base = "/internal/p2p/v1"

    devices = client.get(f"{base}/devices", headers=headers).get_json()["devices"]
    assert [d["device_id"] for d in devices] == [id_b]

    scoped = client.get(f"{base}/devices/{id_b}/scopes", headers=headers).get_json()
    assert scoped["protocol"] == 2
    scopes = scoped["scopes"]
    assert [s["scope_key"] for s in scopes] == [f"media_dir:{media_dir_id}"]

    opened = client.post(f"{base}/devices/{id_b}/sessions", headers=headers,
                         json={"relay": "budget", "owner": "sync-27"})
    assert opened.status_code == 201, opened.get_json()
    session_id = opened.get_json()["session_id"]
    assert opened.get_json()["path"] in ("direct", "relay")

    page = client.get(f"{base}/devices/{id_b}/files", headers=headers,
                      query_string={"scope": scopes[0]["scope_key"], "session": session_id}).get_json()
    manifest = page["files"][0]
    assert manifest["source_id"] == f"{media_dir_id}:trip/photo.jpg"
    assert "sha1" in manifest  # protocol 2; null until B's index computes it

    # What an interrupted earlier run left behind: the first chunk and its sidecar.
    destination = imports / ".yaffo-27-3b9e.part"
    destination.with_name(destination.name + ".partial").write_bytes(blob[:1024])
    destination.with_name(destination.name + ".partial.json").write_text(json_module.dumps({
        "peer_device_id": id_b, "source_id": manifest["source_id"],
        "size": manifest["size"], "mtime": manifest["mtime"],
    }))

    started = client.post(f"{base}/sessions/{session_id}/pulls", headers=headers, json={
        "media_item_id": manifest["media_item_id"], "source_id": manifest["source_id"],
        "expected": {"size": manifest["size"], "mtime": manifest["mtime"]},
        "destination": str(destination),
    })
    assert started.status_code == 202, started.get_json()
    pull_id = started.get_json()["pull_id"]

    status = {}
    for _ in range(10):
        status = client.get(f"{base}/pulls/{pull_id}", headers=headers, query_string={"wait": 5}).get_json()
        if status["state"] in ("done", "failed", "cancelled"):
            break
    assert status["state"] == "done", status
    assert status["sha256"] == hashlib.sha256(blob).hexdigest()
    assert destination.read_bytes() == blob
    assert served_offsets == [1024, 2048]

    assert client.delete(f"{base}/sessions/{session_id}?owner=sync-27", headers=headers).status_code == 204
    expired = client.get(f"{base}/sessions/{session_id}", headers=headers)
    assert expired.get_json()["error"]["code"] == "session_expired"


def test_slow_lan_discovery_does_not_hold_up_the_engine(tmp_path, loopback_hub):
    """macOS can hold up local network calls until the user allows them; sharing through
    the hub must start anyway, and stop while discovery is still starting."""
    cancelled = threading.Event()

    class StuckLanDiscovery(FakeLanDiscovery):
        async def start(self):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    app, service = _make_instance(tmp_path, "stuck", loopback_hub.url, StuckLanDiscovery())
    try:
        assert service.local_device_ids() == set()
        assert service.connected_device_ids() is not None
    finally:
        service.stop()
        with app.app_context():
            db.session.remove()
    assert cancelled.is_set()

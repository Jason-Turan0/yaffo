"""Grant-checked P2P serving protocol: signed list_shared / pull_file
requests are verified against the serving device's local trust store, then
scoped through active grants before any indexed media path is exposed."""
import base64
import hashlib
import json

import pytest

from tests.yaffo.fakes import NORMAL_MODE, web_test_services
from yaffo.web.app import create_app
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    GRANT_SCOPE_ALBUM, GRANT_SCOPE_FOLDER, GRANT_SCOPE_MEDIA_DIR, MEDIA_TYPE_PHOTO, Album, AlbumItem, MediaItem,
)
from yaffo.lib.db.repositories import media_dir_repository, p2p_repository
from yaffo.p2p.handlers.list_files import build_list_files_request
from yaffo.p2p.handlers.list_shared import MESSAGE_LIST_SHARED
from yaffo.p2p.handlers.pull_file import build_pull_file_request
from yaffo.p2p.handlers.sharing import granted_media_query, indexed_media_query
from yaffo.p2p.handlers.pull_preview import build_pull_preview_request
from yaffo.p2p.identity import InMemorySecretStore, load_or_create_identity
from yaffo.p2p.messages import build_signed_message
from yaffo.p2p.rate_limits import RATE_LIMITED_CODE, BucketLimit, PeerRateLimiter
from yaffo.p2p.service import P2PService


def build_list_shared_request(identity):
    return build_signed_message(identity, MESSAGE_LIST_SHARED)

pytestmark = pytest.mark.unit


@pytest.fixture
def serving_context(tmp_path):
    app = create_app(db_path=tmp_path / "serving.db", services=web_test_services(tmp_path), config={"TESTING": True})
    service = P2PService(app, identity_store=InMemorySecretStore(), run_mode=NORMAL_MODE)
    service.identity = load_or_create_identity(InMemorySecretStore())
    requester = load_or_create_identity(InMemorySecretStore())
    root = tmp_path / "library"
    root.mkdir()

    with app.app_context():
        db.create_all()
        p2p_repository.upsert_trusted_device(
            db.session, NORMAL_MODE,
            requester.device_id,
            requester.public_key_b64,
            "requester",
        )
        media_dir = media_dir_repository.add_media_dir(db.session, str(root))
        yield app, service, requester, media_dir, root
        db.session.remove()
        db.drop_all()


def _index_file(path, content: bytes, **columns) -> int:
    """Index a file and return its media item id — the handle pulls and previews use."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    item = MediaItem(full_file_path=str(path), media_type=MEDIA_TYPE_PHOTO, **columns)
    db.session.add(item)
    db.session.commit()
    return item.id


def _file_names(response: dict) -> list[str]:
    return [item["relative_path"] for item in response["files"]]


def test_list_shared_returns_scopes_with_counts_not_files(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "a.jpg", b"shared")
        _index_file(root / "trip" / "b.jpg", b"shared too")
        _index_file(root / "private" / "secret.jpg", b"private")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id,
            relative_path="trip",
        )

    response = service._handle_stream_request(build_list_shared_request(requester))

    assert response["status"] == "ok"
    assert "files" not in response
    assert response["scopes"] == [
        {
            "scope_type": GRANT_SCOPE_FOLDER,
            "media_dir_id": media_dir.id,
            "relative_path": "trip",
            "name": root.name,
            "file_count": 2,
        }
    ]
    assert str(root) not in json.dumps(response)


def test_list_files_pages_search_and_manifests(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        for name in ("trip/a.jpg", "trip/b.jpg", "trip/c.png", "private/secret.jpg"):
            _index_file(root / name, name.encode())
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir.id,
        )

    def fail_if_hashing_during_browse(path):
        raise AssertionError(f"browse should not hash {path}")

    service._sha256_file = fail_if_hashing_during_browse

    page_one = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={}, offset=0, limit=2)
    )
    assert page_one["status"] == "ok"
    assert page_one["total"] == 3
    assert _file_names(page_one) == ["trip/a.jpg", "trip/b.jpg"]
    manifest = page_one["files"][0]
    assert manifest["media_dir_id"] == media_dir.id
    assert manifest["size"] == len(b"trip/a.jpg")
    assert "sha256" not in manifest
    assert str(root) not in json.dumps(page_one)

    page_two = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={}, offset=2, limit=2)
    )
    assert _file_names(page_two) == ["trip/c.png"]

    searched = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "", filters={"path": "b.jpg"}, offset=0, limit=10)
    )
    assert searched["total"] == 1
    assert _file_names(searched) == ["trip/b.jpg"]


def test_list_files_applies_filters_after_grant_and_returns_facets(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "beach.jpg", b"1", year=2023, month=7, device="Pixel",
                    date_taken="2023-07-01T10:00:00")
        _index_file(root / "trip" / "hike.jpg", b"2", year=2024, month=3, device="X-T200",
                    date_taken="2024-03-05T10:00:00")
        _index_file(root / "private" / "secret.jpg", b"3", year=2021, device="Secret-Cam")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id,
            relative_path="trip",
        )

    unfiltered = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={}, offset=0, limit=10)
    )
    # Newest first, and the facets only reflect the granted scope — the
    # private folder's year/device must not leak.
    assert _file_names(unfiltered) == ["trip/hike.jpg", "trip/beach.jpg"]
    assert unfiltered["facets"]["years"] == [2023, 2024]
    assert unfiltered["facets"]["devices"] == ["Pixel", "X-T200"]
    assert unfiltered["files"][0]["date_taken"] == "2024-03-05T10:00:00"

    by_year = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"year": 2023}, offset=0, limit=10)
    )
    assert _file_names(by_year) == ["trip/beach.jpg"]

    by_device = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"device": "X-T200"}, offset=0, limit=10)
    )
    assert _file_names(by_device) == ["trip/hike.jpg"]

    # A filter can never widen results beyond the grant, and unknown filter
    # keys are rejected rather than silently ignored.
    outside = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"path": "secret"}, offset=0, limit=10)
    )
    assert outside["total"] == 0
    unknown = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"person": 1}, offset=0, limit=10)
    )
    assert unknown["status"] == "error"
    assert "unknown filters" in unknown["detail"]


def test_list_files_entity_filters_and_facets(serving_context):
    """People/labels/tags/locations: the peer filters by the SERVING side's
    entity ids/values, learned from the facets — and the facets are computed
    strictly within the granted scope."""
    from yaffo.lib.db.models import ClassificationLabel, Face, MediaLabel, Person, PersonFace, Tag

    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "beach.jpg", b"1", location_name="Lisbon",
                    latitude=38.72, longitude=-9.14)
        _index_file(root / "trip" / "hike.jpg", b"2")
        _index_file(root / "private" / "secret.jpg", b"3", location_name="Hideout")
        beach = db.session.query(MediaItem).filter(MediaItem.full_file_path.contains("beach")).one()
        secret = db.session.query(MediaItem).filter(MediaItem.full_file_path.contains("secret")).one()

        alice = Person(name="Alice")
        bob = Person(name="Bob")  # only on the private photo — must not leak
        label = ClassificationLabel(name="beach", phrase="beach", threshold=0.1)
        db.session.add_all([alice, bob, label])
        db.session.flush()
        face_a = Face(media_item_id=beach.id)
        face_b = Face(media_item_id=secret.id)
        db.session.add_all([face_a, face_b])
        db.session.flush()
        db.session.add_all(
            [
                PersonFace(person_id=alice.id, face_id=face_a.id),
                PersonFace(person_id=bob.id, face_id=face_b.id),
                MediaLabel(media_item_id=beach.id, label_id=label.id),
                Tag(media_item_id=beach.id, tag_name="event", tag_value="holiday"),
                Tag(media_item_id=secret.id, tag_name="secret-tag", tag_value="shh"),
            ]
        )
        db.session.commit()
        alice_id, label_id = alice.id, label.id
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id,
            relative_path="trip",
        )

    listed = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"tag_name": "event"}, offset=0, limit=10)
    )
    facets = listed["facets"]
    assert facets["people"] == [{"id": alice_id, "name": "Alice"}]  # no Bob
    assert facets["labels"] == [{"id": label_id, "name": "beach"}]
    assert facets["tag_names"] == ["event"]  # no secret-tag
    assert facets["locations"] == ["Lisbon"]  # no Hideout
    assert facets["tag_values"] == ["holiday"]
    assert _file_names(listed) == ["trip/beach.jpg"]  # the tag_name filter applied

    by_person = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"people": [alice_id]}, offset=0, limit=10)
    )
    assert _file_names(by_person) == ["trip/beach.jpg"]

    by_label = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"labels": [label_id]}, offset=0, limit=10)
    )
    assert _file_names(by_label) == ["trip/beach.jpg"]

    by_location = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"locations": ["Lisbon"]}, offset=0, limit=10)
    )
    assert _file_names(by_location) == ["trip/beach.jpg"]

    near_lisbon = service._handle_stream_request(
        build_list_files_request(
            requester, media_dir.id, "trip",
            filters={"proximity_lat": 38.7, "proximity_lon": -9.1, "proximity_km": 25.0},
            offset=0, limit=10,
        )
    )
    assert _file_names(near_lisbon) == ["trip/beach.jpg"]

    bad_type = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"people": ["alice"]}, offset=0, limit=10)
    )
    assert bad_type["status"] == "error"
    assert "invalid value for filter 'people'" in bad_type["detail"]


def test_list_files_denies_scope_outside_grant(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "a.jpg", b"shared")
        _index_file(root / "private" / "secret.jpg", b"private")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id,
            relative_path="trip",
        )

    for scope in ("private", ""):  # a sibling folder, and the whole media dir
        response = service._handle_stream_request(
            build_list_files_request(requester, media_dir.id, scope, filters={}, offset=0, limit=10)
        )
        assert response["status"] == "error"
        assert "no active share grant" in response["detail"]

    inside = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={}, offset=0, limit=10)
    )
    assert inside["status"] == "ok"
    assert _file_names(inside) == ["trip/a.jpg"]


def _write_jpeg(path, width: int, height: int) -> int:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), color=(200, 60, 60)).save(path, format="JPEG")
    item = MediaItem(full_file_path=str(path), media_type=MEDIA_TYPE_PHOTO)
    db.session.add(item)
    db.session.commit()
    return item.id


def test_pull_preview_returns_downscaled_jpeg(serving_context):
    import io

    from PIL import Image

    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        item_id = _write_jpeg(root / "trip" / "big.jpg", 1600, 900)
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir.id,
        )

    response = service._handle_stream_request(
        build_pull_preview_request(requester, item_id, max_dimension=256)
    )

    assert response["status"] == "ok"
    preview = Image.open(io.BytesIO(base64.b64decode(response["data_b64"])))
    assert preview.format == "JPEG"
    assert max(preview.size) <= 256
    assert str(root) not in json.dumps(response)


def test_pull_preview_denies_out_of_scope_file(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        secret_id = _write_jpeg(root / "private" / "secret.jpg", 100, 100)
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id,
            relative_path="trip",
        )

    response = service._handle_stream_request(
        build_pull_preview_request(requester, secret_id, max_dimension=256)
    )

    assert response["status"] == "error"
    assert "no active share grant" in response["detail"]


def test_pull_file_returns_requested_chunk(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        item_id = _index_file(root / "trip" / "a.jpg", b"abcdef")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir.id,
        )

    request = build_pull_file_request(requester, item_id, offset=2, length=3)
    response = service._handle_stream_request(request)

    assert response["status"] == "ok"
    assert response["offset"] == 2
    assert response["next_offset"] == 5
    assert response["size"] == 6
    assert response["eof"] is False
    assert base64.b64decode(response["data_b64"]) == b"cde"
    assert response["chunk_sha256"] == hashlib.sha256(b"cde").hexdigest()


def test_pull_file_denies_out_of_scope_file(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "a.jpg", b"shared")
        secret_id = _index_file(root / "private" / "secret.jpg", b"private")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id,
            relative_path="trip",
        )

    # A real id, but one no grant covers: authorization is a lookup in the granted set,
    # so an item outside it is simply not there.
    request = build_pull_file_request(requester, secret_id, offset=0, length=10)
    response = service._handle_stream_request(request)

    assert response["status"] == "error"
    assert "no active share grant" in response["detail"]


def test_revoked_grant_stops_next_pull(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        item_id = _index_file(root / "trip" / "a.jpg", b"shared")
        grant = p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir.id,
        )
        p2p_repository.revoke_grant(db.session, NORMAL_MODE, grant.id)

    request = build_pull_file_request(requester, item_id, offset=0, length=10)
    response = service._handle_stream_request(request)

    assert response["status"] == "error"
    assert "no active share grant" in response["detail"]


def test_revoked_device_cannot_list_shared(serving_context):
    app, service, requester, _media_dir, _root = serving_context
    with app.app_context():
        p2p_repository.mark_device_revoked(db.session, NORMAL_MODE, requester.device_id)

    response = service._handle_stream_request(build_list_shared_request(requester))

    assert response["status"] == "error"
    assert "not a trusted device" in response["detail"]


def test_pull_file_refuses_an_unknown_or_junk_id(serving_context):
    """Requests name a media item id, not a path, so there is no traversal to attempt:
    the server derives the path from its own row. An id outside the granted set — or one
    that is not an id at all — resolves to nothing."""
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "a.jpg", b"shared")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir.id,
        )

    for bogus in (999999, "../secret.jpg", None, True):
        request = build_pull_file_request(requester, bogus, offset=0, length=10)
        response = service._handle_stream_request(request)
        assert response["status"] == "error", bogus
        assert "no active share grant" in response["detail"], bogus


def test_pull_file_eof_chunk_carries_mtime_and_whole_file_hash(serving_context):
    """The eof chunk is the transfer engine's end-to-end integrity anchor:
    mtime rides every chunk (source-change detection) and the whole-file
    sha256 rides only the eof chunk (never computed during browse). The
    client-side resume/restart logic that consumes these lives in
    tests/yaffo/p2p/test_transfers.py."""
    app, service, requester, media_dir, root = serving_context
    content = b"abcdef"
    with app.app_context():
        item_id = _index_file(root / "trip" / "a.jpg", content)
        p2p_repository.create_grant(
            db.session, NORMAL_MODE,
            requester.device_id,
            GRANT_SCOPE_MEDIA_DIR,
            media_dir_id=media_dir.id,
        )

    middle = service._handle_stream_request(
        build_pull_file_request(requester, item_id, offset=0, length=3)
    )
    assert middle["status"] == "ok"
    assert middle["eof"] is False
    assert middle["mtime"] == (root / "trip" / "a.jpg").stat().st_mtime
    assert "file_sha256" not in middle

    final = service._handle_stream_request(
        build_pull_file_request(requester, item_id, offset=3, length=10)
    )
    assert final["status"] == "ok"
    assert final["eof"] is True
    assert final["file_sha256"] == hashlib.sha256(content).hexdigest()


def test_list_files_shape_filter(serving_context):
    """Shape reaches the peer like every other filter (it used to be dropped:
    neither side of the request knew it)."""
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "tall.jpg", b"1", width=600, height=900)
        _index_file(root / "trip" / "wide.jpg", b"2", width=900, height=600)
        p2p_repository.create_grant(
            db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_FOLDER, media_dir_id=media_dir.id, relative_path="trip")

    portrait = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"shape": "portrait"}, offset=0, limit=10)
    )
    assert _file_names(portrait) == ["trip/tall.jpg"]

    round_shape = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={"shape": "round"}, offset=0, limit=10)
    )
    assert round_shape["status"] == "error"
    assert "invalid value for filter 'shape'" in round_shape["detail"]


def test_pull_file_is_rate_limited_per_verified_peer(serving_context):
    app, service, requester, media_dir, root = serving_context
    service.rate_limits = PeerRateLimiter({"pull_file": BucketLimit(per_second=0.001, burst=2)})
    with app.app_context():
        item_id = _index_file(root / "trip" / "a.jpg", b"abcdef")
        p2p_repository.create_grant(db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_MEDIA_DIR, media_dir_id=media_dir.id)

    responses = [
        service._handle_stream_request(build_pull_file_request(requester, item_id, offset=0, length=3))
        for _ in range(3)
    ]

    assert [r["status"] for r in responses] == ["ok", "ok", "error"]
    assert responses[2]["code"] == RATE_LIMITED_CODE


def test_a_spoofed_device_id_does_not_spend_the_real_peers_allowance(serving_context):
    """Limits are counted after the signature check, so requests that merely
    claim the peer's device id are refused without touching its bucket."""
    app, service, requester, media_dir, root = serving_context
    service.rate_limits = PeerRateLimiter({"pull_file": BucketLimit(per_second=0.001, burst=1)})
    impostor = load_or_create_identity(InMemorySecretStore())
    with app.app_context():
        item_id = _index_file(root / "trip" / "a.jpg", b"abcdef")
        p2p_repository.create_grant(db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_MEDIA_DIR, media_dir_id=media_dir.id)

    forged = build_pull_file_request(impostor, item_id, offset=0, length=3)
    forged["device_id"] = requester.device_id
    for _ in range(5):
        assert service._handle_stream_request(forged).get("code") != RATE_LIMITED_CODE

    genuine = service._handle_stream_request(build_pull_file_request(requester, item_id, offset=0, length=3))
    assert genuine["status"] == "ok"


def test_pairing_attempts_share_one_bucket(serving_context):
    app, service, requester, media_dir, root = serving_context
    service.rate_limits = PeerRateLimiter({"pairing_confirm": BucketLimit(per_second=0.001, burst=2)})
    guesses = [
        service._handle_stream_request({"type": "pairing_confirm", "device_id": f"GUESS-{index}", "nonce": f"n{index}"})
        for index in range(3)
    ]

    assert [g.get("code") for g in guesses] == [None, None, RATE_LIMITED_CODE]


def test_manifests_carry_the_indexed_sha1_and_responses_the_protocol(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        _index_file(root / "trip" / "a.jpg", b"hashed", sha1="a" * 40)
        _index_file(root / "trip" / "b.jpg", b"not yet")
        p2p_repository.create_grant(db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_MEDIA_DIR, media_dir_id=media_dir.id)

    page = service._handle_stream_request(
        build_list_files_request(requester, media_dir.id, "trip", filters={}, offset=0, limit=10)
    )

    assert page["protocol"] == 2
    assert {item["relative_path"]: item["sha1"] for item in page["files"]} == {
        "trip/a.jpg": "a" * 40,
        "trip/b.jpg": None,  # not computed yet: the importer dedupes after downloading
    }

    version_1_request = build_list_files_request(requester, media_dir.id, "trip", filters={}, offset=0, limit=10)
    version_1_request.pop("protocol")
    version_1_page = service._handle_stream_request(version_1_request)
    assert version_1_page["protocol"] == 2
    assert all("sha1" not in item for item in version_1_page["files"])


def test_album_manifest_adapts_to_version_1_request(serving_context):
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        item_id = _index_file(root / "trip" / "a.jpg", b"hashed", sha1="a" * 40)
        album = Album(name="Trip")
        db.session.add(album)
        db.session.flush()
        db.session.add(AlbumItem(album_id=album.id, media_item_id=item_id, position=0))
        db.session.commit()
        album_id = album.id
        p2p_repository.create_grant(db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_ALBUM, album_id=album_id)

    request = build_list_files_request(requester, "", "", filters={}, offset=0, limit=10, album_id=album_id)
    assert service._handle_stream_request(request)["files"][0]["sha1"] == "a" * 40
    request.pop("protocol")
    assert "sha1" not in service._handle_stream_request(request)["files"][0]


def test_every_answer_says_its_protocol_even_errors(serving_context):
    app, service, requester, media_dir, root = serving_context
    assert service._handle_stream_request({"type": "ping"})["protocol"] == 2
    unknown = service._handle_stream_request({"type": "nonsense"})
    assert unknown["status"] == "error" and unknown["protocol"] == 2
    denied = service._handle_stream_request(build_list_shared_request(load_or_create_identity(InMemorySecretStore())))
    assert denied["status"] == "error" and denied["protocol"] == 2


@pytest.mark.parametrize("granted, lookalikes", [
    ("2019_06", ["2019-06", "2019x06", "2019_06b", "2019_06 (1)", "2019_0"]),
    ("k%", ["kids", "k", "k%2"]),
    ("Kids", ["kids", "KIDS"]),
    ("trip", ["trip2", "trip-2", "trip.old", "a/trip"]),
])
def test_a_folder_grant_never_covers_a_similarly_named_folder(serving_context, granted, lookalikes):
    """Rows only, no files: a case-insensitive disk can't hold Kids and kids."""
    app, service, requester, media_dir, root = serving_context
    with app.app_context():
        inside = [str(root / granted / name) for name in ("a.jpg", "deep/er/b.jpg", "\uffffz.jpg")]
        outside = [str(root / name / "secret.jpg") for name in lookalikes]
        db.session.add_all(
            MediaItem(full_file_path=path, media_type=MEDIA_TYPE_PHOTO) for path in inside + outside)
        db.session.commit()
        p2p_repository.create_grant(
            db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_FOLDER,
            media_dir_id=media_dir.id, relative_path=granted)

        served = {item.full_file_path for item in granted_media_query(requester.device_id)}
        counted = {item.full_file_path for item in indexed_media_query(root / granted)}

    assert served == counted == set(inside)


def test_a_media_dir_grant_never_covers_a_similarly_named_directory(serving_context, tmp_path):
    app, service, requester, _, _ = serving_context
    shared = tmp_path / "my_photos"
    shared.mkdir()
    with app.app_context():
        media_dir = media_dir_repository.add_media_dir(db.session, str(shared))
        allowed = _index_file(shared / "a.jpg", b"shared")
        secret = _index_file(tmp_path / "my-photos" / "secret.jpg", b"private")
        p2p_repository.create_grant(
            db.session, NORMAL_MODE, requester.device_id, GRANT_SCOPE_MEDIA_DIR, media_dir_id=media_dir.id)

        assert [item.id for item in granted_media_query(requester.device_id)] == [allowed]

    response = service._handle_stream_request(build_pull_file_request(requester, secret, offset=0, length=10))
    assert response["status"] == "error"
    assert "no active share grant" in response["detail"]

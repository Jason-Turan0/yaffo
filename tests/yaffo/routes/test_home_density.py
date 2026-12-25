"""The library's Comfortable / Compact switch, and the previews its cards load."""
import io

import pytest
from PIL import Image

from yaffo.lib.db import db
from yaffo.lib.db.models import MEDIA_STATUS_INDEXED, ApplicationSettings, MediaItem
from yaffo.lib.task_refs import FILL_MEDIA_SIZES


@pytest.fixture
def library(app, tmp_path):
    photo = tmp_path / "wide.jpg"
    Image.new("RGB", (1500, 1000), "teal").save(photo)
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a photo")
    thumbnails = tmp_path / "thumbs"
    thumbnails.mkdir()
    with app.app_context():
        db.session.add_all([
            ApplicationSettings(name="thumbnail_dir", type="string", value=str(thumbnails)),
            MediaItem(id=1, full_file_path=str(photo), date_taken="2025-07-04T10:00:00", width=1500, height=1000),
            MediaItem(id=2, full_file_path=str(broken), status=MEDIA_STATUS_INDEXED, date_taken="2025-07-03T10:00:00"),
            MediaItem(id=3, full_file_path="/gone/pano.jpg", date_taken="2025-07-02T10:00:00", width=9000, height=1000),
        ])
        db.session.commit()
    return thumbnails


def test_density_is_remembered_for_both_views(client, library):
    assert "is-compact" not in client.get("/").data.decode()

    client.get("/?density=compact")

    assert "photo-gallery is-compact" in client.get("/").data.decode()
    assert "photo-gallery is-compact" in client.get("/?view=timeline").data.decode()
    assert "photo-gallery is-compact" in client.get("/?density=bogus").data.decode()
    assert "is-compact" not in client.get("/?density=comfortable").data.decode()


def test_the_switch_keeps_filters_view_and_page(client, library):
    body = client.get("/?view=timeline&year=2025&page=2&page-size=1").data.decode()

    href = next(line for line in body.split('href="') if "density=compact" in line).split('"')[0]
    for part in ("view=timeline", "year=2025", "page=2", "page-size=1"):
        assert part in href


def test_cards_carry_their_shape_and_load_previews(client, library):
    body = client.get("/").data.decode()

    assert '--ratio: 1.5"' in body
    assert '--ratio: 1.0"' in body  # size unknown: square
    assert '--ratio: 3.0"' in body  # a panorama is cropped
    assert 'src="/media/1/preview"' in body


def test_preview_is_a_small_jpeg_the_browser_can_revalidate(client, library):
    response = client.get("/media/1/preview")

    assert response.headers["Content-Type"] == "image/jpeg"
    assert Image.open(io.BytesIO(response.data)).size == (640, 427)
    again = client.get("/media/1/preview", headers={"If-None-Match": response.headers["ETag"]})
    assert again.status_code == 304


def test_preview_falls_back_to_the_original_and_reports_missing(client, library):
    assert client.get("/media/2/preview").data == b"not a photo"
    assert client.get("/media/3/preview").status_code == 404
    assert client.get("/media/99/preview").status_code == 404


def test_choosing_compact_finds_missing_sizes(app, client, library, monkeypatch):
    queued = []
    monkeypatch.setattr("yaffo.web.routes.home.task_queue.enqueue", queued.append)

    client.get("/?density=comfortable")
    client.get("/")
    assert queued == []
    client.get("/?density=compact")
    assert queued == [FILL_MEDIA_SIZES]

    with app.app_context():
        db.session.query(MediaItem).update({"width": 3, "height": 2})
        db.session.commit()
    client.get("/?density=compact")
    assert len(queued) == 1

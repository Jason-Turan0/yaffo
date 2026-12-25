"""The label page: what it shows, and what saving and deleting do to photos."""
from dataclasses import replace

import numpy as np
import pytest
from bs4 import BeautifulSoup

from tests.yaffo.fakes import FakeSearchModel
from yaffo.lib.db import db
from yaffo.lib.db.models import MEDIA_STATUS_INDEXED, ClassificationLabel, MediaItem, MediaLabel
from yaffo.lib.db.repositories import media_embedding_repository
from yaffo.lib.model_errors import ModelLoadFailed
from yaffo.lib.search.labels import LABEL_THRESHOLD
from yaffo.lib.search.media_search import MediaSearch
from yaffo.lib.search.search_model import EMBEDDING_DIM
from yaffo.web.routes import labels as labels_routes
from yaffo.web.services import init_web_services, web_services


def _vector(axis: int, value: float = 1) -> np.ndarray:
    out = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    out[axis] = value
    return out


@pytest.fixture
def model(app):
    model = FakeSearchModel({"beach": _vector(0), "sea": _vector(1)})
    init_web_services(app, replace(web_services(), search=MediaSearch(model)))
    return model


@pytest.fixture
def events(monkeypatch):
    events = []
    monkeypatch.setattr(labels_routes, "emit_event", lambda kind, payload: events.append((kind, payload)))
    return events


@pytest.fixture
def library(app, model, events):
    """"beach" scores 0.3, 0.2 and 0.05 for items 2, 1 and 3 (a video); 4 isn't ready."""
    db.session.add_all([
        MediaItem(id=1, full_file_path="/1.jpg", status=MEDIA_STATUS_INDEXED, width=300, height=200),
        MediaItem(id=2, full_file_path="/2.jpg", status=MEDIA_STATUS_INDEXED),
        MediaItem(id=3, full_file_path="/3.mp4", status=MEDIA_STATUS_INDEXED, media_type="video", width=9, height=900),
        MediaItem(id=4, full_file_path="/4.jpg", status=MEDIA_STATUS_INDEXED),
        ClassificationLabel(id=10, name="Beach", phrase="beach", threshold=0.25),
        MediaLabel(media_item_id=2, label_id=10, confidence=0.3), MediaLabel(media_item_id=4, label_id=10),
    ])
    media_embedding_repository.save(db.session, [
        (1, [_vector(0, 0.2)]), (2, [_vector(0, 0.3)]), (3, [_vector(1, 0.9), _vector(0, 0.05)])])
    db.session.commit()


def _labeled(label_id=10):
    return {row.media_item_id for row in db.session.query(MediaLabel).filter_by(label_id=label_id)}


def _page(response):
    return BeautifulSoup(response.data, "html.parser")


def test_matches_are_the_whole_library_best_first(client, library):
    found = client.get("/labels/matches?phrase=Beach!").get_json()
    assert found["suggested"] == LABEL_THRESHOLD
    assert [(photo[0], round(photo[1], 2)) for photo in found["photos"]] == [(2, 0.3), (1, 0.2), (3, 0.05)]
    assert [photo[2:] for photo in found["photos"]] == [[1.0, False], [1.5, False], [0.5, True]]
    assert client.get("/labels/matches?phrase=?!").get_json()["photos"] == []


def test_matches_stop_well_past_the_line(client, library, monkeypatch):
    monkeypatch.setattr(labels_routes, "_MIN_LISTED", 1)
    assert len(client.get("/labels/matches?phrase=beach&threshold=0.25").get_json()["photos"]) == 3
    monkeypatch.setattr(labels_routes, "_MAX_LISTED", 2)
    assert len(client.get("/labels/matches?phrase=beach&threshold=nan").get_json()["photos"]) == 2


def test_a_new_label_starts_from_the_search_and_returns_to_it(client, library, events):
    page = _page(client.get("/labels/new?phrase=sea&back=/?q%3Dsea%26year%3D2019"))
    values = {field["name"]: field.get("value") for field in page.select("#label-form input[name]")}
    assert values.pop("csrf_token")  # a plain form post is refused without it
    assert values == {"back": "/?q=sea&year=2019", "threshold": "", "name": "sea", "phrase": "sea"}
    assert "1 photo or video isn't ready yet" in page.text
    assert page.select_one("#label-delete") is None

    response = client.post("/labels/new", data={**values, "name": " By the sea ", "threshold": "0.5"})
    assert (response.status_code, response.location) == (302, "/?q=sea&year=2019")
    label = db.session.query(ClassificationLabel).filter_by(name="By the sea").one()
    assert (label.phrase, label.threshold) == ("sea", 0.5)
    assert np.array_equal(np.frombuffer(label.vector, np.float32), _vector(1))
    assert _labeled(label.id) == {3}
    assert events == [("media_labeled", {"media_item_ids": [3]})]
    assert "Saved. 1 photo has the label “By the sea”." in client.get("/").get_data(as_text=True)


def test_moving_the_line_announces_only_what_changed(client, library, events):
    form = {"name": "beach", "phrase": "beach", "threshold": "0.1"}
    assert client.post("/labels/10", data=form).status_code == 302  # its own name isn't a duplicate
    assert _labeled() == {1, 2, 4}  # 4 isn't ready, so it keeps what it has
    assert events == [("media_labeled", {"media_item_ids": [1]})]
    client.post("/labels/10", data={**form, "name": "Shore"})
    assert len(events) == 1
    assert db.session.get(ClassificationLabel, 10).name == "Shore"


@pytest.mark.parametrize("change, message", [
    ({"name": " "}, "Give the label a name."),
    ({"name": "BEACH"}, "You already have a label called “Beach”. Pick another name."),
    ({"phrase": "?!"}, "Describe the photos"),
    ({"threshold": ""}, "Choose where the matches stop."),
    ({"threshold": "nan"}, "Choose where the matches stop."),
    ({"name": "x" * 65}, "That is too long."),
])
def test_a_label_that_cannot_be_saved_keeps_what_was_typed(client, library, events, change, message):
    form = {"name": "Sea", "phrase": "sea", "threshold": "0.5", **change}
    response = client.post("/labels/new", data=form)
    assert response.status_code == 400 and message in response.get_data(as_text=True)
    assert _page(response).select_one("#label-phrase")["value"] == form["phrase"]
    assert db.session.query(ClassificationLabel).count() == 1 and events == []


def test_without_the_model_a_label_can_still_be_deleted(client, library, model, events):
    model.error, model.installed = ModelLoadFailed("broken"), False
    assert client.get("/labels/matches?phrase=beach").status_code == 503
    assert client.post("/labels/10", data={"name": "a", "phrase": "sea", "threshold": "0.5"}).status_code == 400
    page = _page(client.get("/labels/10"))
    assert "Labels can't be matched yet." in page.text and page.select_one("[data-can-match]") is None

    response = client.post("/labels/10/delete", data={"back": "/?labels=10&labels=11&year=2019"})
    assert response.location == "/?labels=11&year=2019"
    assert _labeled() == set() and events == []


def test_back_only_ever_leads_to_the_gallery(client, library):
    for back in ("https://evil.example/", "//evil.example?a=1", "javascript:alert(1)", ""):
        page = _page(client.get("/labels/10", query_string={"back": back}))
        assert page.select_one("input[name=back]")["value"] in ("/", "/?a=1")
    assert client.get("/labels/99").status_code == client.post("/labels/99/delete").status_code == 404

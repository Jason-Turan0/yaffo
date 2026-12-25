"""Searching the gallery by description, and the chips that show what narrows it."""
import re
from dataclasses import replace

import numpy as np
import pytest
from bs4 import BeautifulSoup

from tests.yaffo.fakes import FakeSearchModel
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    MEDIA_STATUS_INDEXED, ClassificationLabel, Face, MediaItem, MediaLabel, Person, PersonFace,
)
from yaffo.lib.db.repositories import media_embedding_repository
from yaffo.lib.model_errors import ModelLoadFailed
from yaffo.lib.search.media_search import MediaSearch
from yaffo.lib.search.search_model import EMBEDDING_DIM
from yaffo.web.services import init_web_services, web_services


def _vector(axis: int, value: float = 1) -> np.ndarray:
    out = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    out[axis] = value
    return out


@pytest.fixture
def model(app):
    model = FakeSearchModel({"beach": _vector(0), "elephant": _vector(5)})
    init_web_services(app, replace(web_services(), search=MediaSearch(model)))
    return model


@pytest.fixture
def library(app, model):
    """Items 1-3 match "beach": 2 best, then 1, then 3. Newest first they are 3, 2, 1."""
    for item, year in ((1, 2019), (2, 2020), (3, 2021), (4, 2022)):
        db.session.add(MediaItem(id=item, full_file_path=f"/{item}.jpg", status=MEDIA_STATUS_INDEXED,
                                 date_taken=f"{year}-07-04T10:00:00", year=year, month=7))
    db.session.add_all([
        Person(id=1, name="Ana"), Person(id=2, name="Ben"),
        ClassificationLabel(id=10, name="beach", phrase="a day at sea", threshold=0.1),
        ClassificationLabel(id=11, name="dog", phrase="dog", threshold=0.1),
        MediaLabel(media_item_id=1, label_id=10), MediaLabel(media_item_id=4, label_id=10),
        Face(id=1, media_item_id=1), Face(id=2, media_item_id=2), PersonFace(face_id=1, person_id=1),
        PersonFace(face_id=2, person_id=2),
    ])
    db.session.commit()
    media_embedding_repository.save(db.session, [
        (1, [_vector(0, 0.2)]), (2, [_vector(0, 0.3)]), (3, [_vector(0, 0.1)]), (4, [_vector(1)])])
    db.session.commit()


def _page(client, url):
    return BeautifulSoup(client.get(url).data, "html.parser")


def _items(page):
    return [int(re.search(r"/media/(\d+)/preview", img["src"]).group(1))
            for img in page.select(".photo-gallery img[src*='/preview']")]


def _chips(page):
    return [" ".join(li.get_text(" ", strip=True).replace("✕", "").split()) for li in page.select(".active-filters li")]


def test_grid_is_best_match_first_and_timeline_newest_first(client, library):
    grid = _page(client, "/?q=Beach&view=grid")
    assert _items(grid) == [2, 1, 3]
    assert "closest match first" in grid.select_one(".subtitle").text
    assert grid.select_one("input[name=q]")["value"] == "Beach"

    timeline = _page(client, "/?q=beach&view=timeline")
    assert _items(timeline) == [3, 2, 1]
    assert "newest first" in timeline.select_one(".subtitle").text
    assert '"count": 1' in timeline.select_one("#timeline-index").text
    assert "2022" not in timeline.select_one("#timeline-index").text


def test_pages_and_views_keep_the_search(client, library):
    first = _page(client, "/?q=beach&page-size=1&view=grid&year=")
    assert _items(first) == [2]
    assert _items(_page(client, "/?q=beach&page-size=1&page=2")) == [1]
    links = [a["href"] for a in first.select(".view-menu a, .pagination a")]
    assert links and all("q=beach" in href for href in links)


def test_filters_narrow_a_search_and_offer_a_way_out(client, library):
    assert _items(_page(client, "/?q=beach&year=2019")) == [1]

    nothing = _page(client, "/?q=beach&year=2022")
    assert "No good matches with these filters" in nothing.text
    assert nothing.select_one(".empty-state a")["href"] == "/?q=beach"

    unknown = _page(client, "/?q=elephant&year=2022")
    assert "No good matches" in unknown.text
    assert unknown.select_one(".empty-state a") is None


def test_each_chip_removes_only_itself(client, library):
    page = _page(client, "/?q=beach&person=1&person=2&year=2019&labels=11&labels-match-type=all&favorite=")
    assert _chips(page) == ["“beach”", "2019", "Ana", "or Ben", "dog", "Clear Filters"]
    links = {a.get_text(strip=True).strip("✕"): a["href"] for a in page.select(".active-filters a.chip")}
    assert "q=" not in links["“beach”"] and "person=1&person=2" in links["“beach”"]
    assert "person=2" in links["Ana"] and "person=1" not in links["Ana"] and "q=beach" in links["Ana"]
    assert page.select_one(".active-filters-clear")["href"] == "/"

    assert _chips(_page(client, "/?year=2019")) == ["2019"]
    assert _chips(_page(client, "/")) == []


def test_every_filter_has_a_chip(client, library):
    page = _page(client, "/?month=7&path=img&gender=0&labels=10&labels=11&labels-match-type=all&tag-name=Event&tag-value=Trip"
                         "&location=Rome&unnamed=1&proximity-lat=1.5&proximity-lon=2&proximity-distance=5"
                         "&proximity-location=Oslo&device=X-T4&favorite=1&media-type=video&shape=portrait&item=1&item=2")
    chips = _chips(page)
    assert chips[:-1] == ["July", "File: img", "Female", "beach", "and dog", "Event: Trip", "Rome", "No location name",
                          chips[8], "X-T4", "Favorites Only", "Videos Only", "Portrait", "2 chosen items"]
    assert chips[8].startswith("Within 5 ") and chips[8].endswith("of Oslo")


def test_labels_show_counts_and_are_suggested_without_the_search(client, library):
    page = _page(client, "/?q=beach&year=2019")
    options = [" ".join(o.text.split()) for o in page.select("input[name=labels] + span")]
    assert options == ["beach (2)", "dog (0)"]
    [suggestion] = page.select("#photo-search-suggestions [data-url]")
    assert "2 photos" in suggestion.text
    assert "labels=10" in suggestion["data-url"] and "year=2019" in suggestion["data-url"]
    assert "q=" not in suggestion["data-url"]


def test_says_when_some_photos_are_not_ready(client, library):
    assert _page(client, "/?q=beach").select_one(".search-progress") is None
    media_embedding_repository.delete_for_items(db.session, [4])
    db.session.commit()
    assert "1 photo or video" in _page(client, "/?q=beach").select_one(".search-progress").text
    assert _page(client, "/").select_one(".search-progress") is None


def test_without_the_model_there_is_no_box_and_the_gallery_still_works(client, library, model):
    model.installed = False
    model.error = ModelLoadFailed("broken")
    page = _page(client, "/?q=beach")
    assert page.select_one("#photo-search") is None
    assert _items(page) == [4, 3, 2, 1]
    assert "available yet" in page.text


def _label_button(client, url):
    link = _page(client, url).select_one("a[href^='/labels/']")
    return link and (link.get_text(strip=True), link["href"])


def test_one_button_saves_a_search_or_edits_its_label(client, library):
    text, href = _label_button(client, "/?q=Beach&year=2019")
    assert text == "Save as label"
    assert href.startswith("/labels/new?phrase=Beach&back=/?q%3DBeach%26year%3D2019")
    assert _label_button(client, "/?q=elephant") is None  # nothing to save
    assert _label_button(client, "/") is None
    assert _label_button(client, "/?labels=10&labels=11") is None
    assert _label_button(client, "/?labels=10")[1].startswith("/labels/10?back=")
    assert _label_button(client, "/?labels=99") is None

    db.session.get(ClassificationLabel, 11).phrase = "beach!"
    db.session.commit()
    text, href = _label_button(client, "/?q=Beach")
    assert text == "Edit label" and href.startswith("/labels/11?")


@pytest.mark.parametrize("asked, shown", [
    ("q=Beach&labels=10&year=2019&page=2", "labels=10&year=2019"),                       # its name
    ("q=a+day+at+sea&labels=10", "labels=10"),                                           # what it looks for
    ("q=beach&labels=10&labels=11", "labels=10"),                                        # beach within "beach or dog"
    ("q=beach&labels=10&labels=11&labels-match-type=all", "labels=10&labels=11&labels-match-type=all"),
])
def test_a_search_for_a_label_in_the_filter_is_only_the_label(client, library, asked, shown):
    response = client.get(f"/?{asked}")
    assert (response.status_code, response.headers["Location"]) == (302, f"/?{shown}")
    assert "“" not in " ".join(_chips(_page(client, f"/?{shown}")))


@pytest.mark.parametrize("asked", ["q=beach", "q=beach&labels=11", "q=elephant&labels=10"])
def test_other_searches_stay(client, library, asked):
    assert client.get(f"/?{asked}").status_code == 200


@pytest.mark.parametrize("locale, chip", [("de", "Im Umkreis von 5 Meilen um Oslo"), ("es", "A menos de 5 millas de Oslo")])
def test_the_distance_unit_is_written_as_the_language_does(client, library, locale, chip):
    client.post("/settings/locale", data={"locale": locale})
    page = _page(client, "/?proximity-lat=1&proximity-lon=2&proximity-distance=5&proximity-location=Oslo")
    assert _chips(page) == [chip]

"""The People page's suggestions: showing, naming and dismissing them."""
import json

from bs4 import BeautifulSoup
import numpy as np
import pytest

from yaffo.lib.db import db
from yaffo.lib.db.models import (
    FACE_STATUS_ASSIGNED,
    FACE_STATUS_AUTO_IGNORED,
    FACE_STATUS_IGNORED,
    FACE_STATUS_UNASSIGNED,
    SUGGESTION_DISMISSED,
    Automation,
    Face,
    MediaItem,
    Person,
    PersonFace,
    RejectedMatch,
    SuggestedPerson,
    SuggestedPersonFace,
)
from yaffo.lib.db.repositories.media_repository import delete_media_items
from yaffo.lib.db.repositories.person_repository import delete_person, merge_people
from yaffo.lib.db.repositories.suggested_person_repository import replace_open_suggestions
from yaffo.lib.faces.similarity import serialize_embedding
from yaffo.lib.faces.suggested_people import SuggestedGroup

pytestmark = pytest.mark.unit


def _embedding() -> bytes:
    face = np.random.default_rng(1).normal(size=512)
    return serialize_embedding((face / np.linalg.norm(face)).astype(np.float32))


def _automation(slug: str, enabled: bool) -> Automation:
    return Automation(slug=slug, name=slug, is_system=True, enabled=enabled, handler=slug)


@pytest.fixture
def suggestion(app):
    db.session.query(Automation).delete()
    db.session.add_all([_automation("suggest_people", True), _automation("auto_assign_faces", True)])
    for i in range(1, 9):
        db.session.add(MediaItem(id=i, full_file_path=f"/{i}.jpg", date_taken=f"2024-05-0{i}T10:00:00"))
        db.session.add(Face(id=i, media_item_id=i, status=FACE_STATUS_UNASSIGNED, det_score=0.8, embedding=_embedding()))
    db.session.add(SuggestedPerson(id=5, embedding=_embedding()))
    db.session.flush()
    # Face 8 is unassigned but not part of the suggestion.
    db.session.add_all([SuggestedPersonFace(face_id=i, suggestion_id=5) for i in range(1, 8)])
    db.session.commit()


def _page(client) -> str:
    return client.get("/people").get_data(as_text=True)


def test_shows_faces_and_counts(client, suggestion):
    body = _page(client)
    assert "People you may know" in body
    assert "7 photos" in body and "7 days" in body
    assert body.count('src="/faces/') == 4


def test_sample_faces_describe_their_photo_for_the_preview(client, suggestion):
    db.session.query(Face).update({
        Face.location_top: 1, Face.location_right: 2, Face.location_bottom: 3, Face.location_left: 4})
    db.session.query(MediaItem).filter_by(id=1).update({"media_type": "video"})
    db.session.commit()
    body = _page(client)
    faces = {int(face["data-face-id"]): face for face in BeautifulSoup(body, "html.parser").select(".face")}
    assert json.loads(faces[2]["data-region"]) == {"top": 1, "right": 2, "bottom": 3, "left": 4}
    assert faces[2]["data-source"] == "/media/2"
    assert faces[1]["data-source"] == ""


def test_a_persons_card_shows_their_clearest_large_face(client, app):
    db.session.add(MediaItem(id=1, full_file_path="/1.jpg"))
    db.session.add(Person(id=3, name="Maya"))
    for i, (score, height) in enumerate([(0.95, 30), (0.8, 300), (0.7, 900)], start=1):
        db.session.add(Face(id=i, media_item_id=1, status=FACE_STATUS_ASSIGNED, det_score=score,
                            location_top=0, location_bottom=height))
        db.session.flush()
        db.session.add(PersonFace(face_id=i, person_id=3))
    db.session.commit()
    card = BeautifulSoup(_page(client), "html.parser").select_one(".people-card")
    assert card.select_one("img")["src"] == "/faces/2/cover"
    assert "1 photo" in card.get_text()


def test_hidden_when_empty_or_turned_off(client, suggestion):
    db.session.query(Automation).filter_by(slug="suggest_people").update({"enabled": False})
    db.session.commit()
    assert "People you may know" not in _page(client)


def test_naming_adds_the_person_and_looks_for_more_faces(client, suggestion, queued):
    response = client.post("/people/suggestions/5/name", data={"name": " Maya "})
    assert response.status_code == 302
    db.session.expire_all()
    [person] = db.session.query(Person).all()
    assert person.name == "Maya"
    assert db.session.query(PersonFace).filter_by(person_id=person.id).count() == 7
    assert {db.session.get(Face, i).status for i in range(1, 8)} == {FACE_STATUS_ASSIGNED}
    assert db.session.query(SuggestedPerson).count() == db.session.query(SuggestedPersonFace).count() == 0
    follow_ups = [call for call in queued.calls if call[0] != "dispatch_event_task"]
    assert [call[0] for call in follow_ups] == ["auto_assign_faces_automation_task", "suggest_people_task"]
    assert follow_ups[0][2] == [8]


def test_naming_assigns_and_rechecks_faces_yaffo_ignored(client, suggestion, queued):
    db.session.query(Face).update({Face.status: FACE_STATUS_AUTO_IGNORED})
    db.session.commit()
    client.post("/people/suggestions/5/name", data={"name": "Maya"})
    db.session.expire_all()
    assert {db.session.get(Face, i).status for i in range(1, 8)} == {FACE_STATUS_ASSIGNED}
    assert [call[2] for call in queued.calls if call[0] == "auto_assign_faces_automation_task"] == [[8]]


def test_naming_leaves_auto_assign_alone_when_it_is_off(client, suggestion, queued):
    db.session.query(Automation).filter_by(slug="auto_assign_faces").update({"enabled": False})
    db.session.commit()
    client.post("/people/suggestions/5/name", data={"name": "Maya"})
    assert "auto_assign_faces_automation_task" not in [call[0] for call in queued.calls]


def test_naming_an_existing_person_ignores_case(client, suggestion, queued):
    db.session.add(Person(id=3, name="Maya"))
    db.session.commit()
    client.post("/people/suggestions/5/name", data={"name": "maya"})
    assert db.session.query(Person).count() == 1
    assert db.session.query(PersonFace).filter_by(person_id=3).count() == 7


def test_a_name_is_required(client, suggestion, queued):
    client.post("/people/suggestions/5/name", data={"name": "  "})
    assert db.session.query(Person).count() == 0
    assert db.session.query(SuggestedPerson).count() == 1


def test_dismissing_ignores_the_faces_and_remembers_the_person(client, suggestion, queued):
    client.post("/people/suggestions/5/dismiss")
    db.session.expire_all()
    assert {db.session.get(Face, i).status for i in range(1, 8)} == {FACE_STATUS_IGNORED}
    assert db.session.get(SuggestedPerson, 5).status == SUGGESTION_DISMISSED
    assert "People you may know" not in _page(client)
    assert queued.calls == []


@pytest.mark.parametrize("action", ["name", "dismiss"])
def test_a_suggestion_that_is_gone_changes_nothing(client, suggestion, queued, action):
    response = client.post(f"/people/suggestions/99/{action}", data={"name": "Maya"}, follow_redirects=True)
    assert "no longer available" in response.get_data(as_text=True)
    assert db.session.query(Person).count() == 0


def test_deleting_photos_removes_their_faces_from_suggestions(client, suggestion):
    delete_media_items(db.session, [1, 2])
    assert db.session.query(SuggestedPersonFace).count() == 5


def _rebuild(*groups: list[int]) -> None:
    """What a suggest_people run does, on a page someone still has open."""
    replace_open_suggestions(db.session, [
        SuggestedGroup(face_ids=ids, embedding=np.zeros(512, dtype=np.float32), day_count=len(ids)) for ids in groups])


def test_a_page_from_before_the_suggestions_were_rebuilt_still_works(client, suggestion):
    db.session.add(Person(id=3, name="Maya"))
    db.session.commit()
    _rebuild([1, 2, 3, 4, 5, 6, 8])
    client.post("/people/suggestions/5/name", data={"name": "Maya"})
    assert {face_id for (face_id,) in db.session.query(PersonFace.face_id)} == {1, 2, 3, 4, 5, 6, 8}


@pytest.mark.parametrize("groups", [[[1, 2, 3], [4, 5, 6]], [[8, 9, 10, 11, 12, 13, 14, 1, 2, 3, 4]]])
def test_a_rebuilt_suggestion_that_is_mostly_different_is_not_named_by_an_old_page(client, suggestion, groups):
    db.session.add_all([Face(id=i, media_item_id=1, status=FACE_STATUS_UNASSIGNED) for i in range(9, 15)])
    db.session.commit()
    _rebuild(*groups)
    response = client.post("/people/suggestions/5/name", data={"name": "Maya"}, follow_redirects=True)
    assert "no longer available" in response.get_data(as_text=True)
    assert db.session.query(Person).count() == db.session.query(PersonFace).count() == 0


def test_faces_yaffo_assigned_meanwhile_are_reported_as_such(client, suggestion):
    db.session.add(Person(id=3, name="Maya"))
    db.session.flush()
    db.session.add_all([PersonFace(face_id=i, person_id=3) for i in range(1, 8)])
    db.session.query(Face).filter(Face.id < 8).update({Face.status: FACE_STATUS_ASSIGNED})
    db.session.commit()
    _rebuild()
    response = client.post("/people/suggestions/5/name", data={"name": "Maya", "faces": ["1", "2"]}, follow_redirects=True)
    body = response.get_data(as_text=True)
    assert "Yaffo already assigned these faces to Maya" in body
    assert "no longer available" not in body


def test_the_name_form_says_which_faces_it_shows(client, suggestion):
    form = BeautifulSoup(_page(client), "html.parser").select_one(".people-suggestion-name")
    shown = [field["value"] for field in form.select('input[name="faces"]')]
    assert len(shown) == 4 and set(shown) <= {str(i) for i in range(1, 8)}


def _rejected() -> set[tuple[int, int]]:
    return {(row.face_id, row.person_id) for row in db.session.query(RejectedMatch)}


def test_every_face_is_shown_least_alike_first(client, suggestion):
    odd = np.zeros(512, dtype=np.float32)
    odd[0] = 1
    db.session.query(Face).filter_by(id=4).update({"embedding": serialize_embedding(odd)})
    db.session.commit()
    page = BeautifulSoup(client.get("/people/suggestions/5/faces").get_data(as_text=True), "html.parser")
    shown = [int(face["data-face-id"]) for face in page.select(".suggestion-face")]
    assert shown[0] == 4
    assert sorted(shown) == list(range(1, 8))
    assert len(page.select('.suggestion-face.selected > [aria-pressed="true"]')) == 7
    assert client.get("/people/suggestions/99/faces").status_code == 404


def test_left_out_faces_stay_unassigned_and_are_never_matched_to_that_person(client, suggestion):
    # Face 7 joined the suggestion after the dialog was opened, so it was never shown.
    client.post("/people/suggestions/5/name", data={"name": "Maya", "chosen": ["1", "2", "3", "4", "8"], "left_out": ["5", "6"]})
    db.session.expire_all()
    [person] = db.session.query(Person).all()
    assert {row.face_id for row in db.session.query(PersonFace)} == {1, 2, 3, 4}
    assert {db.session.get(Face, i).status for i in (5, 6, 7)} == {FACE_STATUS_UNASSIGNED}
    assert _rejected() == {(5, person.id), (6, person.id)}


def test_naming_needs_at_least_one_face(client, suggestion):
    client.post("/people/suggestions/5/name", data={"name": "Maya", "left_out": [str(i) for i in range(1, 8)]})
    assert db.session.query(Person).count() == db.session.query(PersonFace).count() == 0
    assert db.session.query(SuggestedPerson).count() == 1


@pytest.mark.parametrize("undo", ["assign", "delete person", "merge", "delete photo"])
def test_a_left_out_face_is_forgotten_when_it_no_longer_applies(client, suggestion, undo):
    db.session.add_all([Person(id=3, name="Maya"), Person(id=4, name="Ada")])
    db.session.flush()
    db.session.add(RejectedMatch(face_id=1, person_id=3))
    db.session.commit()
    if undo == "assign":
        client.post("/people/suggestions/5/name", data={"name": "Maya"})
    elif undo == "delete person":
        delete_person(db.session, 3)
    elif undo == "merge":
        merge_people(db.session, 3, 4)
    else:
        delete_media_items(db.session, [1])
    assert _rejected() == set()


def test_a_name_can_be_picked_from_the_people_already_named(client, suggestion):
    db.session.add(Person(id=3, name="Ada"))
    db.session.commit()
    page = BeautifulSoup(_page(client), "html.parser")
    for form in (page.select_one(".people-suggestion-name"), page.select_one("#suggestionModal form")):
        assert [option["value"] for option in form.select('select[name="name"][data-allow-new] option')] == ["", "Ada"]

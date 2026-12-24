"""Route tests for the automation builder (chat / status / publish / discard).

Use the shared throwaway-DB app fixture. A chat's generation is recorded, not run.
"""
import json

import numpy as np
import pytest

from yaffo.lib.db import db
from yaffo.lib.db.models import (
    Automation,
    AutomationTrigger,
    AUTOMATION_STATUS_ACCEPTED,
    AUTOMATION_STATUS_IN_PROGRESS,
    AUTOMATION_STATUS_READY,
    Face,
    MediaItem,
    Person,
    PersonEmbedding,
    PersonFace,
    TRIGGER_TYPE_EVENT,
    TRIGGER_TYPE_SCHEDULE,
)
from yaffo.lib.automation.automation_config import AUTOMATION_CONFIG
from yaffo.lib.faces.similarity import serialize_embedding, ui_threshold_to_similarity
from yaffo.tasks.implementations import auto_assign_faces_automation
from yaffo.web.helpers.config_previews import CONFIG_PREVIEWS
from tests.yaffo.background_tasks.conftest import FakeProgressReporter

pytestmark = pytest.mark.unit


def _add(app, **kw):
    defaults = dict(slug="a1", name="A1", is_system=False, status=AUTOMATION_STATUS_READY)
    defaults.update(kw)
    with app.app_context():
        db.session.add(Automation(**defaults))
        db.session.commit()


def _add_trigger(app, slug="a1", **kw):
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug=slug).first()
        trigger = AutomationTrigger(automation_id=automation.id, **kw)
        db.session.add(trigger)
        db.session.commit()
        return trigger.id


def _triggers(app, slug="a1"):
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug=slug).first()
        return list(automation.triggers)


def test_status_returns_code_and_messages(app, client):
    _add(app, working_code="draft", published_code="live")
    resp = client.get("/utilities/automations/a1/status")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["slug"] == "a1"
    assert body["working_code"] == "draft"
    assert body["published_code"] == "live"
    assert body["messages"] == []


def test_status_started_at_is_utc_stamped(app, client):
    """started_at must carry a UTC offset (created_at is naive utcnow) so the chat's
    elapsed counter doesn't read it as local time and go negative."""
    from yaffo.lib.db.repositories import automation_repository as repo
    from yaffo.lib.db.models import CONVERSATION_TYPE_USER

    _add(app)
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug="a1").first()
        repo.add_message(db.session, automation.id, CONVERSATION_TYPE_USER, "build it")

    started_at = client.get("/utilities/automations/a1/status").get_json()["started_at"]
    assert started_at is not None
    assert started_at.endswith("+00:00")  # offset-aware UTC, not naive


def test_publish_promotes_working_to_published(app, client):
    _add(app, working_code="print('new')", published_code=None)
    resp = client.post("/utilities/automations/a1/publish")
    assert resp.status_code == 204
    with app.app_context():
        a = db.session.query(Automation).filter_by(slug="a1").first()
        assert a.published_code == "print('new')"
        assert a.status == AUTOMATION_STATUS_ACCEPTED


def test_publish_without_draft_409(app, client):
    _add(app, working_code=None, published_code="live")
    assert client.post("/utilities/automations/a1/publish").status_code == 409


def test_discard_clears_working_draft(app, client):
    _add(app, working_code="draft", published_code="live")
    assert client.post("/utilities/automations/a1/discard").status_code == 204
    with app.app_context():
        assert db.session.query(Automation).filter_by(slug="a1").first().working_code is None


def test_chat_on_system_automation_rejected(app, client):
    _add(app, slug="sys", name="Sys", is_system=True, handler="file_sync")
    resp = client.post("/utilities/automations/sys/chat", json={"message": "do x"})
    assert resp.status_code == 400


def test_chat_without_api_key_rejected(app, client):
    # the routes conftest neutralises the API key by default
    _add(app)
    resp = client.post("/utilities/automations/a1/chat", json={"message": "build me a thing"})
    assert resp.status_code == 400
    assert "API key" in resp.get_json()["error"]


def test_chat_records_the_prompt_and_queues_one_generation(app, client, queued, api_keys):
    api_keys.set("anthropic", "test-key")
    _add(app)

    assert client.post("/utilities/automations/a1/chat", json={"message": "tag lakes"}).status_code == 202
    assert client.post("/utilities/automations/a1/chat", json={"message": "again"}).status_code == 409

    assert queued.calls == [("generate_automation_task", "a1", "tag lakes")]
    status = client.get("/utilities/automations/a1/status").get_json()
    assert status["status"] == AUTOMATION_STATUS_IN_PROGRESS
    assert [m["content"] for m in status["messages"]] == ["tag lakes"]


def test_chat_missing_message_400(app, client):
    _add(app)
    assert client.post("/utilities/automations/a1/chat", json={}).status_code == 400


def test_unknown_automation_404(app, client):
    assert client.get("/utilities/automations/nope/status").status_code == 404


def test_index_redirects_to_first(app, client):
    _add(app, slug="z", name="Zeta")
    resp = client.get("/utilities/automations")
    assert resp.status_code == 302
    assert "/utilities/automations/z" in resp.headers["Location"]


def test_show_renders(app, client):
    _add(app, name="Renders")
    resp = client.get("/utilities/automations/a1")
    assert resp.status_code == 200
    assert "Renders" in resp.get_data(as_text=True)


def test_new_automation_modal_includes_the_session_csrf_token(app, client):
    body = client.get("/utilities/automations").get_data(as_text=True)
    with client.session_transaction() as browser_session:
        token = browser_session["_yaffo_csrf_token"]

    assert f'name="csrf_token" value="{token}"' in body


def test_saved_locale_translates_automation_detail_page(app, client):
    _add(app, name="Automatisierung", description=None, working_code="print('draft')")
    client.post("/settings/locale", data={"locale": "de"})
    body = client.get("/utilities/automations/a1").get_data(as_text=True)

    assert "Auslöser bearbeiten" not in body
    assert "Noch keine Beschreibung" in body
    assert "Ausführungsverlauf" in body
    assert 'class="btn-secondary" data-icon="edit">Bearbeiten</a>' in body
    assert 'id="automation-chat"' not in body
    assert "js-code-toggle" not in body


def test_custom_edit_page_shows_conversation_code_and_back_link(app, client):
    _add(app, name="Editable", working_code="print('draft')")
    body = client.get("/utilities/automations/a1/edit").get_data(as_text=True)

    assert "Conversation" in body
    assert "Working code" in body
    assert "print(&#39;draft&#39;)" in body
    assert "Back to automation" in body
    assert "/utilities/automations/a1" in body


def test_system_edit_page_404(app, client):
    _add(app, slug="sys", name="Sys", is_system=True, handler="file_sync")
    assert client.get("/utilities/automations/sys/edit").status_code == 404


def test_saved_locale_translates_system_automation_name_and_description(app, client):
    # System automations carry their English name/description in the DB, but the UI
    # shows the slug-keyed localized text (header + sidebar nav) instead.
    _add(app, slug="classify_labels", name="Classify labels",
         description="When a photo is indexed, label it.", is_system=True,
         handler="classify_labels")
    client.post("/settings/locale", data={"locale": "de"})
    body = client.get("/utilities/automations/classify_labels").get_data(as_text=True)

    assert "Labels klassifizieren" in body          # localized name (header + sidebar)
    assert "Offline-CLIP-Bilderkennung" in body     # localized description
    assert "Classify labels" not in body            # the English DB value is not shown


def test_custom_automation_name_is_not_translated(app, client):
    # Custom automation names are user data — shown verbatim regardless of locale.
    _add(app, slug="my-thing", name="Classify labels", is_system=False)
    client.post("/settings/locale", data={"locale": "de"})
    body = client.get("/utilities/automations/my-thing").get_data(as_text=True)

    assert "Classify labels" in body                # verbatim (not the system slug)
    assert "Labels klassifizieren" not in body


def test_create_adds_custom_automation(app, client):
    resp = client.post("/utilities/automations/create", data={"name": "Tag beaches"})
    assert resp.status_code == 302
    with app.app_context():
        a = db.session.query(Automation).filter_by(slug="tag-beaches").first()
        assert a is not None and a.is_system is False and a.enabled is False


def test_create_requires_name(app, client):
    assert client.post("/utilities/automations/create", data={"name": "  "}).status_code == 400


def test_create_validation_uses_saved_locale_and_error_code(client):
    client.post("/settings/locale", data={"locale": "de"})
    resp = client.post("/utilities/automations/create", data={"name": "  "})

    assert resp.status_code == 400
    assert resp.get_json() == {
        "error": "Automatisierungsname ist erforderlich",
        "code": "automation_name_required",
    }


def test_update_details_renames_and_describes(app, client):
    _add(app, name="Old", description=None)
    resp = client.post(
        "/utilities/automations/a1/details",
        data={"name": "New name", "description": "Tags beaches"},
    )
    assert resp.status_code == 302
    with app.app_context():
        a = db.session.query(Automation).filter_by(slug="a1").first()
        assert a.name == "New name"
        assert a.description == "Tags beaches"
        assert a.slug == "a1"  # slug stays stable on rename


def test_update_details_blank_description_clears(app, client):
    _add(app, description="something")
    client.post("/utilities/automations/a1/details", data={"name": "A1", "description": "  "})
    with app.app_context():
        assert db.session.query(Automation).filter_by(slug="a1").first().description is None


def test_update_details_requires_name(app, client):
    _add(app)
    assert client.post("/utilities/automations/a1/details", data={"name": " "}).status_code == 400


def test_update_details_system_rejected(app, client):
    _add(app, slug="sys", name="Sys", is_system=True, handler="file_sync")
    assert client.post("/utilities/automations/sys/details", data={"name": "x"}).status_code == 400


def _add_job(app, slug="a1", **kw):
    from yaffo.lib.db.models import Job
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug=slug).first()
        defaults = dict(name="find_duplicates", status="COMPLETED", automation_id=automation.id)
        defaults.update(kw)
        db.session.add(Job(**defaults))
        db.session.commit()


def test_run_now_fires_automation(app, client, monkeypatch):
    _add(app)
    calls = []
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.invoke_automation",
        lambda automation, context: calls.append((automation.slug, context)) or True,
    )
    resp = client.post("/utilities/automations/a1/run")
    assert resp.status_code == 202
    assert calls == [("a1", None)]  # fired with no event context, like a schedule tick


def test_run_now_refuses_a_file_sync_while_one_is_queued(app, client, monkeypatch, queue_store):
    _add(app, slug="sync", name="File sync", is_system=True, handler="file_sync")
    calls = []
    monkeypatch.setattr("yaffo.web.routes.utilities.automations.invoke_automation",
                        lambda automation, context: calls.append(automation.slug) or True)
    queue_store.insert_task("file_sync_task", [1], {})

    resp = client.post("/utilities/automations/sync/run")

    assert resp.status_code == 409 and resp.get_json()["code"] == "file_sync_running"
    assert calls == []
    _add(app, slug="other", name="Other")
    assert client.post("/utilities/automations/other/run").status_code == 202  # other automations aren't held up


def test_file_sync_runs_read_how_they_ended(app, client):
    _add(app, slug="sync", name="File sync", is_system=True, handler="file_sync")
    _add_job(app, slug="sync", id="r1", name="file_sync", task_count=1,
             job_data=json.dumps({"outcome": "in_sync"}))
    _add_job(app, slug="sync", id="r2", name="file_sync", task_count=1,
             job_data=json.dumps({"outcome": "started", "indexed": 3, "removed": 1}))
    _add_job(app, slug="sync", id="r3", name="file_sync", task_count=1, status="FAILED",
             error="None of the media folders is connected: /Volumes/Photos.",
             job_data=json.dumps({"outcome": "no_folder_connected"}))

    body = client.get("/utilities/automations/sync").get_data(as_text=True)

    assert "Already in sync" in body
    assert "Indexing 3 new files, removed 1 missing item" in body
    assert "Skipped: no media folder is connected" in body
    assert "None of the media folders is connected: /Volumes/Photos." in body


def test_schedule_scope_failure_appears_in_run_history(app, client):
    _add(app)
    _add_job(
        app, slug="a1", id="scope-failure", name="a1", status="FAILED",
        task_count=1, error_count=1, error="Scheduled folder is outside configured media directories",
        job_data=json.dumps({"dispatch_error_code": "invalid_scope", "trigger_id": 7}),
    )

    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)

    assert "Failed" in body
    assert "The scheduled scope is no longer valid" in body
    assert "Edit the trigger" in body


def test_only_unfinished_runs_offer_cancel(app, client):
    _add(app)
    _add_job(app, id="running", name="a1", status="RUNNING", task_count=4, completed_count=1)
    _add_job(app, id="done", name="a1", status="COMPLETED", task_count=1, completed_count=1)

    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)

    assert body.count('class="btn btn-danger btn-sm run-history-cancel"') == 1
    assert "/jobs/running/cancel-run" in body and "/jobs/done/cancel-run" not in body


def test_cancel_from_run_history_cancels_and_returns_the_row(app, client):
    from yaffo.lib.db.models import Job
    _add(app)
    _add_job(app, id="running", name="a1", status="RUNNING", task_count=4, completed_count=1)

    resp = client.post("/jobs/running/cancel-run",
                       data={"page": "/utilities/automations/a1", "show_label": "false"})

    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert body.strip().startswith('<li class="run-history-row')
    assert "Stopping" in body and "run-history-cancel" not in body  # its task hasn't stopped yet
    with app.app_context():
        job = db.session.get(Job, "running")
        assert job.status == "CANCELLED"
        job.completed_at = job.updated_at  # the task reaches its cancellation check
        db.session.commit()

    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)
    assert "Cancelled" in body and "Stopping" not in body


def test_cancel_from_run_history_leaves_a_finished_run_alone(app, client):
    from yaffo.lib.db.models import Job
    _add(app)
    _add_job(app, id="done", name="a1", status="COMPLETED", task_count=1, completed_count=1)

    assert client.post("/jobs/done/cancel-run").status_code == 200
    assert client.post("/jobs/missing/cancel-run").status_code == 404
    with app.app_context():
        assert db.session.get(Job, "done").status == "COMPLETED"


def _sync_pipeline(app, import_status="COMPLETED", index_status="RUNNING", **index_kw):
    """A started file sync (created at 10:00) and the import/index Jobs it queued."""
    from datetime import datetime
    at = datetime(2026, 9, 27, 10, 0)
    _add(app, slug="sync", name="File sync", is_system=True, handler="file_sync")
    _add_job(app, slug="sync", id="s1", name="file_sync", task_count=1, completed_count=1, created_at=at,
             job_data=json.dumps({"outcome": "started", "indexed": 40, "removed": 0,
                                  "import_job_id": "imp", "index_job_id": "idx"}))
    _add_job(app, slug="sync", id="imp", name="import_photos", status=import_status, task_count=40,
             completed_count=40, created_at=at)
    _add_job(app, slug="sync", id="idx", name="index_photos", status=index_status, task_count=40,
             created_at=at, **index_kw)


def test_a_started_sync_row_shows_its_import_and_index_progress(app, client):
    from datetime import timedelta
    from yaffo.lib.clock import utcnow
    _sync_pipeline(app, completed_count=24, estimated_completed_at=utcnow() + timedelta(minutes=12, seconds=30))

    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    assert body.count('class="run-history-row') == 1  # import/index fold into the sync's row
    assert "Running" in body and "60%" in body
    assert "Indexing 40 new files" in body
    assert "Indexing</span>" in body  # the step note
    assert "about 13 minutes left" in body
    assert "/jobs/s1/cancel-run" in body


def test_a_finished_sync_pipeline_reads_its_outcome(app, client):
    _sync_pipeline(app, index_status="COMPLETED", completed_count=37, error_count=3)

    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    assert "Completed with errors" in body
    assert "run-history-cancel" not in body


def test_cancelling_a_sync_row_cancels_the_work_it_started(app, client):
    from yaffo.lib.db.models import Job
    _sync_pipeline(app, import_status="RUNNING", index_status="PENDING")

    body = client.post("/jobs/s1/cancel-run").get_data(as_text=True)

    assert "Stopping" in body and "run-history-cancel" not in body
    with app.app_context():
        assert db.session.get(Job, "imp").status == "CANCELLED"
        assert db.session.get(Job, "idx").status == "CANCELLED"
        assert db.session.get(Job, "s1").status == "COMPLETED"  # the sync itself had already finished


def test_consecutive_in_sync_checks_collapse_into_one_row(app, client):
    from datetime import datetime, timedelta
    _add(app, slug="sync", name="File sync", is_system=True, handler="file_sync")
    start = datetime(2026, 9, 27, 1, 0)
    outcomes = ["in_sync", "in_sync", "no_folder_connected", "in_sync", "in_sync", "in_sync"]
    for hour, outcome in enumerate(outcomes):
        failed = outcome != "in_sync"
        _add_job(app, slug="sync", id=f"r{hour}", name="file_sync", task_count=1,
                 status="FAILED" if failed else "COMPLETED", error="No drive." if failed else None,
                 created_at=start + timedelta(hours=hour), started_at=start + timedelta(hours=hour),
                 job_data=json.dumps({"outcome": outcome}))

    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    assert body.count('class="run-history-row') == 3  # 3 checks, the failure, 2 checks
    assert "checked 3 times since" in body and "checked 2 times since" in body
    assert "Skipped: no media folder is connected" in body


def test_run_now_nothing_to_run_400(app, client, monkeypatch):
    _add(app)
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.invoke_automation",
        lambda automation, context: False,
    )
    resp = client.post("/utilities/automations/a1/run")
    assert resp.status_code == 400
    assert "Nothing to run" in resp.get_json()["error"]


def test_run_now_validation_uses_saved_locale_and_error_code(app, client, monkeypatch):
    _add(app)
    client.post("/settings/locale", data={"locale": "de"})
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.invoke_automation",
        lambda automation, context: False,
    )
    resp = client.post("/utilities/automations/a1/run")

    assert resp.status_code == 400
    assert resp.get_json() == {
        "error": "Noch nichts auszuführen — veröffentlichen Sie zuerst den Code der Automatisierung.",
        "code": "automation_not_runnable",
    }


def test_run_now_scoped_runs_over_photos_under_path(app, client, monkeypatch):
    """A path in the body scopes the run: photos under it become the EventContext
    the automation fires with (the live twin of the test-files dry run)."""
    _add(app)
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.media_repository.get_media_item_ids_under_path",
        lambda session, path: [11, 22, 33],
    )
    calls = []
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.invoke_automation",
        lambda automation, context: calls.append((automation.slug, context)) or True,
    )
    resp = client.post("/utilities/automations/a1/run", json={"path": "/media/2022"})
    assert resp.status_code == 202
    assert resp.get_json()["media_count"] == 3
    (slug, context), = calls
    assert slug == "a1"
    assert context.media_item_ids == [11, 22, 33]
    assert context.event_type == "manual"


def test_run_now_scoped_no_photos_under_path_400(app, client, monkeypatch):
    _add(app)
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.media_repository.get_media_item_ids_under_path",
        lambda session, path: [],
    )
    fired = []
    monkeypatch.setattr(
        "yaffo.web.routes.utilities.automations.invoke_automation",
        lambda automation, context: fired.append(context) or True,
    )
    resp = client.post("/utilities/automations/a1/run", json={"path": "/media/empty"})
    assert resp.status_code == 400
    assert "No indexed photos" in resp.get_json()["error"]
    assert fired == []  # didn't fire the automation


def test_run_now_unknown_404(app, client):
    assert client.post("/utilities/automations/nope/run").status_code == 404


def _run_buttons(client, slug="a1"):
    body = client.get(f"/utilities/automations/{slug}").get_data(as_text=True)
    return {
        "picker": 'js-run-files" data-mode="any"' in body,
        "plain": 'id="run-automation-button"' in body,
    }


def test_event_triggers_show_run_picker(app, client):
    """Every trigger an event → the automation runs over a picked path."""
    _add(app)
    _add_trigger(app, trigger_type=TRIGGER_TYPE_EVENT, enabled=True, event_type="media_indexed")
    buttons = _run_buttons(client)
    assert buttons["picker"] and not buttons["plain"]


def test_schedule_trigger_shows_run_picker(app, client):
    """A schedule trigger still uses the path-picking Run button."""
    _add(app)
    _add_trigger(app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True, cron="0 9 * * 1")
    buttons = _run_buttons(client)
    assert buttons["picker"] and not buttons["plain"]


def test_mixed_triggers_show_run_picker(app, client):
    """An event + a schedule trigger still uses the path-picking Run button."""
    _add(app)
    _add_trigger(app, trigger_type=TRIGGER_TYPE_EVENT, enabled=True, event_type="media_indexed")
    _add_trigger(app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True, cron="0 9 * * 1")
    buttons = _run_buttons(client)
    assert buttons["picker"] and not buttons["plain"]


def test_no_triggers_show_run_picker(app, client):
    """No triggers still uses the path-picking Run button; the server decides if it can run."""
    _add(app)
    buttons = _run_buttons(client)
    assert buttons["picker"] and not buttons["plain"]


def test_run_view_summarizes_batch_job():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="find_duplicates", status="COMPLETED",
              task_count=120, completed_count=118, error_count=2)
    view = run_view(job)
    assert view.summary == "118 of 120 processed, 2 errors"
    assert view.is_finished is True
    assert view.is_error is True  # error_count > 0


def test_run_view_flags_a_completed_run_with_errors_on_its_chip():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    with_errors = run_view(Job(id="j", name="index_photos", status="COMPLETED",
                               task_count=10, completed_count=9, error_count=1))
    assert (with_errors.status_label, with_errors.status_chip) == ("Completed with errors", "chip-warning")
    clean = run_view(Job(id="k", name="index_photos", status="COMPLETED",
                         task_count=10, completed_count=10, error_count=0))
    assert (clean.status_label, clean.status_chip) == ("Completed", "chip-success")


def test_run_view_never_shows_the_stored_message():
    """`message` is an English note for debugging and the assistant; a run reads
    from its kind (or its automation's name) instead."""
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="index_photos", status="COMPLETED",
              task_count=1, completed_count=1, message="Indexed {totalCount}/{taskCount} photos")
    view = run_view(job)
    assert view.summary == "Index photos"
    assert view.is_error is False


def test_run_view_shows_empty_automation_run_summary():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="empty", name="duplicate_scan", status="COMPLETED",
              automation_id=7, task_count=0, job_data='{"outcome": "no_media"}')
    view = run_view(job)
    assert view.summary == "No indexed media to process"
    assert view.status_label == "Completed"


def test_run_view_reads_a_system_automation_outcome_with_tuning_under_details():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="one-photo", name="classify_labels", status="COMPLETED",
              automation_id=6, task_count=1, completed_count=1,
              job_data='{"outcome": "labeled", "labeled": 0, "total": 1, '
                       '"details": {"threshold": 0.24, "max_labels": 4}}')
    view = run_view(job)
    assert view.summary == "Labeled 0 of 1 photo"
    assert view.status_label == "Completed"
    assert view.details == [("threshold", "0.24"), ("max_labels", "4")]


def test_run_view_moves_a_pre_codes_summary_sentence_to_details():
    """No migration: a system run recorded before outcome codes reads from its
    counts, with its old English sentence only under Details."""
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="old", name="classify_labels", status="COMPLETED",
              automation_id=6, task_count=40, completed_count=40,
              job_data='{"output": "labeled 12 of 40 photo(s) at threshold 0.24 (max 4 each)"}')
    view = run_view(job)
    assert view.summary == "40 of 40 processed"
    assert view.details == [("output", "labeled 12 of 40 photo(s) at threshold 0.24 (max 4 each)")]


def test_run_view_flags_failed():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="x", status="FAILED", task_count=1, error="boom")
    view = run_view(job)
    assert view.is_error is True
    assert view.problem == "The run stopped with an error."  # translated; no code recorded
    assert view.details == [("error", "boom")]  # the English, under Details
    assert view.assistant_error == "boom"


def test_run_view_computes_progress_for_in_progress():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="find_duplicates", status="RUNNING",
              task_count=50, completed_count=10, error_count=2)
    view = run_view(job)
    assert view.is_finished is False
    assert view.progress == 24  # (10 + 2) / 50


def test_run_view_progress_zero_when_no_task_count():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="x", status="RUNNING", task_count=0)
    assert run_view(job).progress == 0


def test_runs_fragment_polls_and_shows_in_progress(app, client):
    _add(app)
    _add_job(app, id="running", status="RUNNING", task_count=50,
             completed_count=10, error_count=0)
    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)
    assert 'hx-trigger="every 5s"' in body  # self-polls
    assert 'class="chip chip-warning"' in body
    assert "20%" in body  # 10 / 50
    assert "10 of 50 processed" in body


def test_runs_fragment_unknown_404(app, client):
    assert client.get("/utilities/automations/nope/runs").status_code == 404


def test_detail_page_shows_run_history(app, client):
    from datetime import datetime
    _add(app)
    _add_job(
        app,
        id="run1",
        task_count=10,
        completed_count=10,
        completed_at=datetime(2026, 7, 11, 21, 7, 2),
    )
    body = client.get("/utilities/automations/a1").get_data(as_text=True)
    assert "Run history" in body
    assert "10 of 10 processed" in body
    assert 'class="run-history-time"' in body
    assert 'data-local-datetime="2026-07-11T21:07:02+00:00"' in body


def test_detail_page_shows_classification_result_for_single_photo(app, client):
    _add(app, slug="classify_labels", name="Classify labels", is_system=True, handler="classify_labels")
    _add_job(app, slug="classify_labels", id="classify-one", name="classify_labels",
             task_count=1, completed_count=1,
             job_data='{"output": "labeled 0 of 1 photo(s) at threshold 0.24 (max 4 each)"}')
    body = client.get("/utilities/automations/classify_labels").get_data(as_text=True)
    assert "labeled 0 of 1 photo(s) at threshold 0.24 (max 4 each)" in body


def test_detail_page_run_history_empty_state(app, client):
    _add(app, enabled=False)
    body = client.get("/utilities/automations/a1").get_data(as_text=True)
    assert "Run history" in body
    assert "No runs yet" in body


def test_saved_locale_translates_run_history(app, client):
    _add(app, enabled=False)
    _add_job(app, id="running", status="RUNNING", task_count=50, completed_count=10)
    client.post("/settings/locale", data={"locale": "de"})
    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)

    assert "Ausführungsverlauf" in body
    assert "Läuft" in body
    assert "10 von 50 verarbeitet" in body


@pytest.mark.parametrize(
    ("slug", "name", "expected"),
    [
        ("classify_labels", "Classify labels", "Labels klassifizieren"),
        ("file_sync", "File sync", "Dateisynchronisierung"),
        ("export_photo_tag", "Export photo tag", "Foto-Tag exportieren"),
    ],
)
def test_saved_locale_translates_system_run_history_job_labels(app, client, slug, name, expected):
    _add(app, slug=slug, name=name, is_system=True, handler=slug)
    _add_job(app, slug=slug, id=f"{slug}-run", task_count=1, completed_count=1, message=name)
    client.post("/settings/locale", data={"locale": "de"})

    body = client.get(f"/utilities/automations/{slug}/runs").get_data(as_text=True)

    assert expected in body
    assert f'<span class="run-history-summary">{name}</span>' not in body


def test_saved_locale_translates_run_history_empty_state(app, client):
    _add(app, enabled=False)
    client.post("/settings/locale", data={"locale": "de"})
    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)

    assert "Noch keine Ausführungen — diese Automatisierung ist deaktiviert." in body


def test_recent_jobs_newest_first_and_scoped(app, client):
    from datetime import datetime
    from yaffo.lib.db.repositories import automation_repository as repo
    _add(app, slug="a1")
    _add(app, slug="a2", name="A2")
    _add_job(app, slug="a1", id="old", created_at=datetime(2026, 1, 1))
    _add_job(app, slug="a1", id="new", created_at=datetime(2026, 6, 1))
    _add_job(app, slug="a2", id="other")
    with app.app_context():
        a1 = db.session.query(Automation).filter_by(slug="a1").first()
        jobs = repo.get_recent_jobs(db.session, a1.id)
        assert [j.id for j in jobs] == ["new", "old"]  # newest first, a2's job excluded


def _add_system_assign_faces(app):
    """The seeded auto-assign-faces system automation, the one row that exposes a
    configurable threshold (see automation.automation_config)."""
    _add(
        app, slug="auto_assign_faces", name="Auto-assign faces",
        is_system=True, handler="auto_assign_faces", config={"threshold": 60},
    )


def _add_system_assign_location_name(app, config=None):
    _add(
        app,
        slug="assign_location_name",
        name="Assign location name",
        is_system=True,
        handler="assign_location_name",
        config=config or {},
    )


def _add_system_file_sync(app, config=None):
    _add(
        app,
        slug="file_sync",
        name="File sync",
        is_system=True,
        handler="file_sync",
        config=config or {},
    )


def test_config_saves_valid_threshold(app, client):
    _add_system_assign_faces(app)
    resp = client.post(
        "/utilities/automations/auto_assign_faces/config", data={"threshold": "70"}
    )
    assert resp.status_code == 302
    with app.app_context():
        a = db.session.query(Automation).filter_by(slug="auto_assign_faces").first()
        assert a.config == {
            "threshold": 70,  # 0-100 UI scale, stored as int
            "assign_multiple_matches": False,
            "ignore_unknown": False,
        }


def test_config_saves_auto_assign_checkboxes(app, client):
    _add_system_assign_faces(app)
    resp = client.post(
        "/utilities/automations/auto_assign_faces/config",
        data={"threshold": "70", "assign_multiple_matches": "on", "ignore_unknown": "on"},
    )
    assert resp.status_code == 302
    with app.app_context():
        a = db.session.query(Automation).filter_by(slug="auto_assign_faces").first()
        assert a.config == {"threshold": 70, "assign_multiple_matches": True, "ignore_unknown": True}


def _add_matchable_faces(app) -> list[int]:
    """Two people with three references between them, and 60 faces assigned to them
    (some to the wrong one), scattered so every outcome occurs. Returns the photo ids."""
    rng = np.random.default_rng(7)

    def unit(vector):
        return (vector / np.linalg.norm(vector)).astype(np.float32)

    base = rng.normal(size=512)
    references = [[unit(base + rng.normal(size=512)), unit(rng.normal(size=512))],
                  [unit(base + rng.normal(size=512))]]
    with app.app_context():
        people = [Person(name=f"Person {index}") for index in range(2)]
        for person, stages in zip(people, references):
            person.stage_embeddings = [
                PersonEmbedding(life_stage=stage, avg_embedding=serialize_embedding(reference))
                for stage, reference in zip(("child", "adult"), stages)
            ]
        no_gallery = Person(name="No references yet")
        db.session.add_all([*people, no_gallery])
        db.session.flush()
        photo_ids = []
        for index in range(61):
            shown = index % 2
            reference = references[shown][index % len(references[shown])]
            if index % 6 == 5:  # looks like both of them
                reference = references[0][0] + 0.95 * references[1][0]
            noise = unit(rng.normal(size=512)) * (index % 7) * 0.5
            photo = MediaItem(full_file_path=f"/photos/{index}.jpg")
            face = Face(embedding=serialize_embedding(unit(reference + noise)), status="ASSIGNED", media_item=photo)
            owner = no_gallery if index == 60 else people[1 - shown if index % 10 == 0 else shown]
            face.person_face = PersonFace(person=owner)
            db.session.add(face)
            db.session.flush()
            photo_ids.append(photo.id)
        db.session.commit()
        return photo_ids


@pytest.mark.parametrize("assign_multiple_matches", [False, True])
def test_match_preview_agrees_with_what_auto_assign_does(app, client, monkeypatch, assign_multiple_matches):
    _add_system_assign_faces(app)
    photo_ids = _add_matchable_faces(app)[:60]
    preview = client.get("/utilities/automations/auto_assign_faces/config/threshold/preview").get_json()
    outcomes = preview["best_match" if assign_multiple_matches else "clear_winner"]
    assert preview["total"] == 60  # the person without references can't be matched to

    seen = set()
    with app.app_context():
        owners = {row.face_id: row.person_id for row in db.session.query(PersonFace)}
        for ui_threshold in range(0, 101, 5):
            linked = []
            monkeypatch.setattr(
                auto_assign_faces_automation.person_repository, "bulk_link_faces_to_people",
                lambda session, links: linked.extend(links) or len(links),
            )
            auto_assign_faces_automation._assign_faces(
                db.session, FakeProgressReporter(), photo_ids, ui_threshold_to_similarity(ui_threshold),
                assign_multiple_matches=assign_multiple_matches,
            )
            same = sum(owners[face_id] == person_id for person_id, face_id in linked)
            assert outcomes["same_person"][ui_threshold] == same
            assert outcomes["other_person"][ui_threshold] == len(linked) - same
            assert sum(counts[ui_threshold] for counts in outcomes.values()) == 60
            seen |= {name for name, counts in outcomes.items() if counts[ui_threshold]}
    assert seen == set(outcomes) - ({"unclear"} if assign_multiple_matches else set())


def test_match_preview_without_assigned_faces(app, client):
    _add_system_assign_faces(app)
    preview = client.get("/utilities/automations/auto_assign_faces/config/threshold/preview").get_json()
    assert preview["total"] == 0
    assert preview["clear_winner"]["same_person"] == [0] * 101


def test_only_settings_that_declare_a_preview_have_one(app, client):
    _add_system_assign_faces(app)
    _add(app)
    base = "/utilities/automations"
    assert client.get(f"{base}/auto_assign_faces/config/assign_multiple_matches/preview").status_code == 404
    assert client.get(f"{base}/a1/config/threshold/preview").status_code == 404
    assert client.get(f"{base}/nope/config/threshold/preview").status_code == 404
    body = client.get(f"{base}/auto_assign_faces").get_data(as_text=True)
    assert body.count('class="config-preview"') == 1
    assert f'data-url="{base}/auto_assign_faces/config/threshold/preview"' in body


def test_label_settings_are_sliders_with_helper_text(app, client):
    _add(app, slug="classify_labels", name="Classify labels", is_system=True, handler="classify_labels",
         config={"confidence_threshold": 60, "max_labels": 7})
    body = client.get("/utilities/automations/classify_labels").get_data(as_text=True)
    assert ('<input type="range" id="config-confidence_threshold" name="confidence_threshold" '
            'min="0" max="100" step="1" value="60">') in body
    assert '<input type="range" id="config-max_labels" name="max_labels" min="1" max="20" step="1" value="7">' in body
    assert '<output class="slider-value" for="config-confidence_threshold">60%</output>' in body
    assert '<output class="slider-value" for="config-max_labels">7</output>' in body
    assert 'data-tooltip="How well a label must match' in body
    assert 'data-tooltip="At most this many labels' in body


def test_every_declared_preview_has_a_builder():
    declared = {field.preview for fields in AUTOMATION_CONFIG.values() for field in fields if field.preview}
    assert declared == set(CONFIG_PREVIEWS)


def test_config_rejects_out_of_range(app, client):
    _add_system_assign_faces(app)
    resp = client.post(
        "/utilities/automations/auto_assign_faces/config", data={"threshold": "150"}
    )
    assert resp.status_code == 400
    with app.app_context():
        a = db.session.query(Automation).filter_by(slug="auto_assign_faces").first()
        assert a.config == {"threshold": 60}  # unchanged


def test_config_rejects_non_numeric(app, client):
    _add_system_assign_faces(app)
    resp = client.post(
        "/utilities/automations/auto_assign_faces/config", data={"threshold": "high"}
    )
    assert resp.status_code == 400


def test_config_validation_uses_saved_locale_and_error_code(app, client):
    _add_system_assign_faces(app)
    client.post("/settings/locale", data={"locale": "de"})
    resp = client.post(
        "/utilities/automations/auto_assign_faces/config", data={"threshold": "high"}
    )

    assert resp.status_code == 400
    assert resp.get_json() == {
        "error": "Übereinstimmungsschwelle muss eine Zahl sein.",
        "code": "config_value_not_numeric",
    }


def test_config_renders_distance_input_for_assign_location_name(app, client):
    _add_system_assign_location_name(
        app,
        config={"nearby_radius": 10, "nearby_radius_unit": "km", "nearby_radius_kilometers": 10},
    )
    client.post("/settings/distance-unit", data={"distance_unit": "km"})

    body = client.get("/utilities/automations/assign_location_name").get_data(as_text=True)

    assert "distance-input" in body
    assert "Nearby radius" in body
    assert 'name="nearby_radius_unit"' in body
    assert 'value="km" selected' in body
    assert 'value="10.0"' in body or 'value="10"' in body
    assert "metres" not in body


def test_config_saves_distance_value_and_unit(app, client):
    _add_system_assign_location_name(app)

    resp = client.post(
        "/utilities/automations/assign_location_name/config",
        data={
            "reuse_nearby_enabled": "on",
            "nearby_radius": "2.5",
            "nearby_radius_unit": "km",
            "reverse_geocode_enabled": "",
            "overwrite_existing": "",
        },
    )

    assert resp.status_code == 302
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug="assign_location_name").one()
        assert automation.config["nearby_radius"] == 2.5
        assert automation.config["nearby_radius_unit"] == "km"
        assert automation.config["nearby_radius_kilometers"] == 2.5


def test_file_sync_config_renders_face_detection_presets(app, client):
    _add_system_file_sync(
        app,
        config={
            "face_detection_threshold": "low",
            "face_detection_size": "large",
        },
    )

    body = client.get("/utilities/automations/file_sync").get_data(as_text=True)

    assert "Face detection strictness" in body
    assert "Face scan detail" in body
    assert 'data-tooltip="How sure Yaffo must be' in body
    assert 'data-tooltip="How closely Yaffo looks' in body
    assert 'name="face_detection_threshold"' in body
    assert 'class="searchable-select" data-search-disabled' in body
    assert 'value="low" selected' in body
    assert 'name="face_detection_size"' in body
    assert 'value="large" selected' in body
    assert "Thorough" in body


def test_file_sync_config_saves_face_detection_presets(app, client):
    _add_system_file_sync(app)

    resp = client.post(
        "/utilities/automations/file_sync/config",
        data={
            "face_detection_threshold": "high",
            "face_detection_size": "small",
        },
    )

    assert resp.status_code == 302
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug="file_sync").one()
        assert automation.config == {
            "face_detection_threshold": "high",
            "face_detection_size": "small",
        }


def test_file_sync_config_rejects_unknown_face_detection_preset(app, client):
    _add_system_file_sync(app, config={"face_detection_threshold": "medium"})

    resp = client.post(
        "/utilities/automations/file_sync/config",
        data={
            "face_detection_threshold": "extreme",
            "face_detection_size": "medium",
        },
    )

    assert resp.status_code == 400
    assert resp.get_json()["code"] == "config_value_unsupported"
    with app.app_context():
        automation = db.session.query(Automation).filter_by(slug="file_sync").one()
        assert automation.config == {"face_detection_threshold": "medium"}


def test_config_rejected_for_non_configurable(app, client):
    _add(app)  # a plain custom automation declares no config fields
    assert client.post("/utilities/automations/a1/config", data={"threshold": "0.8"}).status_code == 400


def test_detail_page_shows_configure_for_configurable(app, client):
    _add_system_assign_faces(app)
    body = client.get("/utilities/automations/auto_assign_faces").get_data(as_text=True)
    assert 'id="automation-configure-panel"' in body
    assert body.count('class="settings-section sync-step collapsible-panel"') == 2
    assert '<input type="range" id="config-threshold" name="threshold" min="0" max="100" step="1" value="60">' in body
    assert '<output class="slider-value" for="config-threshold">60%</output>' in body
    assert 'data-tooltip="How alike a face must look' in body
    assert 'data-tooltip="When on, a face that looks like more than one person' in body
    assert body.index('id="automation-trigger-panel"') < body.index('id="automation-configure-panel"')
    assert body.index('id="automation-configure-panel"') < body.index('id="automation-runs"')
    assert 'btn-secondary btn-sm">Configure</span>' not in body
    assert 'btn-secondary btn-sm">Edit triggers</span>' not in body


def test_detail_page_hides_configure_when_no_config(app, client):
    _add(app)
    body = client.get("/utilities/automations/a1").get_data(as_text=True)
    assert 'id="automation-configure-panel"' not in body


def test_delete_removes_custom(app, client):
    _add(app)
    assert client.post("/utilities/automations/a1/delete").status_code == 302
    with app.app_context():
        assert db.session.query(Automation).filter_by(slug="a1").first() is None


def test_delete_system_rejected(app, client):
    _add(app, slug="sys", name="Sys", is_system=True, handler="file_sync")
    assert client.post("/utilities/automations/sys/delete").status_code == 400


def test_toggle_enabled_flips(app, client):
    _add(app, enabled=False)
    page = client.get("/utilities/automations/a1").get_data(as_text=True)
    assert 'role="switch"' in page and 'aria-label="A1" aria-checked="false"' in page
    assert client.post("/utilities/automations/a1/enabled").status_code == 204
    with app.app_context():
        assert db.session.query(Automation).filter_by(slug="a1").first().enabled is True
    page = client.get("/utilities/automations/a1").get_data(as_text=True)
    assert 'aria-label="A1" aria-checked="true"' in page


def test_edit_triggers_page_renders(app, client):
    _add(app, name="Renders")
    _add_trigger(app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True, cron="0 9 * * 1")
    resp = client.get("/utilities/automations/a1/triggers/edit")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Renders" in body
    assert "data-cron-builder" in body  # the full editor is present on this screen


def test_saved_locale_translates_trigger_editor(app, client):
    _add(app, name="Automatisierung")
    _add_trigger(app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True, cron="0 9 * * 1")
    _add_trigger(app, trigger_type=TRIGGER_TYPE_EVENT, enabled=True, event_type="media_indexed")
    client.post("/settings/locale", data={"locale": "de"})
    body = client.get("/utilities/automations/a1/triggers/edit").get_data(as_text=True)

    assert "Auslöser · Automatisierung" in body
    assert "Zurück zur Automatisierung" in body
    assert "Zeitplan" in body
    assert "Ereignis" in body
    assert "Medien indiziert" in body
    assert "Zeitplan speichern" in body


def test_edit_triggers_unknown_404(app, client):
    assert client.get("/utilities/automations/nope/triggers/edit").status_code == 404


def test_detail_page_embeds_trigger_editor_above_run_history(app, client):
    _add(app)
    body = client.get("/utilities/automations/a1").get_data(as_text=True)
    assert 'id="automation-trigger-panel"' in body
    assert 'class="settings-section sync-step collapsible-panel"' in body
    assert "data-cron-builder" in body
    assert body.index('id="automation-trigger-panel"') < body.index('id="automation-runs"')


def test_save_schedule_adds_trigger(app, client):
    # the cron is composed client-side by the builder and posted as `cron`; an empty
    # edit_trigger_id means "add", not "edit"
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "*/30 * * * *", "edit_trigger_id": ""},
    )
    assert resp.status_code == 200
    triggers = _triggers(app)
    assert len(triggers) == 1
    assert triggers[0].trigger_type == TRIGGER_TYPE_SCHEDULE
    assert triggers[0].cron == "*/30 * * * *"
    assert triggers[0].enabled is True
    assert triggers[0].next_run_at is None  # left for the dispatcher to initialise


def test_save_schedule_rejects_bad_cron(app, client):
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "not a cron"},
    )
    assert resp.status_code == 200
    assert "valid 5-field cron" in resp.get_data(as_text=True)
    assert _triggers(app) == []


def test_save_schedule_validation_uses_saved_locale(app, client):
    _add(app)
    client.post("/settings/locale", data={"locale": "de"})
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "not a cron"},
    )

    assert resp.status_code == 200
    assert "Geben Sie einen gültigen 5-Feld-Cron-Ausdruck ein" in resp.get_data(as_text=True)


def test_save_schedule_edits_existing(app, client):
    from datetime import datetime
    _add(app)
    tid = _add_trigger(
        app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True,
        cron="* * * * *", next_run_at=datetime(2026, 1, 1),
    )
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "0 9 * * 1", "edit_trigger_id": tid},
    )
    assert resp.status_code == 200
    triggers = _triggers(app)
    assert len(triggers) == 1  # edited in place, not added
    assert triggers[0].cron == "0 9 * * 1"
    assert triggers[0].next_run_at is None  # reset so the dispatcher recomputes


def test_schedule_scope_is_saved_and_invalid_folder_rejected(app, client, tmp_path):
    from yaffo.lib.db.repositories import media_dir_repository

    _add(app)
    root = tmp_path / "library"
    root.mkdir()
    folder = root / "trip"
    folder.mkdir()
    with app.app_context():
        media_dir = media_dir_repository.add_media_dir(db.session, str(root))
        media_dir_id = media_dir.id
    response = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "0 9 * * *",
              "scope_type": "paths", "folder_paths": str(folder)},
    )
    assert response.status_code == 200
    trigger = _triggers(app)[0]
    assert trigger.config == {"scope_type": "paths", "media_dir_ids": [], "folder_paths": [str(folder)]}
    assert "1 path" in response.get_data(as_text=True)

    response = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "0 9 * * *",
              "edit_trigger_id": trigger.id, "scope_type": "media_dirs",
              "media_dir_ids": media_dir_id},
    )
    assert response.status_code == 200
    assert _triggers(app)[0].config == {"scope_type": "media_dirs", "media_dir_ids": [media_dir_id], "folder_paths": []}

    response = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "0 9 * * *",
              "scope_type": "paths", "folder_paths": str(tmp_path / "outside")},
    )
    assert response.status_code == 200
    assert len(_triggers(app)) == 1


def test_save_schedule_edit_unknown_id_404(app, client):
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "save_schedule", "cron": "0 9 * * 1", "edit_trigger_id": "999"},
    )
    assert resp.status_code == 404


def test_add_event_trigger(app, client):
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "add_event", "new_event_type": "media_indexed"},
    )
    assert resp.status_code == 200
    triggers = _triggers(app)
    assert len(triggers) == 1
    assert triggers[0].trigger_type == TRIGGER_TYPE_EVENT
    assert triggers[0].event_type == "media_indexed"


def test_add_event_rejects_unknown_type(app, client):
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "add_event", "new_event_type": "made_up"},
    )
    assert resp.status_code == 200
    assert _triggers(app) == []


def test_add_event_validation_uses_saved_locale(app, client):
    _add(app)
    client.post("/settings/locale", data={"locale": "de"})
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "add_event", "new_event_type": "made_up"},
    )

    assert resp.status_code == 200
    assert "Wählen Sie einen Ereignistyp aus." in resp.get_data(as_text=True)


def test_remove_trigger(app, client):
    _add(app)
    tid = _add_trigger(app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True, cron="* * * * *")
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "remove", "trigger_id": tid},
    )
    assert resp.status_code == 200
    assert _triggers(app) == []


def test_toggle_trigger_enabled(app, client):
    _add(app)
    tid = _add_trigger(app, trigger_type=TRIGGER_TYPE_SCHEDULE, enabled=True, cron="* * * * *")
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "toggle", "trigger_id": tid},
    )
    assert _triggers(app)[0].enabled is False
    assert 'aria-label="Schedule * * * * *" aria-checked="false"' in resp.get_data(as_text=True)


def test_validate_cron_endpoint(app, client):
    assert client.get("/utilities/automations/validate-cron?cron=0+9+*+*+1").get_json() == {"valid": True}
    assert client.get("/utilities/automations/validate-cron?cron=nope").get_json() == {"valid": False}
    assert client.get("/utilities/automations/validate-cron").get_json() == {"valid": False}


def test_trigger_action_on_system_automation_allowed(app, client):
    _add(app, slug="sys", name="Sys", is_system=True, handler="file_sync")
    resp = client.post(
        "/utilities/automations/sys/triggers",
        data={"action": "save_schedule", "cron": "0 * * * *"},
    )
    assert resp.status_code == 200
    assert len(_triggers(app, slug="sys")) == 1


def test_trigger_unknown_action_400(app, client):
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "bogus"},
    )
    assert resp.status_code == 400


def test_trigger_missing_id_404(app, client):
    _add(app)
    resp = client.post(
        "/utilities/automations/a1/triggers",
        data={"action": "remove", "trigger_id": "999"},
    )
    assert resp.status_code == 404


def test_test_files_runs_against_photos_under_path(app, client):
    from yaffo.lib.db.models import MediaItem
    _add(app, published_code="print(len(ctx['media_item_ids']))")
    with app.app_context():
        db.session.add_all([
            MediaItem(full_file_path="/media/trip/a.jpg"),
            MediaItem(full_file_path="/media/trip/b.jpg"),
            MediaItem(full_file_path="/media/other/c.jpg"),
        ])
        db.session.commit()
    data = client.post("/utilities/automations/a1/test-files", json={"path": "/media/trip"}).get_json()
    assert data["context"]["type"] == "files"
    assert len(data["context"]["media_item_ids"]) == 2
    assert data["output"] == ["2"]


def test_test_files_prefers_working_code(app, client):
    _add(app, working_code="print('draft')", published_code="print('live')")
    data = client.post("/utilities/automations/a1/test-files", json={"path": "/x"}).get_json()
    assert data["code_source"] == "working"
    assert data["output"] == ["draft"]


def test_test_files_records_mutating_action_without_performing(app, client):
    from yaffo.lib.db.models import MediaItem, Tag
    _add(app, published_code="tag_media_items([{'media_item_id': pid, 'name': 'beach'} for pid in ctx['media_item_ids']])")
    with app.app_context():
        db.session.add(MediaItem(full_file_path="/media/a.jpg"))
        db.session.commit()
    data = client.post("/utilities/automations/a1/test-files", json={"path": "/media/a.jpg"}).get_json()
    assert data["success"] is True
    assert data["actions"][0]["summary"] == "Tag 1 photo(s)"
    assert data["actions"][0]["name"] == "tag_media_items"
    with app.app_context():
        assert db.session.query(Tag).count() == 0  # dry run performed no tagging


def test_test_files_requires_path(app, client):
    _add(app, published_code="print('x')")
    assert client.post("/utilities/automations/a1/test-files", json={}).status_code == 400


def test_test_files_no_code_400(app, client):
    _add(app, working_code=None, published_code=None)
    assert client.post("/utilities/automations/a1/test-files", json={"path": "/x"}).status_code == 400


def test_test_files_unknown_404(app, client):
    assert client.post("/utilities/automations/nope/test-files", json={"path": "/x"}).status_code == 404


def test_cancel_settles_to_accepted(app, client):
    from yaffo.lib.db.models import AUTOMATION_STATUS_IN_PROGRESS
    _add(app, status=AUTOMATION_STATUS_IN_PROGRESS)
    assert client.post("/utilities/automations/a1/cancel").status_code == 204
    with app.app_context():
        assert db.session.query(Automation).filter_by(slug="a1").first().status == AUTOMATION_STATUS_ACCEPTED


@pytest.mark.parametrize("status,error_count,error,show_help", [
    ("FAILED", 0, None, True),
    ("COMPLETED", 2, None, True),
    ("RUNNING", 1, None, True),
    ("COMPLETED", 0, 'Test <error> "details"', True),
    ("COMPLETED", 0, None, False),
])
@pytest.mark.parametrize("suffix", ["", "/runs"])
def test_run_error_help_on_page_and_polled_fragment(app, client, api_keys, status, error_count, error, show_help, suffix):
    api_keys.set("anthropic", "key")
    _add(app)
    _add_job(app, id="help-run", status=status, task_count=3,
             completed_count=1, error_count=error_count, error=error)
    response = client.get(f"/utilities/automations/a1{suffix}")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert ('data-job-id="help-run"' in body) is show_help
    if show_help:
        assert 'data-automation="a1"' in body
        assert 'aria-label="Ask Yaffo about this run"' in body
        assert 'data-page="/utilities/automations/a1"' in body
        if error:
            assert 'data-error="Test &lt;error&gt; &#34;details&#34;"' in body
            assert "<summary>Details</summary>" in body  # the English error sits under Details
            # kept across the 5s refresh swaps, so an opened panel stays open
            assert 'id="run-history-details-help-run" hx-preserve="true"' in body


def test_run_error_help_hidden_without_assistant_key(app, client):
    _add(app)
    _add_job(app, id="help-run", status="FAILED", error="test")
    body = client.get("/utilities/automations/a1/runs").get_data(as_text=True)
    assert 'data-assistant-help' not in body


def test_a_sync_row_reads_stopping_until_its_cancelled_work_stops(app, client):
    """Scenario 24: after a cascade cancel the row reads Stopping while either linked
    Job is still stopping, and Cancelled once both have."""
    from datetime import datetime
    from yaffo.lib.db.models import Job
    _sync_pipeline(app, import_status="CANCELLED", index_status="CANCELLED")

    assert "Stopping" in client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    with app.app_context():
        db.session.get(Job, "imp").completed_at = datetime(2026, 9, 27, 10, 1)
        db.session.commit()
    assert "Stopping" in client.get("/utilities/automations/sync/runs").get_data(as_text=True)  # index still stopping

    with app.app_context():
        db.session.get(Job, "idx").completed_at = datetime(2026, 9, 27, 10, 1)
        db.session.commit()
    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)
    assert "Cancelled" in body and "Stopping" not in body


def test_an_estimate_already_passed_does_not_promise_under_a_minute():
    """Scenario 49: a stalled job's estimate slips into the past; the row shouldn't
    keep saying "less than a minute left" indefinitely."""
    from datetime import datetime, timedelta
    from yaffo.web.routes.utilities.run_history import _eta_note
    now = datetime(2026, 9, 27, 12, 0)
    assert _eta_note(now + timedelta(seconds=30), now) == "less than a minute left"  # still ahead: fine
    assert _eta_note(now - timedelta(minutes=10), now) != "less than a minute left"


def test_a_sync_whose_import_failed_reads_failed(app, client):
    """Scenario 52a: a failed stage makes the whole pipeline row Failed."""
    _sync_pipeline(app, import_status="FAILED", index_status="COMPLETED")

    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    assert "Failed" in body and "run-history-cancel" not in body


def test_a_sync_whose_linked_jobs_were_dismissed_falls_back_to_its_own_record(app, client):
    """Scenario 52b: with the import/index Jobs dismissed, the row is the sync's own
    record: Completed, with what it queued."""
    from yaffo.lib.db.models import Job
    _sync_pipeline(app, index_status="COMPLETED")
    with app.app_context():
        for job_id in ("imp", "idx"):
            db.session.delete(db.session.get(Job, job_id))
        db.session.commit()

    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    assert body.count('class="run-history-row') == 1
    assert "Completed" in body and "Indexing 40 new files" in body


def test_cancel_route_keeps_show_label_and_drops_an_unsafe_page(app, client):
    """Scenario 56: the re-rendered row keeps the list's show_label, and a page that
    isn't an app path never reaches the markup."""
    _add(app)
    _add_job(app, id="running", name="find_duplicates", status="RUNNING", task_count=4, message="Scan")

    labelled = client.post("/jobs/running/cancel-run",
                           data={"page": "//evil.example/x", "show_label": "true"}).get_data(as_text=True)

    assert "run-history-label" in labelled
    assert "evil.example" not in labelled

    _add_job(app, id="running2", name="find_duplicates", status="RUNNING", task_count=4, message="Scan")
    unlabelled = client.post("/jobs/running2/cancel-run", data={"show_label": "maybe"}).get_data(as_text=True)
    assert "run-history-label" not in unlabelled  # not a boolean: default off


def test_saved_locale_translates_the_new_run_history_strings(app, client):
    """Scenario 57: today's new run-history strings are translated like the rest."""
    from datetime import timedelta
    from yaffo.lib.clock import utcnow
    _sync_pipeline(app, completed_count=24, estimated_completed_at=utcnow() + timedelta(minutes=12))
    client.post("/settings/locale", data={"locale": "de"})

    body = client.get("/utilities/automations/sync/runs").get_data(as_text=True)

    assert 'run-history-note">Indexing</span>' not in body
    assert "minutes left" not in body


@pytest.mark.parametrize(("seconds_left", "expected"), [
    (30, "less than a minute left"),
    (59 * 60, "about 59 minutes left"),
    (60 * 60, "about 1 hour left"),
    (62 * 60, "about 1 hour left"),          # 62 min -> nearest 5 is 60
    (63 * 60, "about 1 h 5 min left"),
    (95 * 60, "about 1 h 35 min left"),
    (150 * 60, "about 2 h 30 min left"),     # no round-half-to-even surprise
    (121 * 60, "about 2 hours left"),
    (598 * 60, "about 10 hours left"),       # rounds up into whole hours
    (600 * 60, "about 10 hours left"),
    (659 * 60, "about 10 hours left"),       # past ten hours: whole hours, rounded down
])
def test_time_left_reads_in_hours_and_minutes(seconds_left, expected):
    from datetime import datetime, timedelta
    from yaffo.web.routes.utilities.run_history import _eta_note
    now = datetime(2026, 9, 27, 12, 0)
    assert _eta_note(now + timedelta(seconds=seconds_left), now) == expected


@pytest.mark.parametrize(("data", "summary"), [
    ({"outcome": "labeled", "labeled": 12, "total": 40}, "Labeled 12 of 40 photos"),
    ({"outcome": "assigned", "faces": 1, "photos": 3}, "Assigned 1 face"),
    ({"outcome": "assigned", "faces": 5, "photos": 3}, "Assigned 5 faces"),
    ({"outcome": "assigned", "faces": 1, "photos": 3, "ignored": 2}, "Assigned 1 face · Ignored 2 unknown faces"),
    ({"outcome": "named", "named": 2, "total": 9}, "Named the location of 2 of 9 photos"),
    ({"outcome": "geotagged", "geotagged": 0, "total": 1}, "Geotagged 0 of 1 photo"),
    ({"outcome": "written", "written": 7, "total": 8}, "Wrote metadata to 7 of 8 files"),
    ({"outcome": "no_media"}, "No indexed media to process"),
])
def test_system_automation_outcomes_read_as_sentences(data, summary):
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="x", status="COMPLETED", automation_id=1, task_count=1, completed_count=1,
              job_data=json.dumps(data))
    assert run_view(job).summary == summary


def test_a_custom_scripts_output_is_shown_as_is():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Automation, Job
    job = Job(id="j", name="tag-cats", status="COMPLETED", automation_id=1, task_count=1, completed_count=1,
              job_data=json.dumps({"output": ["tagged 3 cats"]}))
    job.automation = Automation(slug="tag-cats", name="Tag cats", is_system=False)
    view = run_view(job)
    assert view.summary == "tagged 3 cats"
    assert view.details == []  # one line: the summary already shows all of it


def test_a_custom_scripts_last_line_is_its_summary_with_the_full_output_under_details():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Automation, Job
    output = ["checking 40 photos", "photo 7: cat", "", "Tagged 12 of 40 photos"]
    job = Job(id="j", name="tag-cats", status="COMPLETED", automation_id=1, task_count=1, completed_count=1,
              job_data=json.dumps({"output": output}))
    job.automation = Automation(slug="tag-cats", name="Tag cats", is_system=False)
    view = run_view(job)
    assert view.summary == "Tagged 12 of 40 photos"
    assert view.details == [("output", "checking 40 photos\nphoto 7: cat\nTagged 12 of 40 photos")]


def test_a_failed_custom_scripts_output_stays_reachable_under_details():
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Automation, Job
    job = Job(id="j", name="tag-cats", status="FAILED", automation_id=1, task_count=1, error_count=1,
              error="NameError: tagg", job_data=json.dumps({"output": ["starting"], "problem": "script_error"}))
    job.automation = Automation(slug="tag-cats", name="Tag cats", is_system=False)
    view = run_view(job)
    assert view.problem == "The script stopped with an error."
    assert view.details == [("error", "NameError: tagg"), ("output", "starting")]


@pytest.mark.parametrize("outcome", ["no_media_dirs", "no_thumbnail_dir", "no_folder_connected"])
def test_a_skipped_file_sync_reads_skipped(outcome):
    from yaffo.web.routes.utilities.run_history import run_view
    from yaffo.lib.db.models import Job
    job = Job(id="j", name="file_sync", status="FAILED", task_count=1,
              job_data=json.dumps({"outcome": outcome}), error="No media folders are configured.")
    view = run_view(job)
    assert (view.status_label, view.status_chip) == ("Skipped", "chip-warning")
    assert view.problem is None  # the summary already says why
    assert view.details == [("error", "No media folders are configured.")]


def test_problem_lines_are_rendered_from_their_codes():
    from yaffo.web.routes.utilities.run_history import problem_text
    from yaffo.lib.db.models import Job

    def text(data, status="COMPLETED"):
        return problem_text(Job(id="j", name="x", status=status, job_data=json.dumps(data)))

    assert text({"problem": "media_folder_empty", "problem_params": {"roots": ["/Volumes/Photos"], "count": 3}}) == (
        "These media folders hold no files, so 3 items under them were left alone: /Volumes/Photos. "
        "Check the drive is connected, or remove the folder in Settings.")
    assert text({"problem": "items_unprocessed", "problem_params": {"count": 1}}) == (
        "1 item was never processed because a background worker stopped unexpectedly.")
    assert text({"problem": "worker_stopped"}, "FAILED") == "The background worker stopped unexpectedly."
    assert text({"problem": "script_timeout"}, "FAILED") == "The script ran past its time limit."
    assert text({}) is None


@pytest.mark.parametrize(("name", "data", "expected"), [
    ("import_photos", None, "Imported 3/10 photos"),
    ("index_photos", None, "Indexed 3/10 photos"),
    ("find_duplicates", None, "Processed 3/10 media items"),
    ("remove_duplicates", {"action_type": "trash"}, "Moved 3/10 files to the trash"),
    ("remove_duplicates", {"action_type": "delete"}, "Deleted 3/10 files"),
    ("remove_duplicates", {"action_type": "moveFolder", "destination_folder": "/tmp/dupes"},
     "Moved 3/10 files to /tmp/dupes"),
    ("remove_duplicates", None, "Processed 3/10 files"),
])
def test_job_card_progress_reads_from_the_kind_for_a_job_or_its_dict(name, data, expected):
    from yaffo.web.routes.utilities.run_history import job_progress_text
    from yaffo.lib.db.models import Job
    job = Job(id="j", name=name, status="RUNNING", task_count=10, completed_count=2, error_count=1,
              cancelled_count=0, message="ignored", job_data=json.dumps(data) if data else None)
    assert job_progress_text(job) == expected
    assert job_progress_text(job.to_dict_with_view_props()) == expected  # the card's other input

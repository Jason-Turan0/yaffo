"""Unit tests for custom-automation run recording (automation/automation_runs).

run_and_record runs a custom automation's sandboxed code and writes the run to the
Job table (tagged with automation_id) -- a COMPLETED job on success, a FAILED job
with the error on a bad script. Run against a throwaway SQLite DB; data_query is
faked so the script needn't hit real photo data.
"""
import json
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from yaffo.lib.trash import no_trash
from yaffo.lib.automation.automation_runs import RunOutcome, record_run, run_and_record
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    Automation,
    Job,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
)
from yaffo.lib.automation import automation_runs

pytestmark = pytest.mark.unit


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess
    engine.dispose()


def _custom_automation(session, slug, code):
    automation = Automation(
        slug=slug, name=slug.title(), is_system=False, enabled=True,
        handler=None, published_code=code,
    )
    session.add(automation)
    session.commit()
    return automation


def test_successful_run_writes_completed_job(session, monkeypatch):
    monkeypatch.setattr(
        "yaffo.lib.automation.sandbox.automation_actions.resolve_query",
        lambda s, q: [{"id": 1}, {"id": 2}],
    )
    automation = _custom_automation(
        session, "logger",
        'rows = data_query({"source": "media_items", "limit": 2})\n'
        'for r in rows:\n    print(r)',
    )

    job = run_and_record(session, automation, None, no_trash)

    assert job.automation_id == automation.id
    assert job.name == automation.slug
    assert job.status == JOB_STATUS_COMPLETED
    assert job.completed_count == 1
    assert job.started_at is not None and job.completed_at is not None
    # captured print output is persisted on the job
    assert "output" in json.loads(job.job_data)
    assert len(json.loads(job.job_data)["output"]) == 2

    # and it's discoverable via the automation -> jobs relationship
    assert session.query(Job).filter_by(automation_id=automation.id).count() == 1


def test_report_progress_counts_are_kept_not_clobbered(session):
    """A custom script that calls report_progress keeps the counts it reported — the
    run finaliser must not overwrite completed_count with its single-unit default."""
    automation = _custom_automation(
        session, "progressive",
        "total = 5\nfor i in range(total):\n    report_progress(i + 1, total)\n",
    )

    job = run_and_record(session, automation, None, no_trash)

    assert job.status == JOB_STATUS_COMPLETED
    assert job.task_count == 5
    assert job.completed_count == 5  # not 1


def test_bad_script_writes_failed_job(session):
    automation = _custom_automation(session, "broken", "this is ( not valid starlark")

    job = run_and_record(session, automation, None, no_trash)

    assert job.status == JOB_STATUS_FAILED
    assert job.error_count == 1
    assert job.error
    assert job.automation_id == automation.id


def _system_automation(session, slug):
    automation = Automation(
        slug=slug, name=slug.title(), is_system=True, enabled=True, handler=slug,
    )
    session.add(automation)
    session.commit()
    return automation


def test_record_run_writes_completed_job(session):
    """A system automation's run is recorded as a COMPLETED Job with the work's
    outcome code and numbers in job_data (tuning values under "details"),
    discoverable via jobs.automation_id. record_run hands the
    work a ProgressReporter bound to the run's Job, and the counts it reports land on
    the Job."""
    automation = _system_automation(session, "assign_location_name")
    reporters = []

    def work(progress_reporter):
        reporters.append(progress_reporter)
        progress_reporter.progress_update(5, 3, 0, 0)
        return RunOutcome("named", {"named": 3, "total": 5}, {"radius_km": 1.5})

    job = record_run(session, automation, work)

    assert len(reporters) == 1
    assert reporters[0].job_id == job.id
    assert job.automation_id == automation.id
    assert job.name == automation.slug
    assert job.status == JOB_STATUS_COMPLETED
    assert job.task_count == 5
    assert job.completed_count == 3
    assert job.started_at is not None and job.completed_at is not None
    assert json.loads(job.job_data) == {"outcome": "named", "named": 3, "total": 5, "details": {"radius_km": 1.5}}
    assert session.query(Job).filter_by(automation_id=automation.id).count() == 1


def test_record_run_captures_work_failure(session):
    """If the work raises, the run is a FAILED Job (error recorded, not re-raised).
    The work is still handed a ProgressReporter bound to the run's Job."""
    automation = _system_automation(session, "export_photo_tag")
    reporters = []

    def boom(progress_reporter) -> str:
        reporters.append(progress_reporter)
        raise RuntimeError("disk on fire")

    job = record_run(session, automation, boom)  # must not raise

    assert len(reporters) == 1
    assert reporters[0].job_id == job.id
    assert job.status == JOB_STATUS_FAILED
    assert "disk on fire" in job.error
    assert json.loads(job.job_data) == {"problem": "task_error"}
    assert job.automation_id == automation.id
    assert job.completed_at is not None


def _locked():
    return OperationalError("UPDATE jobs SET completed_count=?", {}, sqlite3.OperationalError("database is locked"))


def test_record_run_runs_work_again_after_a_locked_database(session, monkeypatch):
    """Another job holding the write lock past busy_timeout is passing: the run rolls
    back, waits, and runs again on the same Job instead of failing."""
    sleeps = []
    monkeypatch.setattr(automation_runs.time, "sleep", sleeps.append)
    automation = _system_automation(session, "auto_assign_faces")
    attempts = []

    def work(progress_reporter):
        attempts.append(progress_reporter.job_id)
        if len(attempts) < 3:
            raise _locked()
        return RunOutcome("assigned", {"faces": 2})

    job = record_run(session, automation, work)

    assert job.status == JOB_STATUS_COMPLETED and job.error is None
    assert len(set(attempts)) == 1 and attempts[0] == job.id
    assert sleeps == list(automation_runs.LOCK_RETRY_DELAYS_S)
    assert session.query(Job).filter_by(automation_id=automation.id).count() == 1


def test_record_run_fails_once_lock_retries_are_spent(session, monkeypatch):
    monkeypatch.setattr(automation_runs.time, "sleep", lambda _s: None)
    automation = _system_automation(session, "auto_assign_faces")
    attempts = []

    def work(_reporter):
        attempts.append(1)
        raise _locked()

    job = record_run(session, automation, work)

    assert len(attempts) == len(automation_runs.LOCK_RETRY_DELAYS_S) + 1
    assert job.status == JOB_STATUS_FAILED and "database is locked" in job.error


def test_record_run_does_not_retry_other_errors(session, monkeypatch):
    monkeypatch.setattr(automation_runs.time, "sleep", lambda _s: pytest.fail("must not wait"))
    automation = _system_automation(session, "auto_assign_faces")
    attempts = []

    def work(_reporter):
        attempts.append(1)
        raise OperationalError("SELECT 1", {}, sqlite3.OperationalError("no such table: faces"))

    job = record_run(session, automation, work)

    assert attempts == [1] and job.status == JOB_STATUS_FAILED


def test_record_run_completes_empty_media_scope_without_calling_work(session):
    automation = _system_automation(session, "duplicate_scan")

    def work(_reporter):
        pytest.fail("empty scope should not execute automation work")

    job = record_run(session, automation, work, media_item_ids=[])

    assert job.automation_id == automation.id
    assert job.status == JOB_STATUS_COMPLETED
    assert job.started_at is not None and job.completed_at is not None
    assert json.loads(job.job_data) == {"outcome": "no_media"}


def _cancel_elsewhere(session, job_id):
    """Cancel `job_id` as the Cancel button does: a commit from another session."""
    with Session(session.get_bind()) as other:
        other.get(Job, job_id).status = JOB_STATUS_CANCELLED
        other.commit()


def test_record_run_stops_at_the_next_check_and_stays_cancelled(session):
    """A cancel issued mid-run stops run_with_progress at its next check, counts the
    rest as cancelled, and isn't overwritten by the COMPLETED finalisation."""
    automation = _system_automation(session, "classify_labels")
    processed = []

    def work(reporter):
        def process(item):
            processed.append(item)
            if item == 3:
                _cancel_elsewhere(session, reporter.job_id)
        finished = reporter.run_with_progress(list(range(25)), process)
        return RunOutcome("labeled", {"labeled": 0, "total": 25}, {"finished": finished})

    job = record_run(session, automation, work)

    session.refresh(job)
    assert processed == list(range(10))  # checks every 10 items
    assert job.status == JOB_STATUS_CANCELLED
    assert (job.task_count, job.completed_count, job.cancelled_count) == (25, 10, 15)
    assert json.loads(job.job_data)["details"] == {"finished": False}
    assert job.completed_at is not None


def test_record_run_failure_after_a_cancel_stays_cancelled(session):
    automation = _system_automation(session, "export_photo_tag")

    def work(reporter):
        _cancel_elsewhere(session, reporter.job_id)
        raise RuntimeError("stopped mid-write")

    job = record_run(session, automation, work)

    session.refresh(job)
    assert job.status == JOB_STATUS_CANCELLED
    assert job.error == "stopped mid-write"


def test_custom_run_cancelled_while_it_runs_is_recorded_cancelled(session, monkeypatch):
    automation = _custom_automation(session, "canceller", 'data_query({"source": "media_items"})\nprint("done")')

    def cancel_then_answer(s, q):
        job = session.query(Job).filter_by(automation_id=automation.id).one()
        _cancel_elsewhere(session, job.id)
        return []
    monkeypatch.setattr(
        "yaffo.lib.automation.sandbox.automation_actions.resolve_query", cancel_then_answer)

    job = run_and_record(session, automation, None, no_trash)

    session.refresh(job)
    assert job.status == JOB_STATUS_CANCELLED
    assert job.error is None


def test_a_retried_task_records_on_the_same_job_and_a_finished_one_does_not_rerun(session):
    """The queue re-runs a task stranded by a crash with the same id; record_run keys
    the run Job by it, so the retry reuses that Job instead of opening a second."""
    automation = _system_automation(session, "classify_labels")
    stranded = Job(id="task-1", name=automation.slug, status="RUNNING", automation_id=automation.id,
                   task_count=100, completed_count=30)
    session.add(stranded)
    session.commit()
    ran = []

    job = record_run(session, automation, lambda reporter: ran.append(1) or RunOutcome("labeled"), job_id="task-1")
    again = record_run(session, automation, lambda reporter: ran.append(2) or RunOutcome("labeled"), job_id="task-1")

    assert job.id == "task-1" and job.status == JOB_STATUS_COMPLETED
    assert again is None and ran == [1]
    assert session.query(Job).filter_by(automation_id=automation.id).count() == 1


def test_custom_run_cancel_kills_the_script_through_the_sandbox(session, monkeypatch):
    """Scenario 4: a cancel while a script is still running reaches the sandbox via
    the executor's should_cancel (progress.is_cancelled), which kills the script.
    Without that wiring the script would run to the 60s sandbox limit."""
    import time
    automation = _custom_automation(
        session, "spinner",
        'data_query({"source": "media_items"})\n'
        'def spin():\n    n = 0\n    for i in range(1000000000):\n        n += i\n    return n\n'
        'spin()',
    )

    def cancel_then_answer(s, q):
        job = session.query(Job).filter_by(automation_id=automation.id).one()
        _cancel_elsewhere(session, job.id)
        return []
    monkeypatch.setattr(
        "yaffo.lib.automation.sandbox.automation_actions.resolve_query", cancel_then_answer)

    started = time.monotonic()
    job = run_and_record(session, automation, None, no_trash)
    elapsed = time.monotonic() - started

    session.refresh(job)
    assert job.status == JOB_STATUS_CANCELLED
    assert elapsed < 15  # killed at the next ~1s poll, not at the sandbox time limit


@pytest.mark.parametrize(("code", "problem"), [
    ("x = 1 +", "script_error"),                        # parse error
])
def test_a_failed_script_records_a_script_problem(session, code, problem):
    automation = _custom_automation(session, "broken", code)

    job = run_and_record(session, automation, None, no_trash)

    assert job.status == JOB_STATUS_FAILED and job.error
    assert json.loads(job.job_data)["problem"] == problem


def test_sandbox_limit_errors_map_to_their_own_problems():
    from yaffo.lib.automation.automation_runs import _script_problem
    from yaffo.lib.automation.sandbox.starlark_runner import HOST_CALL_LIMIT_ERROR, TIMEOUT_ERROR
    assert _script_problem(TIMEOUT_ERROR) == "script_timeout"
    assert _script_problem(HOST_CALL_LIMIT_ERROR) == "script_call_limit"
    assert _script_problem("NameError: x") == "script_error"

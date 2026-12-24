"""Tests for the automation loop guard, Mechanism 1 (in-process causal chain).

Three layers:
- emit_event stamps the active causal chain (event_chain_scope) onto every event,
  with correct nesting and an empty chain outside any run.
- dispatch_event_task skips an automation already in the chain and logs it, while a
  fresh subscriber still runs.
- end-to-end (immediate mode): an automation that emits the very event it subscribes
  to fires exactly once — the re-dispatch is guarded — and the skip is logged.
"""
import logging

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib.task_queue import task_queue
from yaffo.lib.automation.events import emit_event, event_chain_scope
from yaffo.lib.automation.registry import HANDLERS
from yaffo.tasks.implementations import dispatch_event as de
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    Automation,
    AutomationTrigger,
    EVENT_MEDIA_LABELED,
    Job,
    JOB_STATUS_FAILED,
    TRIGGER_TYPE_EVENT,
)
from yaffo.taskq import TaskContext

pytestmark = pytest.mark.unit


# ---- Mechanism 1a: emit_event stamps the causal chain ---------------------

def test_emit_stamps_chain_from_scope(queued):
    def last_chain() -> list[int]:
        name, _event_type, payload = queued.calls[-1]
        assert name == "dispatch_event_task"
        return payload["origin_automation_ids"]

    emit_event("e", {"media_item_ids": [1]})  # no scope -> genuine origin
    assert last_chain() == []

    with event_chain_scope([], 5):
        emit_event("e", {})
        assert last_chain() == [5]
        with event_chain_scope([5], 7):  # a nested run accumulates
            emit_event("e", {})
            assert last_chain() == [5, 7]
        emit_event("e", {})  # inner scope reset
        assert last_chain() == [5]

    emit_event("e", {})  # back outside any scope
    assert last_chain() == []


# ---- Mechanism 1b/1c: the dispatch guard ----------------------------------

@pytest.fixture
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def context(engine) -> TaskContext:
    return TaskContext("dispatch-1", sessionmaker(engine))


def _seed_automation(engine, *, handler=None, enabled=True):
    with Session(engine) as s:
        a = Automation(
            slug="loopy", name="Loopy", is_system=handler is not None,
            enabled=enabled, handler=handler, status="READY",
        )
        s.add(a)
        s.flush()
        s.add(AutomationTrigger(
            automation_id=a.id, trigger_type=TRIGGER_TYPE_EVENT,
            enabled=True, event_type=EVENT_MEDIA_LABELED,
        ))
        s.commit()
        return a.id


def test_dispatch_skips_automation_already_in_chain(engine, context, monkeypatch, caplog):
    automation_id = _seed_automation(engine)
    calls: list = []
    monkeypatch.setattr(de, "invoke_automation", lambda a, c: calls.append(a.id) or True)
    monkeypatch.setattr(de.logger, "propagate", True)  # let caplog see the warning

    with caplog.at_level(logging.WARNING):
        de.dispatch_event_task(
            EVENT_MEDIA_LABELED, {"origin_automation_ids": [automation_id]}, task=context
        )

    assert calls == []  # the automation in the chain was not invoked
    assert any("loop guard" in r.message for r in caplog.records)


def test_dispatch_runs_automation_not_in_chain(engine, context, monkeypatch):
    automation_id = _seed_automation(engine)
    calls: list = []
    monkeypatch.setattr(de, "invoke_automation", lambda a, c: calls.append(a.id) or True)

    de.dispatch_event_task(EVENT_MEDIA_LABELED, {"origin_automation_ids": [999]}, task=context)

    assert calls == [automation_id]  # a fresh subscriber still runs


@pytest.mark.parametrize("dispatch_result", [False, RuntimeError("queue unavailable")])
def test_event_dispatch_failure_records_job(engine, context, monkeypatch, dispatch_result):
    automation_id = _seed_automation(engine)

    def dispatch(_automation, _context):
        if isinstance(dispatch_result, Exception):
            raise dispatch_result
        return dispatch_result

    monkeypatch.setattr(de, "invoke_automation", dispatch)
    de.dispatch_event_task(EVENT_MEDIA_LABELED, {}, task=context)

    with Session(engine) as session:
        jobs = session.query(Job).filter_by(automation_id=automation_id).all()
        assert len(jobs) == 1
        assert jobs[0].status == JOB_STATUS_FAILED
        assert jobs[0].error


def test_self_emitting_automation_fires_once(engine, monkeypatch, caplog):
    """End-to-end: a system automation whose handler emits the event it subscribes to
    runs exactly once — the re-dispatch is guarded — driven synchronously in immediate
    mode."""
    automation_id = _seed_automation(engine, handler="loop_test")
    monkeypatch.setattr(task_queue, "immediate", True)
    monkeypatch.setattr(task_queue, "immediate_session_factory", sessionmaker(engine))
    monkeypatch.setattr(de.logger, "propagate", True)

    runs: list = []

    def _emitting_handler(automation, context):
        runs.append(automation.id)
        # Mirror the real emitters: scope the run so the re-emit carries this automation.
        with event_chain_scope(context.origin_automation_ids, automation.id):
            emit_event(EVENT_MEDIA_LABELED, {"media_item_ids": [1]})

    monkeypatch.setitem(HANDLERS, "loop_test", _emitting_handler)

    with caplog.at_level(logging.WARNING):
        emit_event(EVENT_MEDIA_LABELED, {"media_item_ids": [1]})  # genuine origin, empty chain

    assert runs == [automation_id]  # ran once; the self-triggered re-dispatch was skipped
    assert any("loop guard" in r.message for r in caplog.records)

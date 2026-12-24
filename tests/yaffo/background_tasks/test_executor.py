"""Unit tests for the custom-automation executor (automation/sandbox/executor).

Runs real Starlark through run_automation with a fake host (resolve_query
monkeypatched), asserting: the script reads its trigger `ctx`, reaches the host
API bound to the run's session, and that bad/empty code comes back as a failed
StarlarkResult rather than raising.
"""
import pytest

from yaffo.lib.trash import no_trash
from yaffo.lib.automation.sandbox.executor import run_automation
from yaffo.lib.automation.events import EventContext

pytestmark = pytest.mark.unit


class _FakeAutomation:
    def __init__(self, code, slug="custom"):
        self.published_code = code
        self.slug = slug


def test_script_reads_ctx_and_calls_host_api(monkeypatch):
    seen = []

    def fake_resolve_query(session, query):
        seen.append((session, query))
        return [{"id": 7}]

    monkeypatch.setattr(
        "yaffo.lib.automation.sandbox.automation_actions.resolve_query",
        fake_resolve_query,
    )
    monkeypatch.setattr(
        "yaffo.lib.automation.sandbox.automation_actions.enrich_media_rows",
        lambda session, rows: rows,  # enrichment tested separately
    )

    session = object()
    code = "data_query({'source': 'media_items', 'id': {'in': ctx['media_item_ids']}})"
    context = EventContext(event_type="media_indexed", job_id="job-1", media_item_ids=[1, 2])

    result = run_automation(session, _FakeAutomation(code), context, trash=no_trash)

    assert result.success is True, result.error
    assert result.value == [{"id": 7}]
    # the host call ran with the run's session and saw ctx injected into the script
    assert len(seen) == 1
    called_session, called_query = seen[0]
    assert called_session is session
    assert called_query == {"source": "media_items", "id": {"in": [1, 2]}, "limit": 5000}


def test_schedule_run_has_empty_ctx(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "yaffo.lib.automation.sandbox.automation_actions.resolve_query",
        lambda session, query: query,
    )
    # context=None (a schedule trigger) -> ctx fields are empty/None
    code = "{'event': ctx['event_type'], 'ids': ctx['media_item_ids']}"
    result = run_automation(object(), _FakeAutomation(code), None, trash=no_trash)
    assert result.success is True, result.error
    assert result.value == {"event": None, "ids": []}


def test_empty_code_returns_failure_not_exception():
    result = run_automation(object(), _FakeAutomation(""), None, trash=no_trash)
    assert result.success is False
    assert result.error


def test_bad_script_is_failure_data():
    result = run_automation(object(), _FakeAutomation("this is not valid starlark ("), None, trash=no_trash)
    assert result.success is False
    assert result.error

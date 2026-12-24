"""What the Settings page and the generation routes ask about the selected model."""
import pytest

from tests.yaffo.fakes import NORMAL_MODE
from yaffo.lib.db import db
from yaffo.lib.secrets import InMemorySecrets
from yaffo.lib.site_agents import llm_config
from yaffo.lib.site_agents.api_keys import ApiKeys

pytestmark = pytest.mark.unit

NO_KEYS = ApiKeys(InMemorySecrets(), {})


@pytest.fixture
def session(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        assert llm_config.set_model("deepseek-chat", sess, NORMAL_MODE)
        yield sess
    engine.dispose()


def test_status_lists_every_provider_and_the_model_list(session):
    status = llm_config.status(session, NO_KEYS)
    provider_ids = {p["id"] for p in status["providers"]}
    assert {"anthropic", "openai", "grok", "gemini", "kimi", "deepseek"} <= provider_ids
    # Each model entry carries the provider that the grouped dropdown groups by.
    assert all("provider" in m for m in status["models"])
    assert status["selected_provider"] == "deepseek"


def test_selected_provider_follows_the_model(session):
    assert llm_config.selected_model_provider(session) == "deepseek"
    assert llm_config.selected_provider_label(session) == "DeepSeek"
    assert llm_config.selected_key_missing(session, NO_KEYS) is True


def test_only_the_selected_providers_key_satisfies_the_gate(session):
    assert llm_config.selected_key_missing(session, ApiKeys(InMemorySecrets(), {"OPENAI_API_KEY": "k"})) is True
    assert llm_config.selected_key_missing(session, ApiKeys(InMemorySecrets(), {"DEEPSEEK_API_KEY": "k"})) is False


def test_provider_status_says_where_the_key_comes_from(session):
    keys = ApiKeys(InMemorySecrets(), {"DEEPSEEK_API_KEY": "k"})
    keys.set("openai", "saved")
    assert llm_config.provider_status("deepseek", keys)["source"] == "environment"
    assert llm_config.provider_status("openai", keys)["source"] == "keychain"
    assert llm_config.provider_status("anthropic", keys)["configured"] is False
    assert llm_config.provider_status("nope", keys) is None

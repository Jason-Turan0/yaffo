import pytest

from tests.yaffo.fakes import NORMAL_MODE
from yaffo.lib.db import db
from yaffo.lib.db.models import ApplicationSettings
from yaffo.lib.site_agents import llm_config
from yaffo.lib.site_agents.assistant import settings as assistant_settings
from yaffo.lib.secrets import InMemorySecrets
from yaffo.lib.site_agents.api_keys import ApiKeys

pytestmark = pytest.mark.unit


def test_defaults_on_with_the_ai_generation_model(app):
    assert assistant_settings.is_enabled(db.session) is True
    assert assistant_settings.resolve_model(db.session) == llm_config.DEFAULT_MODEL


def test_uses_the_selected_ai_generation_model(app):
    llm_config.set_model("claude-haiku-4-5-20251001", db.session, NORMAL_MODE)
    assert assistant_settings.resolve_model(db.session) == "claude-haiku-4-5-20251001"
    llm_config.set_model("gpt-5.1", db.session, NORMAL_MODE)
    assert assistant_settings.resolve_model(db.session) == "gpt-5.1"
    assert assistant_settings.model_provider_id(db.session) == "openai"


def test_a_saved_assistant_model_is_ignored(app):
    db.session.add(ApplicationSettings(
        name="assistant_model", type="string", value="gpt-5.1"))
    db.session.commit()
    assert assistant_settings.resolve_model(db.session) == llm_config.DEFAULT_MODEL
    assert assistant_settings.model_provider_id(db.session) == "anthropic"


def test_toggle_and_api_key_follow_the_assistant_model(app):
    assistant_settings.set_enabled(False, db.session, NORMAL_MODE)
    assert assistant_settings.is_enabled(db.session) is False
    keys = ApiKeys(InMemorySecrets(), {"OPENAI_API_KEY": "key-openai", "ANTHROPIC_API_KEY": "key-anthropic"})
    llm_config.set_model("gpt-5.1", db.session, NORMAL_MODE)
    assert assistant_settings.api_key(db.session, keys) == "key-openai"
    assert assistant_settings.provider_label(db.session) == "OpenAI"

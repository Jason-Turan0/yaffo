"""The selected AI model, stored in `ApplicationSettings`, and what the Settings UI and the
generation routes ask about it. The model_clients.providers registry maps the model to its
provider; the provider's API key comes from `ApiKeys`.

See docs/development/ai-page-builder.md.
"""
from __future__ import annotations

from typing import Optional

from flask_babel import gettext
from sqlalchemy.orm import Session

from yaffo.lib.db.models import ApplicationSettings
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import providers
from yaffo.lib.site_agents import model_catalog
from yaffo.lib.run_mode import RunMode

_MODEL_SETTING = "llm_model"

DEFAULT_MODEL = "claude-sonnet-4-6"


# ---- Model (ApplicationSettings) ------------------------------------------

def get_model(session: Session) -> str:
    """The selected model id."""
    model_catalog.cached_models(session)
    row = session.query(ApplicationSettings).filter_by(name=_MODEL_SETTING).first()
    if row and providers.get_model(row.value) is not None:
        return row.value
    return DEFAULT_MODEL


def set_model(model_id: str, session: Session, run_mode: RunMode) -> bool:
    run_mode.reject("LLM model changes")
    available = {providers.selection_id(model) for model in model_catalog.cached_models(session)}
    if model_id not in available and model_id != get_model(session):
        return False
    row = session.query(ApplicationSettings).filter_by(name=_MODEL_SETTING).first()
    if row is None:
        session.add(ApplicationSettings(name=_MODEL_SETTING, type="string", value=model_id))
    else:
        row.value = model_id
    session.commit()
    return True


def selected_model_provider(session: Session) -> str:
    """The provider id backing the currently-selected model."""
    provider = providers.provider_for_model(get_model(session))
    return provider.id if provider else "anthropic"


def selected_provider_label(session: Session) -> str:
    """Human label of the selected model's provider, for 'configure your <vendor> key'
    messages."""
    provider = providers.get_provider(selected_model_provider(session))
    return provider.label if provider else "the selected provider"


def selected_key_missing(session: Session, api_keys: ApiKeys) -> bool:
    """Whether the selected model's provider has no API key — the gate the generation
    routes use before kicking off an agent run."""
    return api_keys.get(selected_model_provider(session)) is None


# ---- Combined status for the UI -------------------------------------------

def provider_status(provider_id: str, api_keys: ApiKeys) -> Optional[dict]:
    """Key-status dict for one provider, for the single key box in the Settings UI.
    None for an unknown provider id."""
    provider = providers.get_provider(provider_id)
    if provider is None:
        return None
    source = api_keys.source(provider_id)
    return {"id": provider.id, "label": provider.label, "env_var": provider.env_var,
            "configured": source is not None, "source": source}


def status(session: Session, api_keys: ApiKeys) -> dict:
    """Presence-only status for the Settings UI. Never returns a key itself. Includes
    the selected model, the full model list (for the grouped dropdown), the providers
    list (for the optgroup labels), and the key status of the *selected* model's
    provider (the single key box shown)."""
    models = model_catalog.cached_models(session)
    selected = get_model(session)
    if selected not in {providers.selection_id(model) for model in models}:
        models.append(providers.get_model(selected))
    selected_provider = selected_model_provider(session)
    return {
        "model": selected,
        "models": [{"id": providers.selection_id(model), "label": model.label, "provider": model.provider_id}
                   for model in models],
        "selected_provider": selected_provider,
        "selected_provider_status": provider_status(selected_provider, api_keys),
        "providers": [{"id": p.id, "label": p.label} for p in providers.PROVIDERS],
    }


def localized_status(session: Session, api_keys: ApiKeys) -> dict:
    """status() with the model labels that have translations localized, for the
    AI Generation and Assistant model dropdowns. Needs a request/app context."""
    result = status(session, api_keys)
    model_labels = {
        "Claude Opus 4.8 — most capable": gettext("Claude Opus 4.8 — most capable"),
        "Claude Sonnet 4.6 — balanced": gettext("Claude Sonnet 4.6 — balanced"),
        "Claude Haiku 4.5 — fastest": gettext("Claude Haiku 4.5 — fastest"),
    }
    result["models"] = [
        {**model, "label": model_labels.get(model["label"], model["label"])}
        for model in result["models"]
    ]
    active = next(model for model in result["models"] if model["id"] == result["model"])
    provider = next(provider for provider in result["providers"] if provider["id"] == active["provider"])
    result["active_model_label"] = f"{provider['label']} · {active['label']}"
    return result

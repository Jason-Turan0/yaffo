"""Unit tests for the theme-builder system prompt.

It must surface the real token contract (derived from static/tokens.css so it can't
drift) and the write_theme rules, while staying free of any per-theme (volatile) data
so the cached prefix holds across every theme.
"""
import pytest

from yaffo.lib.site_agents.theme.prompt_generator.theme_system_prompt import (
    _icon_names,
    _token_defaults,
    build_template_builder_system_prompt,
)

pytestmark = pytest.mark.unit


def test_lists_real_tokens_with_defaults():
    defaults = _token_defaults()
    joined = "\n".join(defaults)
    # a representative token from each major group, with its classic default value.
    assert "--color-accent: #007BFF" in joined
    assert "--color-bg: #f8f9fa" in joined
    assert any(line.startswith("--font-size-base:") for line in defaults)
    assert any(line.startswith("--radius-md:") for line in defaults)


def test_prompt_includes_tokens_and_contract():
    prompt = build_template_builder_system_prompt()
    assert "--color-accent: #007BFF" in prompt
    assert "write_theme" in prompt
    assert '[data-theme="<slug>"]' in prompt
    assert "skin_css" in prompt


def test_prompt_is_volatile_free():
    # No per-theme slug or other request data leaks into the cached prefix.
    prompt = build_template_builder_system_prompt()
    assert "[data-theme=\"custom" not in prompt
    assert "vapor-wave" not in prompt


def test_icon_names_derived_from_classic_set():
    names = _icon_names()
    # representative icons the app uses; derived from classic's icon-*.svg files.
    assert {"add", "delete", "search", "settings"} <= set(names)


def test_prompt_documents_icon_override_with_neobrutalist_example():
    prompt = build_template_builder_system_prompt()
    assert "<icons>" in prompt
    assert "data:image/svg+xml" in prompt          # the inline-art mechanism
    assert "mask-image: none" in prompt            # the unset-mask step for custom art
    assert "%23" in prompt                         # the # -> %23 encoding note
    assert "get_theme('neobrutalist')" in prompt   # the worked example
    assert "  " + ", ".join(_icon_names()) in prompt  # the derived icon-name list

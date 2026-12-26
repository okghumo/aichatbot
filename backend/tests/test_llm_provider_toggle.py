"""Edge cases for LLM_PROVIDER / PROMPT_CACHE_ENABLED (Anthropic <-> Bedrock <-> Sarvam switch).

See app/config.py (Settings.prompt_caching_enabled, Settings.system_prompt_as_string) and the
three cache_control injection points in app/llm.py::build_messages / _run_tool_loop.
"""
import asyncio

import pytest
from pydantic import ValidationError

from app import llm as llm_module
from app.cache_limiter import _enforce_cache_limits
from app.config import Settings, settings
from app.schemas import ChatMessage


def test_default_is_anthropic_with_caching_on():
    """Untouched install: today's exact behavior."""
    assert settings.llm_provider == "anthropic"
    assert settings.prompt_cache_enabled is None
    assert settings.prompt_caching_enabled is True


def test_bedrock_provider_disables_caching_by_default(monkeypatch):
    """Switching provider alone, with no explicit flag, is safe-by-default (untested on Bedrock)."""
    monkeypatch.setattr(settings, "llm_provider", "bedrock")
    monkeypatch.setattr(settings, "prompt_cache_enabled", None)
    assert settings.prompt_caching_enabled is False


def test_explicit_flag_overrides_provider_default_either_way(monkeypatch):
    # Confirmed working on Bedrock -> can be turned on explicitly.
    monkeypatch.setattr(settings, "llm_provider", "bedrock")
    monkeypatch.setattr(settings, "prompt_cache_enabled", True)
    assert settings.prompt_caching_enabled is True

    # Or turned off on Anthropic without touching the provider.
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "prompt_cache_enabled", False)
    assert settings.prompt_caching_enabled is False


def test_invalid_llm_provider_value_is_rejected(monkeypatch):
    """A typo (e.g. LLM_PROVIDER=openai) must fail fast at startup, not silently misroute."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_mismatched_provider_and_model_is_rejected(monkeypatch):
    """Flipping LLM_PROVIDER without updating LLM_MODEL (or vice versa) must fail at startup,
    not surface as a confusing Bedrock/Anthropic runtime error later.
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("LLM_MODEL", "anthropic/claude-sonnet-5-5")  # left over from before the switch
    with pytest.raises(ValidationError, match="LLM_PROVIDER"):
        Settings(_env_file=None)


def test_matched_bedrock_provider_and_model_is_accepted(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("LLM_MODEL", "bedrock/us.anthropic.claude-haiku-4-5-20251001-v1:0")
    s = Settings(_env_file=None)
    assert s.llm_provider == "bedrock"


def test_matched_sarvam_provider_and_model_is_accepted(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("LLM_PROVIDER", "sarvam")
    monkeypatch.setenv("LLM_MODEL", "sarvam/sarvam-105b-conversations")
    monkeypatch.setenv("SARVAM_API_KEY", "test-sarvam-key")
    s = Settings(_env_file=None)
    assert s.llm_provider == "sarvam"
    assert s.prompt_caching_enabled is False      # safe-by-default, same as bedrock
    assert s.system_prompt_as_string is True       # litellm 400s on a block-list system message


def test_build_messages_omits_cache_control_when_disabled(monkeypatch):
    """Caching off: no cache_control key anywhere (not even set to None) — Bedrock must never see it."""
    monkeypatch.setattr(settings, "prompt_cache_enabled", False)
    msgs = [ChatMessage(role="user", content="hi")]
    out = asyncio.run(llm_module.build_messages(msgs, channel="whatsapp"))
    for block in out[0]["content"]:
        assert "cache_control" not in block


def test_build_messages_includes_cache_control_when_enabled(monkeypatch):
    monkeypatch.setattr(settings, "prompt_cache_enabled", True)
    msgs = [ChatMessage(role="user", content="hi")]
    out = asyncio.run(llm_module.build_messages(msgs, channel="whatsapp"))
    assert out[0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_build_messages_flattens_system_content_for_sarvam(monkeypatch):
    """Sarvam needs system content as one string, not Anthropic's content-block list."""
    monkeypatch.setattr(settings, "llm_provider", "sarvam")
    msgs = [ChatMessage(role="user", content="hi")]
    out = asyncio.run(llm_module.build_messages(msgs, channel="whatsapp"))
    assert isinstance(out[0]["content"], str)
    assert "cache_control" not in out[0]["content"]  # not even the literal text of the key


def test_build_messages_keeps_block_list_for_anthropic(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    msgs = [ChatMessage(role="user", content="hi")]
    out = asyncio.run(llm_module.build_messages(msgs, channel="whatsapp"))
    assert isinstance(out[0]["content"], list)


def test_build_messages_flattens_system_for_sarvam_multilingual_override(monkeypatch):
    """MULTILINGUAL_MODEL=sarvam/... must flatten the system prompt even with
    LLM_PROVIDER left on anthropic/bedrock — otherwise the Sarvam call 400s.
    """
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "multilingual_model", "sarvam/sarvam-105b-conversations")
    msgs = [ChatMessage(role="user", content="Matheran ma shu karva jevu che? (GJ)")]
    out = asyncio.run(llm_module.build_messages(msgs, channel="whatsapp"))
    assert isinstance(out[0]["content"], str)


def test_build_messages_drops_cache_control_for_bedrock_multilingual_override(monkeypatch):
    """MULTILINGUAL_MODEL=bedrock/... must not get a cache_control block just because the
    main LLM_PROVIDER (anthropic) defaults caching on — Bedrock caching is untested/off.
    """
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "prompt_cache_enabled", None)
    monkeypatch.setattr(settings, "multilingual_model", "bedrock/global.anthropic.claude-sonnet-4-6")
    msgs = [ChatMessage(role="user", content="Matheran ma shu karva jevu che? (GJ)")]
    out = asyncio.run(llm_module.build_messages(msgs, channel="whatsapp"))
    for block in out[0]["content"]:
        assert "cache_control" not in block


def test_multilingual_model_with_unknown_provider_prefix_is_rejected(monkeypatch):
    """A typo'd/unsupported MULTILINGUAL_MODEL prefix must fail fast at startup, not surface
    only once a GJ/MH/DL message actually triggers it.
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("MULTILINGUAL_MODEL", "openai/gpt-5")
    with pytest.raises(ValidationError, match="MULTILINGUAL_MODEL"):
        Settings(_env_file=None)


def test_cache_limiter_tolerates_plain_string_tool_content():
    """When caching is disabled, tool-result content stays a plain string (not a block list) —
    _enforce_cache_limits must not crash on that shape.
    """
    messages = [
        {"role": "system", "content": [{"type": "text", "text": "sys"}]},
        {"role": "tool", "content": "plain string, not a block list"},
    ]
    out = _enforce_cache_limits(messages)
    assert out[1]["content"] == "plain string, not a block list"

"""Hourly LLM health check: silent when the model answers, emails an alert when it doesn't."""
import asyncio

import pytest

from app import llm_health
from app.config import settings


@pytest.mark.asyncio
async def test_failure_sends_alert_and_success_does_not(monkeypatch):
    alerts = []

    async def alert(kind, msg, ctx=""):
        alerts.append((kind, msg))

    async def ok(**kw):
        return object()

    async def down(**kw):
        raise RuntimeError("overloaded")
    monkeypatch.setattr(llm_health, "send_critical_alert", alert)
    monkeypatch.setattr(llm_health.litellm, "acompletion", ok)
    assert await llm_health.check_llm() is True and not alerts
    monkeypatch.setattr(llm_health.litellm, "acompletion", down)
    assert await llm_health.check_llm() is False and alerts == [("llm_outage", "overloaded")]


class _FakeEmbeddings:
    def __init__(self, exc=None):
        self._exc = exc

    async def create(self, **kw):
        if self._exc:
            raise self._exc
        return object()


class _FakeAsyncOpenAI:
    def __init__(self, embeddings_exc=None, **kw):
        self.embeddings = _FakeEmbeddings(embeddings_exc)


@pytest.mark.asyncio
async def test_check_openai_skipped_when_key_unset(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "")

    def fail_if_called(**kw):
        raise AssertionError("should never call OpenAI when no key is configured")
    monkeypatch.setattr(llm_health.openai, "AsyncOpenAI", fail_if_called)

    assert await llm_health.check_openai() is True


@pytest.mark.asyncio
async def test_check_openai_success_sends_no_alert(monkeypatch):
    alerts = []

    async def alert(kind, msg, ctx=""):
        alerts.append((kind, msg))

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(llm_health, "send_critical_alert", alert)
    monkeypatch.setattr(llm_health.openai, "AsyncOpenAI", lambda **kw: _FakeAsyncOpenAI())

    assert await llm_health.check_openai() is True
    assert not alerts


@pytest.mark.asyncio
async def test_check_openai_failure_sends_openai_outage_alert(monkeypatch):
    alerts = []

    async def alert(kind, msg, ctx=""):
        alerts.append((kind, msg))

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(llm_health, "send_critical_alert", alert)
    monkeypatch.setattr(
        llm_health.openai, "AsyncOpenAI",
        lambda **kw: _FakeAsyncOpenAI(embeddings_exc=RuntimeError("invalid_api_key")),
    )

    assert await llm_health.check_openai() is False
    assert alerts == [("openai_outage", "invalid_api_key")]


@pytest.mark.asyncio
async def test_health_loop_tick_checks_both_llm_and_openai_independently(monkeypatch):
    """Regression: a Claude failure must not suppress the OpenAI check, or vice versa —
    both checks in one tick must run unconditionally."""
    calls = []

    async def fake_check_llm():
        calls.append("llm")
        return False  # Claude is down

    async def fake_check_openai():
        calls.append("openai")
        return True

    monkeypatch.setattr(llm_health, "check_llm", fake_check_llm)
    monkeypatch.setattr(llm_health, "check_openai", fake_check_openai)

    async def stop_after_one_tick(*_a, **_kw):
        raise asyncio.CancelledError()

    monkeypatch.setattr(llm_health.asyncio, "sleep", stop_after_one_tick)

    with pytest.raises(asyncio.CancelledError):
        await llm_health.llm_health_loop()

    assert calls == ["llm", "openai"]

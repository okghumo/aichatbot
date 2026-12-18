"""Hourly LLM liveness check: one 1-token call; if it fails, email the SMTP_TO admins (debounced by notifier).

Checks both LLM keys this app depends on: LLM_MODEL (today: Claude/Anthropic, the main chat model) and,
if configured, OPENAI_API_KEY (RAG embeddings + voice-note transcription — see backend/SMTP_ALERTS.md).
Both share this one loop/interval/enable flag rather than getting their own — same alerting plumbing,
just a second cheap call per tick.
"""
import asyncio
import logging

import litellm
import openai

from app.config import settings
from app.notifier import send_critical_alert

logger = logging.getLogger(__name__)


async def check_llm() -> bool:
    """True if the model answered. On failure, sends an 'llm_outage' alert and returns False."""
    try:
        await litellm.acompletion(model=settings.llm_model, max_tokens=1, timeout=30,
                                  messages=[{"role": "user", "content": "ping"}])
        return True
    except Exception as exc:  # pylint: disable=broad-except
        logger.error("LLM health check failed: %s", exc)
        await send_critical_alert("llm_outage", str(exc)[:500], f"hourly health check, model={settings.llm_model}")
        return False


async def check_openai() -> bool:
    """True if the OpenAI key is valid and the API answered. Skipped (returns True) when
    OPENAI_API_KEY is unset — RAG/voice-notes are optional features, not configuring them is
    not a failure. On failure, sends an 'openai_outage' alert and returns False."""
    if not settings.openai_api_key:
        return True
    try:
        client = openai.AsyncOpenAI(api_key=settings.openai_api_key, timeout=30, max_retries=0)
        await client.embeddings.create(model="text-embedding-3-small", input="ping")
        return True
    except Exception as exc:  # pylint: disable=broad-except
        logger.error("OpenAI health check failed: %s", exc)
        await send_critical_alert("openai_outage", str(exc)[:500], "hourly health check, OpenAI key")
        return False


async def llm_health_loop() -> None:
    while True:
        await check_llm()
        await check_openai()
        await asyncio.sleep(settings.llm_health_interval_seconds)

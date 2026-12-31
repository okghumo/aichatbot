"""WhatsApp voice-note transcription (CRM `attachments`, type "audio").

The CRM hands us a pre-signed S3 URL good for 1 hour, re-signed on every
request even for the same note — so we key the transcript cache on the
attachment's stable `id`, never on the URL (see VOICE_NOTES.md §2).
"""
import logging

import httpx
import litellm

from app import cache
from app.schemas import ChatAttachment

logger = logging.getLogger(__name__)

TRANSCRIPT_TTL_SECONDS = 24 * 60 * 60  # outlives the CRM's 40-message history window
MAX_AUDIO_BYTES = 20 * 1024 * 1024     # WhatsApp voice notes are tiny; generous ceiling against a bad URL
DOWNLOAD_TIMEOUT_SECONDS = 20
TRANSCRIBE_TIMEOUT_SECONDS = 30        # both must fit inside the CRM's 60s BUCKY_TIMEOUT_MS


def _cache_key(attachment_id: str) -> str:
    return f"voice:{attachment_id}"


async def transcribe(attachment: ChatAttachment) -> str | None:
    """Return the transcript, or None if it can't be downloaded or understood.

    Never raises — a bad voice note degrades to "ask the customer to type it
    / hand off", never to a crashed turn.
    """
    cached = await cache.get(_cache_key(attachment.id))
    if cached is not None:
        return cached or None  # "" was cached for a known-bad note; don't retry it this session

    try:
        async with httpx.AsyncClient(timeout=DOWNLOAD_TIMEOUT_SECONDS) as client:
            resp = await client.get(attachment.url)
            resp.raise_for_status()
            audio = resp.content
            mime_type = attachment.mime_type or resp.headers.get("content-type") or "audio/ogg"
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("Voice note download failed for attachment id=%s: %s", attachment.id, exc)
        return None

    if not audio or len(audio) > MAX_AUDIO_BYTES:
        logger.warning("Voice note for attachment id=%s is empty or too large (%d bytes)", attachment.id, len(audio))
        await cache.set(_cache_key(attachment.id), "", ttl=TRANSCRIPT_TTL_SECONDS)
        return None

    try:
        result = await litellm.atranscription(
            model="whisper-1",
            file=("voice-note.ogg", audio, mime_type.split(";")[0].strip()),
            timeout=TRANSCRIBE_TIMEOUT_SECONDS,
        )
        text = (result.text or "").strip()
    except Exception as exc:  # pylint: disable=broad-except
        # Logged at warning, not just "failed": every miss here degrades the model's own
        # turn to "[Voice message — could not be transcribed]" (see llm.py), which the
        # handoff tool's own prompt ("call it when you cannot answer") can read as a reason
        # to hand off — so a transcription outage looks like "every voice note hands off".
        logger.warning("Voice note transcription failed for attachment id=%s: %r", attachment.id, exc)
        return None

    logger.info("Voice note transcribed for attachment id=%s (%d chars)", attachment.id, len(text))
    await cache.set(_cache_key(attachment.id), text, ttl=TRANSCRIPT_TTL_SECONDS)
    return text or None

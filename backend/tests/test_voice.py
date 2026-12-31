"""Tests for WhatsApp voice-note transcription (app/voice.py) and its wiring
into app.llm.build_messages via _apply_voice_transcripts.
"""
import asyncio

import pytest

from app import cache, voice
from app.schemas import ChatAttachment, ChatMessage


def _attachment(id_="att1", url="https://s3.example/note.ogg", mime="audio/ogg"):
    return ChatAttachment(type="audio", id=id_, url=url, mime_type=mime)


class _FakeResponse:
    def __init__(self, content=b"fake-audio-bytes", status=200):
        self.content = content
        self.headers = {"content-type": "audio/ogg"}
        self._status = status

    def raise_for_status(self):
        if self._status >= 400:
            raise RuntimeError(f"HTTP {self._status}")


class _FakeAsyncClient:
    def __init__(self, response=None, raise_on_get=None, **_kwargs):
        self._response = response or _FakeResponse()
        self._raise_on_get = raise_on_get

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, _url):
        if self._raise_on_get:
            raise self._raise_on_get
        return self._response


def test_transcribe_downloads_and_caches(monkeypatch):
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient())

    async def fake_atranscription(**kwargs):
        assert kwargs["model"] == "whisper-1"
        return type("R", (), {"text": "rafting price please"})()

    monkeypatch.setattr(voice.litellm, "atranscription", fake_atranscription)
    monkeypatch.setattr(cache, "_get_client", lambda: None)  # no Redis in tests — cache.get/set no-op

    text = asyncio.run(voice.transcribe(_attachment()))
    assert text == "rafting price please"


def test_transcribe_returns_none_on_download_failure(monkeypatch):
    monkeypatch.setattr(
        voice.httpx, "AsyncClient",
        lambda **kw: _FakeAsyncClient(raise_on_get=RuntimeError("boom")),
    )
    monkeypatch.setattr(cache, "_get_client", lambda: None)

    assert asyncio.run(voice.transcribe(_attachment())) is None


def test_transcribe_returns_none_on_transcription_failure(monkeypatch):
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient())

    async def fail(**_kwargs):
        raise RuntimeError("whisper unavailable")

    monkeypatch.setattr(voice.litellm, "atranscription", fail)
    monkeypatch.setattr(cache, "_get_client", lambda: None)

    assert asyncio.run(voice.transcribe(_attachment())) is None


def test_transcribe_uses_cached_transcript_without_downloading(monkeypatch):
    async def fake_get(key):
        assert key == "voice:att1"
        return "cached transcript"

    monkeypatch.setattr(cache, "get", fake_get)

    def fail_if_called(**_kw):
        raise AssertionError("should not re-download a cached transcript")

    monkeypatch.setattr(voice.httpx, "AsyncClient", fail_if_called)

    assert asyncio.run(voice.transcribe(_attachment())) == "cached transcript"


def test_transcribe_oversized_download_is_rejected_without_calling_whisper(monkeypatch):
    big = b"x" * (voice.MAX_AUDIO_BYTES + 1)
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **kw: _FakeAsyncClient(_FakeResponse(content=big)))
    monkeypatch.setattr(cache, "_get_client", lambda: None)

    def fail_if_called(**_kw):
        raise AssertionError("whisper should never see an oversized file")

    monkeypatch.setattr(voice.litellm, "atranscription", fail_if_called)

    assert asyncio.run(voice.transcribe(_attachment())) is None


# --- _apply_voice_transcripts wiring (app/llm.py) --------------------------

from app.llm import _apply_voice_transcripts


def test_apply_voice_transcripts_folds_text_into_every_message(monkeypatch):
    async def fake_transcribe(attachment):
        return f"said: {attachment.id}"

    monkeypatch.setattr(voice, "transcribe", fake_transcribe)

    messages = [
        ChatMessage(role="user", content="hi"),
        ChatMessage(role="user", content="[Voice message]", attachments=[_attachment(id_="mid-note")]),
        ChatMessage(role="assistant", content="got it"),
    ]
    out = asyncio.run(_apply_voice_transcripts(messages))

    assert out[0].content == "hi"  # untouched — no attachment
    assert "said: mid-note" in out[1].content
    assert out[2].content == "got it"


def test_apply_voice_transcripts_degrades_gracefully_when_unreadable(monkeypatch):
    async def fake_transcribe(_attachment):
        return None

    monkeypatch.setattr(voice, "transcribe", fake_transcribe)

    messages = [ChatMessage(role="user", content="[Voice message]", attachments=[_attachment()])]
    out = asyncio.run(_apply_voice_transcripts(messages))

    assert "could not be transcribed" in out[0].content


def test_apply_voice_transcripts_stashes_last_message_transcript_for_handoff_backstop(monkeypatch):
    async def fake_transcribe(attachment):
        return "I want to talk to a human please"

    monkeypatch.setattr(voice, "transcribe", fake_transcribe)

    messages = [
        ChatMessage(role="user", content="hi"),
        ChatMessage(role="user", content="[Voice message]", attachments=[_attachment()]),
    ]
    handoff_state: dict = {}
    asyncio.run(_apply_voice_transcripts(messages, handoff_state=handoff_state))
    assert handoff_state["voice_transcript"] == "I want to talk to a human please"


def test_apply_voice_transcripts_sets_no_transcript_in_handoff_state_when_unreadable(monkeypatch):
    async def fake_transcribe(_attachment):
        return None

    monkeypatch.setattr(voice, "transcribe", fake_transcribe)

    messages = [ChatMessage(role="user", content="[Voice message]", attachments=[_attachment()])]
    handoff_state: dict = {}
    asyncio.run(_apply_voice_transcripts(messages, handoff_state=handoff_state))
    assert "voice_transcript" not in handoff_state   # nothing to backstop-scan; model-driven cannot_answer still applies


def test_apply_voice_transcripts_ignores_handoff_state_when_not_the_last_message(monkeypatch):
    async def fake_transcribe(_attachment):
        return "I want to talk to a human please"

    monkeypatch.setattr(voice, "transcribe", fake_transcribe)

    # Only the LAST message's transcript feeds the backstop — an older voice note earlier in
    # the history must not reopen a handoff the customer already moved past.
    messages = [
        ChatMessage(role="user", content="[Voice message]", attachments=[_attachment()]),
        ChatMessage(role="assistant", content="Sure, how can I help?"),
        ChatMessage(role="user", content="bungee price?"),
    ]
    handoff_state: dict = {}
    asyncio.run(_apply_voice_transcripts(messages, handoff_state=handoff_state))
    assert "voice_transcript" not in handoff_state


def test_apply_voice_transcripts_finds_the_last_user_message_even_with_a_trailing_assistant_turn(monkeypatch):
    """Regression: the CRM can replay history with a human-staff reply as the LAST array
    element (handoff.py's own HANDOFF_PROMPT notes assistant turns can be staff-written). The
    backstop must still see the customer's own most recent voice note, matching how
    app.crm_chat._last_user_text() already walks backward past a trailing assistant message on
    the text side — matching by "last USER message", not "last array element"."""
    async def fake_transcribe(_attachment):
        return "I want to talk to a human please"

    monkeypatch.setattr(voice, "transcribe", fake_transcribe)

    messages = [
        ChatMessage(role="user", content="[Voice message]", attachments=[_attachment()]),
        ChatMessage(role="assistant", content="A teammate will follow up shortly."),
    ]
    handoff_state: dict = {}
    asyncio.run(_apply_voice_transcripts(messages, handoff_state=handoff_state))
    assert handoff_state["voice_transcript"] == "I want to talk to a human please"


def test_chat_message_accepts_attachments_field():
    # Regression: POST /api/v2/chat must not 422 on the new optional field.
    msg = ChatMessage(role="user", content="[Voice message]", attachments=[_attachment()])
    assert msg.attachments[0].type == "audio"


def test_chat_message_ignores_unknown_attachment_types(monkeypatch):
    async def fail_if_called(_attachment):
        raise AssertionError("unknown attachment types must never reach transcription")

    monkeypatch.setattr(voice, "transcribe", fail_if_called)

    unknown = ChatAttachment(type="video", id="x", url="https://s3.example/clip.mp4")
    messages = [ChatMessage(role="user", content="hi", attachments=[unknown])]
    out = asyncio.run(_apply_voice_transcripts(messages))
    assert out[0].content == "hi"  # unresolved, untouched — never passed to voice.transcribe

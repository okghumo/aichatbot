"""State tag on the first WhatsApp message -> reply-language prompt; tag never reaches the model."""
import asyncio
import json

import pytest

from app import llm as llm_module
from app import session_store
from app.region import english_switch_signal, region_from_messages, split_region_tag
from app.schemas import ChatMessage
from tests.conftest import FakeRedis

FIRST = "Hi! I want to book Bungee or Rafting in Rishikesh. Please share price. "


def _msgs(first, *more):
    out = [ChatMessage(role="user", content=first)]
    for i, text in enumerate(more):
        out.append(ChatMessage(role="assistant" if i % 2 == 0 else "user", content=text))
    return out


@pytest.mark.parametrize("tag,code", [("(GJ)", "GJ"), ("(mh)", "MH"), ("(DL)", "DL"), ("[gj]", "GJ"), ("( DL )", "DL")])
def test_tag_is_found_and_stripped(tag, code):
    clean, found = split_region_tag(FIRST + tag)
    assert found == code
    assert clean == FIRST.strip()


def test_unknown_or_unbracketed_codes_are_ignored():
    for text in ["bungee price (UP)", "gj bungee", "dl price", "I am from GJ", "call me (HR)"]:
        assert split_region_tag(text) == (text, None)


def test_only_the_first_user_message_counts_and_is_cleaned():
    msgs = _msgs(FIRST + "(GJ)", "Sure! Kitne log?", "2 people (DL)")
    cleaned, code = region_from_messages(msgs)
    assert code == "GJ"
    assert "(GJ)" not in cleaned[0].content and cleaned[2].content == "2 people (DL)"
    assert msgs[0].content.endswith("(GJ)")          # the caller's object is untouched


def test_tag_only_message_still_has_text():
    cleaned, code = region_from_messages(_msgs("(MH)"))
    assert code == "MH" and cleaned[0].content == "Hi"


def _system(messages):
    return json.dumps(messages[0]["content"]), json.dumps(messages[1:])


@pytest.mark.parametrize("code,phrase", [
    ("GJ", "Gujarati written in English letters"), ("MH", "Marathi written in English letters"),
    ("DL", "Hinglish (Hindi in English letters)"),
])
def test_whatsapp_gets_language_prompt_and_model_never_sees_tag(code, phrase):
    messages = asyncio.run(llm_module.build_messages(_msgs(FIRST + f"({code})"), "wa-1", channel="whatsapp"))
    system, rest = _system(messages)
    assert phrase in system and "Roman script only" in system
    assert f"({code})" not in rest and "(GJ)" not in system


def test_untagged_whatsapp_and_web_get_no_language_prompt():
    for channel in ("whatsapp", None):
        messages = asyncio.run(llm_module.build_messages(_msgs(FIRST + "(GJ)" if channel is None else FIRST), "s-1", channel=channel))
        system, _ = _system(messages)
        assert "Reply language — set by the customer's region" not in system


def test_region_survives_a_trimmed_history_via_redis(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    asyncio.run(llm_module.build_messages(_msgs(FIRST + "(MH)"), "wa-2", channel="whatsapp"))
    later = [ChatMessage(role="user", content="2 people")]        # CRM dropped the first message
    messages = asyncio.run(llm_module.build_messages(later, "wa-2", channel="whatsapp"))
    assert "Marathi written in English letters" in _system(messages)[0]


# --- English-switch heuristic -------------------------------------------------------------------

def _u(*texts):
    return [ChatMessage(role="user", content=t) for t in texts]


def test_single_english_message_is_not_enough_to_switch():
    assert english_switch_signal(_u("Tell me the total cost for this please"), "MH") is None


def test_two_plain_english_messages_in_a_row_switch():
    assert english_switch_signal(_u("Okay final few questions", "Just give me a rough estimate please"), "MH") is True


def test_one_marker_word_anywhere_keeps_it_regional_even_after_english():
    msgs = _u("Okay final few questions", "Tumhala kiti vel lagel?", "Just give me a rough estimate")
    # latest message has no marker but is only 1 signal after the regional one resets the streak
    assert english_switch_signal(msgs, "MH") is None


def test_a_marker_word_immediately_reverts_an_active_switch():
    msgs = _u("Okay final few questions", "Just give me a rough estimate", "Tumhi sangu shakta ka?")
    assert english_switch_signal(msgs, "MH") is False


def test_short_replies_and_numbers_do_not_count_either_way():
    assert english_switch_signal(_u("ok", "14 km", "thanks"), "MH") is None


def test_no_evidence_when_there_are_no_user_messages():
    assert english_switch_signal([], "MH") is None


def test_sustained_english_flips_the_system_prompt_to_english(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    msgs = _msgs(
        FIRST + "(MH)",
        "Changla prashna!",
        "Okay final few questions",
        "Tell me the total cost for this trip",
        "Just give me a rough estimate please",
    )
    messages = asyncio.run(llm_module.build_messages(msgs, "wa-3", channel="whatsapp"))
    system, _ = _system(messages)
    assert "customer switched to English" in system
    assert "Use respectful 'tumhi'" not in system   # the MH style block itself is gone


def test_the_tagged_greeting_itself_does_not_count_as_an_english_signal(monkeypatch):
    """Regression: the tagged first message is often an ad-flow template the customer never typed
    (like FIRST above) — one real English reply after it must NOT be enough to switch on its own."""
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    one_reply = _msgs(FIRST + "(MH)", "Changla prashna!", "Tell me the total cost for this trip")
    messages = asyncio.run(llm_module.build_messages(one_reply, "wa-5", channel="whatsapp"))
    assert "Marathi written in English letters" in _system(messages)[0]   # still regional, only 1 real signal

    two_replies = one_reply + [
        ChatMessage(role="assistant", content="Sure!"),
        ChatMessage(role="user", content="Just give me a rough estimate please"),
    ]
    messages = asyncio.run(llm_module.build_messages(two_replies, "wa-5", channel="whatsapp"))
    assert "customer switched to English" in _system(messages)[0]         # now 2 real signals


def test_switch_survives_a_trimmed_history_then_reverts_on_a_marker_word(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    msgs = _msgs(
        FIRST + "(MH)", "Changla prashna!", "Okay final few questions",
        "Tell me the price", "Just give me a rough estimate please",
    )
    asyncio.run(llm_module.build_messages(msgs, "wa-4", channel="whatsapp"))

    # CRM sends only the latest turn, with nothing to judge the language from — the switch persists.
    trimmed = [ChatMessage(role="user", content="thanks")]
    messages = asyncio.run(llm_module.build_messages(trimmed, "wa-4", channel="whatsapp"))
    assert "customer switched to English" in _system(messages)[0]

    # A later message with a real Marathi marker word reverts it.
    back = [ChatMessage(role="user", content="Tumhi sangu shakta ka?")]
    messages = asyncio.run(llm_module.build_messages(back, "wa-4", channel="whatsapp"))
    assert "Marathi written in English letters" in _system(messages)[0]

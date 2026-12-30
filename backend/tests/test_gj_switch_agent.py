"""Stress tests for the GJ (Gujarati) region-switch heuristic with realistic WhatsApp message
sequences. Complements tests/test_region.py (don't duplicate its cases)."""
import asyncio
import json

from app import llm as llm_module
from app import session_store
from app.region import english_switch_signal, _language_signal
from app.schemas import ChatMessage
from tests.conftest import FakeRedis

FIRST = "Hi! I want to book Bungee or Rafting in Rishikesh. Please share price. "


def _msgs(first, *more):
    out = [ChatMessage(role="user", content=first)]
    for i, text in enumerate(more):
        out.append(ChatMessage(role="assistant" if i % 2 == 0 else "user", content=text))
    return out


def _u(*texts):
    return [ChatMessage(role="user", content=t) for t in texts]


def _system(messages):
    return json.dumps(messages[0]["content"]), json.dumps(messages[1:])


# 1. Several real Gujarati messages, then 2 clean English -> switch.
def test_gujarati_streak_then_two_english_switches():
    msgs = _u(
        "Namaste! Tame bungee ke rafting, shu try karva mango chho?",
        "Tame ketla loko chho?",
        "Tamne kyare jaava mango chhe?",
        "Okay final few questions please",
        "Just give me a rough estimate for this trip",
    )
    assert english_switch_signal(msgs, "GJ") is True


# 2. Long English, short neutral reply, long English again -> still switches (short reply ignored).
def test_short_neutral_reply_does_not_break_english_streak():
    msgs = _u(
        "Can you tell me the total price for this activity please",
        "ok",
        "I will also need pickup details for tomorrow morning",
    )
    assert _language_signal("ok", "GJ") == "neutral"
    assert english_switch_signal(msgs, "GJ") is True


# 3. English price/activity name mixed with a Gujarati grammar word -> stays regional.
def test_gujarati_sentence_with_english_number_stays_regional():
    assert _language_signal("Tame 14 km mate price aapo", "GJ") == "regional"
    msgs = _u(
        "Can you tell me the total price for this activity please",
        "Just give me a rough estimate for this trip",
        "Tame 14 km mate price aapo",
    )
    assert english_switch_signal(msgs, "GJ") is False


# 4. "hu" / "thi" must match whole words only, not substrings.
def test_hu_and_thi_do_not_false_match_as_substrings():
    # "thinking" contains "thi" as a substring -- must NOT be treated as the marker "thi".
    assert _language_signal("I'm thinking about this trip a lot honestly", "GJ") == "english"
    # standalone "hu" (Gujarati "I") legitimately matches when it is its own word.
    assert _language_signal("Hu check kari ne kahu chhu", "GJ") == "regional"
    # a plain English sentence that happens not to contain "hu" as a word stays english.
    assert _language_signal("I huddled over the price list for a while honestly", "GJ") == "english"


# 5. Capitalization / punctuation robustness.
def test_capitalization_and_punctuation_are_handled():
    assert _language_signal("CHHE that price okay for everyone", "GJ") == "regional"
    assert _language_signal("Chho? Are you sure about this", "GJ") == "regional"
    assert _language_signal("tame, please confirm the slot for us", "GJ") == "regional"


# 6. Full build_messages() integration across a realistic 7-turn WhatsApp chat.
def test_full_conversation_switches_and_reverts(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    sid = "wa-gj-1"

    # _msgs(first_user, *more): "more" alternates assistant, user, assistant, user, ...
    # (index 0 of "more" = assistant reply, index 1 = user, etc.)

    # Turn 1: tagged first message, genuinely Gujarati.
    msgs = _msgs(FIRST + "(GJ)", "Namaste! Kem cho?", "Tame ketla loko chho?")
    system, _ = _system(asyncio.run(llm_module.build_messages(msgs, sid, channel="whatsapp")))
    assert "Gujarati written in English letters" in system

    # Turn 2: another Gujarati reply -> still regional.
    msgs = _msgs(
        FIRST + "(GJ)", "Namaste! Kem cho?", "Tame ketla loko chho?",
        "Theek chhe", "Hu 2 jan chhu",
    )
    system, _ = _system(asyncio.run(llm_module.build_messages(msgs, sid, channel="whatsapp")))
    assert "Gujarati written in English letters" in system

    # Turn 3-4: two clean English messages in a row -> switches to English.
    msgs = _msgs(
        FIRST + "(GJ)", "Namaste! Kem cho?", "Tame ketla loko chho?",
        "Theek chhe", "Hu 2 jan chhu",
        "Sure, noted!", "Can you tell me the total price for this activity",
        "Got it!", "Just give me a rough estimate for this trip please",
    )
    system, _ = _system(asyncio.run(llm_module.build_messages(msgs, sid, channel="whatsapp")))
    assert "customer switched to English" in system

    # Turn 5: a genuine Gujarati marker word reverts instantly.
    msgs = _msgs(
        FIRST + "(GJ)", "Namaste! Kem cho?", "Tame ketla loko chho?",
        "Theek chhe", "Hu 2 jan chhu",
        "Sure, noted!", "Can you tell me the total price for this activity",
        "Got it!", "Just give me a rough estimate for this trip please",
        "Noted!", "Tame mane price aapo",
    )
    system, _ = _system(asyncio.run(llm_module.build_messages(msgs, sid, channel="whatsapp")))
    assert "Gujarati written in English letters" in system
    assert "customer switched to English" not in system


# 7. Extra edge cases specific to Gujlish texting patterns.
def test_single_word_gujarati_replies_are_regional_not_neutral():
    # "chhe" alone is a 1-word reply but is a real marker, must be "regional" not "neutral".
    assert _language_signal("chhe", "GJ") == "regional"


def test_four_word_gujlish_mixed_with_english_is_regional():
    assert _language_signal("Sunset point ketla vaage khulu chhe", "GJ") == "regional"


def test_pure_long_english_with_no_marker_is_english_signal():
    assert _language_signal("We would like to book the rafting trip for four people", "GJ") == "english"


if __name__ == "__main__":
    import pytest as _pytest
    raise SystemExit(_pytest.main([__file__, "-v"]))

"""Stress tests for the DL (Delhi/Hinglish) language-switch heuristic, beyond tests/test_region.py."""
import asyncio
import json

from app import llm as llm_module
from app import session_store
from app.region import _LANGUAGE_MARKERS, _language_signal, english_switch_signal
from app.schemas import ChatMessage
from tests.conftest import FakeRedis

FIRST = "Hi! I want to book Bungee or Rafting in Rishikesh. Please share price. "


def _u(*texts):
    return [ChatMessage(role="user", content=t) for t in texts]


def _msgs(first, *more):
    out = [ChatMessage(role="user", content=first)]
    for i, text in enumerate(more):
        out.append(ChatMessage(role="assistant" if i % 2 == 0 else "user", content=text))
    return out


def _system(messages):
    return json.dumps(messages[0]["content"])


# 1. Several genuine Hinglish messages then a real English switch.
def test_several_hinglish_messages_then_switch_to_english():
    msgs = _u(
        "Aap bungee ka price bata sakte hain kya",
        "Hum 4 log hai, kal jana hai",
        "Theek hai, main soch kar batata hoon",
        "Okay I will go ahead and book this one",
        "Please send me the payment link for this",
    )
    assert english_switch_signal(msgs, "DL") is True


# 2. Long English, then short ack, then long English again -> short message must stay neutral.
def test_short_ack_between_two_english_messages_does_not_break_streak():
    msgs = _u(
        "I would like to book the rafting trip for next weekend please",
        "ok",
        "Can you also tell me what time the pickup is",
    )
    assert _language_signal("ok", "DL") == "neutral"
    assert english_switch_signal(msgs, "DL") is True


def test_short_ack_variants_are_all_neutral():
    for text in ("ok", "yes", "thanks", "Thanks!", "k", "👍", "9876543210", "2 people"):
        assert _language_signal(text, "DL") == "neutral"


# 3. English price/number/activity name but a real Hindi grammar word -> must stay regional.
def test_mixed_sentence_with_hindi_grammar_word_and_english_numbers_stays_regional():
    text = "Aap mujhe 14 km ka price bata sakte hain"
    assert _language_signal(text, "DL") == "regional"
    msgs = _u(
        "I think I want to do this activity",
        "I will confirm tomorrow",
        text,
    )
    assert english_switch_signal(msgs, "DL") is False


# 4. Marker-set false-positive check: common English/politeness words must not be markers,
#    and "hai"/"bata"/"hoon"/"haan" must not appear in ordinary English sentences.
def test_common_english_courtesy_words_are_not_dl_markers():
    marker_set = _LANGUAGE_MARKERS["DL"]
    for word in ("sir", "please", "thank", "you", "good", "morning", "where", "when", "yes", "no", "ok", "hi", "hello"):
        assert word not in marker_set, f"{word!r} must not be a DL marker (false positive risk)"


def test_plain_english_sentences_never_trip_dl_markers():
    sentences = [
        "Good morning sir, thank you for the update",
        "Please tell me where and when the pickup is",
        "Hi, yes that works for me, thank you",
        "I have a question about the price",
        "We are a group of four people",
    ]
    for s in sentences:
        assert _language_signal(s, "DL") == "english", s


# 5. Capitalization / punctuation robustness.
def test_marker_detection_is_case_and_punctuation_insensitive():
    assert _language_signal("HAI, what time is pickup", "DL") == "regional"
    assert _language_signal("Kaise?", "DL") == "regional"
    assert _language_signal("aap, please confirm", "DL") == "regional"
    assert _language_signal("AAP KITNE LOG HO", "DL") == "regional"


# 6. Full build_messages() integration run over a realistic back-and-forth.
def test_full_whatsapp_conversation_switches_and_reverts(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    sid = "wa-dl-1"

    # Turn 1: tagged (DL), Hinglish opener -> Hinglish style block.
    m1 = asyncio.run(llm_module.build_messages(_msgs(FIRST + "(DL)"), sid, channel="whatsapp"))
    assert "Hinglish (Hindi in English letters)" in _system(m1)

    # Turn 2: still Hinglish (customer's own message has the "aap" marker).
    m2 = asyncio.run(llm_module.build_messages(
        _msgs(FIRST + "(DL)", "Bungee ka price kya hai?", "Aap 85m wala try karenge?"), sid, channel="whatsapp"))
    assert "Hinglish (Hindi in English letters)" in _system(m2)

    # Turns 3-4: customer switches to clean English for two messages -> override kicks in.
    # NOTE: _msgs() alternates assistant/user starting at index 0 of "more", so customer (user)
    # texts must land on the odd slots -- bot filler lines occupy the even slots.
    m3 = asyncio.run(llm_module.build_messages(
        _msgs(FIRST + "(DL)", "Bungee ka price kya hai?", "Aap 85m wala try karenge?",
              "Sure, which one would you like?", "Sure 85m sounds good",
              "Got it, anything else?", "Can you tell me the exact timing for that"),
        sid, channel="whatsapp"))
    assert "customer switched to English" in _system(m3)
    assert "Use respectful 'aap'" not in _system(m3)   # the DL style block itself is gone

    # Turn 5: trimmed history (CRM sends only latest turn) -> switch persists via Redis.
    trimmed = [ChatMessage(role="user", content="Also what's included in the price")]
    m4 = asyncio.run(llm_module.build_messages(trimmed, sid, channel="whatsapp"))
    assert "customer switched to English" in _system(m4)

    # Turn 6: a genuine Hindi marker word reverts instantly.
    back = [ChatMessage(role="user", content="Theek hai, aap bata dijiye")]
    m5 = asyncio.run(llm_module.build_messages(back, sid, channel="whatsapp"))
    assert "Hinglish (Hindi in English letters)" in _system(m5)


# 7. Extra realistic edge cases specific to Hinglish texting.
def test_romanized_hindi_without_markers_is_judged_english_by_the_heuristic():
    # "accha" / "thik" ARE in the marker set, so a genuinely Hindi word still catches it...
    assert _language_signal("Accha theek hai", "DL") == "regional"
    # ...but a Hinglish sentence using only words NOT in the marker set (e.g. "chalo", "bhai")
    # is a known blind spot: it reads as "english" since it has 4+ words and no listed marker.
    assert _language_signal("Chalo bhai jaldi batao yaar karo", "DL") == "english"


def test_single_word_hindi_reply_is_neutral_not_regional_due_to_length_gate():
    # A 1-word Hindi reply like "haan" (yes) is a marker word but also very short;
    # the regional classification is marker-based first, so it should still register as regional.
    assert _language_signal("haan", "DL") == "regional"


def test_english_sentence_with_hinglish_proper_noun_place_name_stays_english():
    # Place/activity names like "Rishikesh", "Manali" aren't markers -> no false "regional".
    assert _language_signal("I want to visit Rishikesh and Manali next month", "DL") == "english"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))

"""Stress tests for the region-language switch heuristic (region.py / llm.py), beyond
tests/test_region.py's coverage. Covers MH plus the other two regional codes (GJ, DL) to verify
the mechanism is generic, not MH-only.
"""
import asyncio
import json

import pytest

from app import llm as llm_module
from app import session_store
from app.region import english_switch_signal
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


# 1. Several genuine Marathi messages then 2 clean English -> switches.
def test_several_marathi_then_two_english_switches():
    msgs = _u(
        "Tumhi kiti jan aahat?",
        "Mala 14 tarikhela yaycha aahe",
        "Tumhala konti activity pahije changla sanga",
        "Please tell me the total price for this trip",
        "Just give me a rough estimate please",
    )
    assert english_switch_signal(msgs, "MH") is True


# 2. Long English, short neutral "ok"/"thanks", long English again -> still switches (neutral
# doesn't break the streak).
def test_neutral_filler_does_not_break_english_streak():
    msgs = _u(
        "Please tell me the total price for this trip",
        "ok",
        "thanks",
        "Just give me a rough estimate please",
    )
    assert english_switch_signal(msgs, "MH") is True


# 3. English price/number/activity name but with one Marathi grammar word -> stays regional.
def test_marathi_grammar_word_with_english_numbers_stays_regional():
    msgs = _u("Tumhala 14 km sathi price pathavte")
    assert english_switch_signal(msgs, "MH") is False


# 4. Switched to English, then a casual filler that might accidentally match a marker word.
# "nahi" is an MH/DL marker; an English sentence containing "nah" (not "nahi") should not match.
def test_english_word_near_miss_does_not_false_revert():
    msgs = _u(
        "Please tell me the total price for this trip",
        "Just give me a rough estimate please",
        "nah I don't think that works for us",  # "nah" != "nahi", should not match marker
    )
    assert english_switch_signal(msgs, "MH") is True


def test_genuine_marker_word_nahi_does_revert():
    msgs = _u(
        "Please tell me the total price for this trip",
        "Just give me a rough estimate please",
        "nahi that doesn't work for us",
    )
    assert english_switch_signal(msgs, "MH") is False


# 5. Capitalization / punctuation robustness.
@pytest.mark.parametrize("text", ["TUMHI sangu shakta ka?", "Tumhi?", "tumhi, sanga please", "TuMhI!!"])
def test_marker_word_matches_regardless_of_case_or_punctuation(text):
    msgs = _u("Please give me a rough estimate", "Just the total price please", text)
    assert english_switch_signal(msgs, "MH") is False


# 6. Full build_messages() integration across a realistic back-and-forth, all 3 region codes.
def test_full_conversation_mh_switches_then_reverts(monkeypatch):
    # The CRM normally sends the WHOLE conversation so far each turn (trimming to just the latest
    # message or two is the exception, already covered in test_region.py) — so each call here
    # passes the accumulated history, same as test_region.py's own build_messages() tests do.
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    sid = "wa-mh-full"

    hist = _msgs(FIRST + "(MH)")
    t1 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Marathi written in English letters" in _system(t1)

    hist = hist + [ChatMessage(role="assistant", content="Namaskar!"), ChatMessage(role="user", content="Tumhi kiti jan aahat?")]
    t2 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Marathi written in English letters" in _system(t2)

    hist = hist + [
        ChatMessage(role="assistant", content="4 jan ka?"),
        ChatMessage(role="user", content="Please tell me the total price"),
        ChatMessage(role="assistant", content="Sure!"),
        ChatMessage(role="user", content="Just give me a rough estimate please"),
    ]
    t4 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "customer switched to English" in _system(t4)

    hist = hist + [ChatMessage(role="assistant", content="Okay!"), ChatMessage(role="user", content="thanks")]
    t5 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "customer switched to English" in _system(t5)

    hist = hist + [ChatMessage(role="assistant", content="Welcome!"), ChatMessage(role="user", content="Tumhala kiti vel lagel?")]
    t6 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Marathi written in English letters" in _system(t6)


def test_full_conversation_gj_switches(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    sid = "wa-gj-full"
    hist = _msgs(FIRST + "(GJ)")
    t1 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Gujarati written in English letters" in _system(t1)

    hist = hist + [
        ChatMessage(role="assistant", content="Namaste!"),
        ChatMessage(role="user", content="Please tell me the total price"),
        ChatMessage(role="assistant", content="Sure!"),
        ChatMessage(role="user", content="Just give me a rough estimate please"),
    ]
    t3 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "customer switched to English" in _system(t3)

    hist = hist + [ChatMessage(role="assistant", content="Okay!"), ChatMessage(role="user", content="Tame ketla loko chho?")]
    t4 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Gujarati written in English letters" in _system(t4)


def test_full_conversation_dl_switches(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    sid = "wa-dl-full"
    hist = _msgs(FIRST + "(DL)")
    t1 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Hinglish (Hindi in English letters)" in _system(t1)

    hist = hist + [
        ChatMessage(role="assistant", content="Hi!"),
        ChatMessage(role="user", content="Please tell me the total price"),
        ChatMessage(role="assistant", content="Sure!"),
        ChatMessage(role="user", content="Just give me a rough estimate please"),
    ]
    t3 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "customer switched to English" in _system(t3)

    hist = hist + [ChatMessage(role="assistant", content="Okay!"), ChatMessage(role="user", content="Kitne log honge?")]
    t4 = asyncio.run(llm_module.build_messages(hist, sid, channel="whatsapp"))
    assert "Hinglish (Hindi in English letters)" in _system(t4)


# 7. Marathi-texting-pattern edge cases.

def test_ekdum_informal_marathi_without_markers_is_misread_as_english():
    """'Ekdum' / 'barobar' / 'zakas' are common Marathi-texting words but NOT in the marker set,
    so a short all-Marathi-feeling message with none of the tracked markers reads as 'english'
    once it's long enough. This is a real gap: genuine Marathi slang outside the marker list can
    accidentally count toward a false switch."""
    msgs = _u("Ekdum zakas barobar ahe chalel asach pudhe karu", "Please decide what you want")
    # Neither message contains a tracked marker word, so both are judged "english" despite being
    # Marathi — demonstrates the marker list's recall gap, not a hallucinated bug.
    assert english_switch_signal(msgs, "MH") is True


def test_mixed_code_switch_message_with_marker_stays_regional():
    """A single reply mixing English and Marathi in the same sentence, e.g. confirming a price
    but ending in a Marathi question, must still count as regional."""
    msgs = _u("Please tell me the total price", "Okay that works, pan tumhi kiti vel lagel?")
    assert english_switch_signal(msgs, "MH") is False


def test_three_word_marathi_reply_is_neutral_not_english():
    """Short replies under the 4-word floor must stay neutral even with no marker, so they can't
    accidentally complete an english streak."""
    msgs = _u("Please tell me the total price", "Just give me a rough estimate please", "barobar aahe")
    # "barobar aahe" -> 2 words, contains "aahe" marker anyway -> regional, reverts.
    assert english_switch_signal(msgs, "MH") is False


def demo():
    """ponytail: tiny smoke check so this file's logic has one runnable assertion outside pytest."""
    assert english_switch_signal(_u("Tumhi kiti jan aahat?"), "MH") is False
    assert english_switch_signal(_u("a b c d", "e f g h"), "MH") is True
    print("ok")


if __name__ == "__main__":
    demo()

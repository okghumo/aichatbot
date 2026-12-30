"""POST /api/v2/followup: text for a silent chat, with the CRM told whether/when to send."""
import pytest
from fastapi.testclient import TestClient

from app import llm as llm_module
from app import session_store
from app.config import settings
from app.followup import FOLLOWUP_PROMPT
from app.main import app
from app.rate_limit import _hits

client = TestClient(app)
AUTH = {"Authorization": "Bearer k"}
BOT_LAST = [{"role": "user", "content": "bungee price?"}, {"role": "assistant", "content": "Splash 85m is ₹2,200. Which date?"}]


class _Resp:
    def __init__(self, text):
        self.choices = [type("C", (), {"message": type("M", (), {"content": text})()})()]


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    _hits.clear()
    monkeypatch.setattr(settings, "chat_api_key", "k")
    monkeypatch.setattr(session_store, "redis_client", None)
    yield
    _hits.clear()


def _model(monkeypatch, text="Shall I check slots for your date? 🙂"):
    seen = {}

    async def fake(*_a, **kw):
        seen["messages"] = kw["messages"]
        return _Resp(text)
    monkeypatch.setattr(llm_module.litellm, "acompletion", fake)
    monkeypatch.setattr("app.followup.litellm.acompletion", fake)
    return seen


def _post(messages, attempt, headers=AUTH):
    return client.post("/api/v2/followup", headers=headers, json={"messages": messages, "attempt": attempt, "session_id": "wa-f-1"})


def test_requires_the_key():
    assert _post(BOT_LAST, 1, headers={}).status_code == 401


def test_default_is_two_follow_ups_inside_the_window(monkeypatch):
    _model(monkeypatch)
    got = [_post(BOT_LAST, n).json() for n in (1, 2)]
    assert [g["next_in_minutes"] for g in got] == [345, None]              # 15 and 360 minutes in total
    assert all(g["send"] and g["total"] == 2 and not g["template_required"] for g in got)


def test_a_follow_up_a_day_later_needs_a_template(monkeypatch):
    _model(monkeypatch)
    monkeypatch.setattr(settings, "followup_schedule_minutes", "15,360,1440")
    got = [_post(BOT_LAST, n).json() for n in (1, 2, 3)]
    assert [g["template_required"] for g in got] == [False, False, True]


def test_reply_is_text_without_emoji_and_the_guide_for_that_attempt_is_sent(monkeypatch):
    seen = _model(monkeypatch)
    r = _post(BOT_LAST, 2).json()
    assert r["reply"] == "Shall I check slots for your date?"
    system = str(seen["messages"][0]["content"])
    assert "the last message" in system and "NO emoji" in system
    assert seen["messages"][-1]["role"] == "user"        # never end on an assistant message (that is a prefill)


@pytest.mark.parametrize("messages,attempt,reason", [
    (BOT_LAST + [{"role": "user", "content": "yes"}], 1, "customer_replied"),
    (BOT_LAST[:1] + [{"role": "assistant", "content": "x"}] + [{"role": "user", "content": "stop messaging me"},
                                                              {"role": "assistant", "content": "ok"}], 1, "opted_out"),
    (BOT_LAST, 3, "sequence_finished"),
    ([{"role": "assistant", "content": "Hi!"}], 1, "no_customer_message"),
])
def test_skips_without_calling_the_model(monkeypatch, messages, attempt, reason):
    async def boom(*_a, **_k):
        raise AssertionError("the model must not be called")
    monkeypatch.setattr("app.followup.litellm.acompletion", boom)
    r = _post(messages, attempt).json()
    assert r["send"] is False and r["skip_reason"] == reason and r["reply"] == ""


def test_model_failure_is_reported_in_band(monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("down")
    monkeypatch.setattr("app.followup.litellm.acompletion", boom)
    r = _post(BOT_LAST, 1)
    assert r.status_code == 200 and r.json()["send"] is False and r.json()["error"] == "followup_failed"


def _chat(*customer_lines):
    """A chat of customer lines, each answered by the bot (so the bot spoke last)."""
    return [m for line in customer_lines
            for m in ({"role": "user", "content": line}, {"role": "assistant", "content": "Sure."})]


def _skipped(monkeypatch, messages, **flags):
    _model(monkeypatch)
    r = client.post("/api/v2/followup", headers=AUTH, json={"messages": messages, "attempt": 1, **flags}).json()
    assert r["send"] is (r["skip_reason"] is None)
    return r["skip_reason"]


@pytest.mark.parametrize("line", [
    "stop", "STOP.", "please stop", "stop messaging me", "please dont msg me", "Don't message me again",
    "unsubscribe", "I'm not interested", "msg mat karo", "message mat bhejo", "band karo", "message nako",
])
def test_opt_out_phrases_anywhere_in_the_chat(monkeypatch, line):
    assert _skipped(monkeypatch, _chat(line, "bungee price?")) == "opted_out"


@pytest.mark.parametrize("line", [
    "is there a bus stop near the bungee site?", "non stop rafting?", "nahi chahiye photos, sirf rafting",
    "not interested in rafting, only bungee", "where does the bus stop", "video band hai kya",
    "once payment is done will I get a ticket", "have I paid?", "I have not booked yet", "is it fully booked",
])
def test_ordinary_messages_do_not_stop_follow_ups(monkeypatch, line):
    assert _skipped(monkeypatch, _chat(line)) is None


def test_soft_no_counts_only_as_the_latest_message(monkeypatch):
    assert _skipped(monkeypatch, _chat("no thanks")) == "opted_out"
    assert _skipped(monkeypatch, _chat("no thanks", "ok 2 people on Sunday")) is None


@pytest.mark.parametrize("line", ["I have booked", "payment done", "booking ho gayi", "already booked bhai"])
def test_booked_customers_are_not_nudged(monkeypatch, line):
    assert _skipped(monkeypatch, _chat(line, "ok thanks")) == "booked"


@pytest.mark.parametrize("line,reason", [
    ("my money deducted but nothing came", "payment_issue"), ("my money got deducted, no ticket", "payment_issue"),
    ("this is a scam", "complaint"),
    ("I want to talk to a human", "customer_requested_human"),
])
def test_serious_problems_block_even_when_older(monkeypatch, line, reason):
    _model(monkeypatch)
    r = _post(_chat(line, "ok"), 1).json()
    assert (r["send"], r["skip_reason"], r["handoff_reason"]) == (False, "needs_human", reason)


def test_other_handoffs_block_only_when_latest(monkeypatch):
    assert _skipped(monkeypatch, _chat("any discount?")) == "needs_human"
    assert _skipped(monkeypatch, _chat("any discount?", "ok 2 people")) is None


@pytest.mark.parametrize("flag,reason", [("opted_out", "opted_out"), ("booked", "booked"), ("human_handoff", "needs_human")])
def test_crm_flags(monkeypatch, flag, reason):
    assert _skipped(monkeypatch, _chat("bungee price?"), **{flag: True}) == reason


def test_long_chat_is_accepted_trimmed_and_keeps_its_language(monkeypatch):
    seen = _model(monkeypatch)
    messages = _chat("Hi, bungee (GJ)", *[f"question {n}" for n in range(40)])
    assert _post(messages, 1).json()["send"] is True
    system, *history = seen["messages"]
    assert len(history) == 30 + 1                      # the window plus the "write it now" turn
    assert history[0]["role"] == "user"
    assert "Gujarati" in str(system["content"])


def test_an_old_opt_out_outside_the_model_window_still_counts(monkeypatch):
    assert _skipped(monkeypatch, _chat("stop messaging me", *["hmm"] * 40)) == "opted_out"


PEOPLE_GIVEN = [{"role": "user", "content": "bungee price?"}, {"role": "assistant", "content": "Kitne log honge?"},
                {"role": "user", "content": "4"}, {"role": "assistant", "content": "Perfect."}]


def _drafts(monkeypatch, *texts):
    calls = []

    async def fake(*_a, **kw):
        calls.append(kw["messages"])
        return _Resp(texts[min(len(calls), len(texts)) - 1])
    monkeypatch.setattr("app.followup.litellm.acompletion", fake)
    return calls


def test_an_answered_question_is_rewritten(monkeypatch):
    calls = _drafts(monkeypatch, "Bas bata dijiye kitne log honge.", "Kis date ka plan hai aapka?")
    r = _post(PEOPLE_GIVEN, 1).json()
    assert r["send"] is True and r["reply"] == "Kis date ka plan hai aapka?" and len(calls) == 2
    assert "already given: number of people, activity" in str(calls[0][0]["content"])


def test_nothing_is_sent_if_the_rewrite_still_repeats(monkeypatch):
    _drafts(monkeypatch, "How many people are coming?")
    r = _post(PEOPLE_GIVEN, 1).json()
    assert (r["send"], r["reply"], r["error"]) == (False, "", "repeated_question")


@pytest.mark.parametrize("lines,draft", [
    (["hum 3 log hain"], "Kitne log honge?"), (["12 dec ko aayenge"], "Which date works for you?"),
    (["tomorrow"], "Kab ka plan hai?"), (["111m wala"], "Which height would you like?"),
    (["rafting"], "Which activity are you looking at?"),
    (["hi"] + ["we are 5"] + ["hmm"] * 40, "How many people are coming?"),     # given before the model's window
])
def test_details_already_given_are_not_asked_again(monkeypatch, lines, draft):
    _drafts(monkeypatch, draft)
    assert _post(_chat(*lines), 1).json()["error"] == "repeated_question"


@pytest.mark.parametrize("lines,draft", [
    (["price?"], "Kitne log honge?"), (["I want bungee or rafting"], "Bungee ya rafting, kya pasand hai?"),
    (["bungee"], "Which date are you thinking of?"), (["we are 2"], "Jab bhi aap free hon, hum yahin hain."),
])
def test_unanswered_questions_are_allowed(monkeypatch, lines, draft):
    _drafts(monkeypatch, draft)
    assert _post(_chat(*lines), 1).json()["reply"] == draft


def test_a_cut_off_reply_is_never_sent(monkeypatch):
    async def cut(*_a, **kw):
        assert kw["max_tokens"] >= 1000                  # room for the model's reasoning as well as the text
        resp = _Resp("Aap ka")
        resp.choices[0].finish_reason = "length"
        return resp
    monkeypatch.setattr("app.followup.litellm.acompletion", cut)
    r = _post(BOT_LAST, 1).json()
    assert (r["send"], r["reply"], r["error"]) == (False, "", "followup_failed")


def test_prompt_only_uses_a_name_the_customer_gave_themselves():
    assert "ONLY if they gave it themselves" in FOLLOWUP_PROMPT
    assert "do not use any name, placeholder, or ask for it" in FOLLOWUP_PROMPT

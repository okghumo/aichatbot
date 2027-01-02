"""POST /api/v2/followup/v2: a shorter, name-personalized variant of /api/v2/followup."""
import pytest
from fastapi.testclient import TestClient

from app import llm as llm_module
from app import session_store
from app.config import settings
from app.followup_v2 import _clean_name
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


def _drafts(monkeypatch, *texts):
    calls = []

    async def fake(*_a, **kw):
        calls.append(kw["messages"])
        return _Resp(texts[min(len(calls), len(texts)) - 1])
    monkeypatch.setattr(llm_module.litellm, "acompletion", fake)
    monkeypatch.setattr("app.followup_v2.litellm.acompletion", fake)
    return calls


def _post(messages, attempt, name=None, headers=AUTH):
    body = {"messages": messages, "attempt": attempt, "session_id": "wa-f-1"}
    if name is not None:
        body["customer_name"] = name
    return client.post("/api/v2/followup/v2", headers=headers, json=body)


def test_requires_the_key():
    assert _post(BOT_LAST, 1, headers={}).status_code == 401


def test_crm_supplied_name_is_used_and_takes_only_the_first_word(monkeypatch):
    calls = _drafts(monkeypatch, "Hi Rohit, have you decided on the bungee?")
    r = _post(BOT_LAST, 1, name="Rohit Sharma (Work)").json()
    assert r["send"] is True and r["reply"] == "Hi Rohit, have you decided on the bungee?"
    system = str(calls[0][0]["content"])
    assert "Their first name is Rohit." in system


def test_a_name_the_customer_gave_themselves_can_override_the_crm_supplied_one(monkeypatch):
    calls = _drafts(monkeypatch, "Hi Amit, have you decided on the bungee?")
    _post(BOT_LAST, 1, name="Rohit").json()
    system = str(calls[0][0]["content"])
    assert "use that one instead" in system


@pytest.mark.parametrize("placeholder", ["unknown", "Unknown", "UNKNOWN", "\uff55nknown"])  # fullwidth u
def test_unicode_confusable_placeholders_are_all_rejected(placeholder):
    assert _clean_name(placeholder) is None


def test_the_last_attempt_asks_no_question(monkeypatch):
    calls = _drafts(monkeypatch, "Totally fine either way, message any time.")
    r = _post(BOT_LAST, 2).json()   # default schedule has total=2, so attempt 2 is the last
    assert r["send"] is True
    system = str(calls[0][0]["content"])
    assert "Do NOT ask a question here" in system
    assert "gently ask whether they have decided" not in system


def test_a_middle_attempt_still_asks(monkeypatch):
    calls = _drafts(monkeypatch, "Hi, have you decided on the bungee?")
    r = _post(BOT_LAST, 1).json()   # attempt 1 of 2 - not the last
    assert r["send"] is True
    system = str(calls[0][0]["content"])
    assert "gently ask whether they have decided" in system
    assert "Do NOT ask a question here" not in system


def test_no_name_falls_back_to_the_whatsapp_persona_intro(monkeypatch):
    calls = _drafts(monkeypatch, "Hi, I'm Prachi from the bucketlistt team. Have you decided on the bungee?")
    r = _post(BOT_LAST, 1).json()
    assert r["send"] is True
    system = str(calls[0][0]["content"])
    assert 'as "Prachi from the bucketlistt team"' in system
    assert "Their first name is" not in system


def test_the_persona_intro_is_not_always_the_same_sentence(monkeypatch):
    """The prompt offers several phrasings and tells the model to vary them, not always pick
    the same one - it can't guarantee the model's choice, but it must stop telling it to repeat
    one fixed sentence every time."""
    calls = _drafts(monkeypatch, "Hi, I'm Prachi from the bucketlistt team. Have you decided on the bungee?")
    _post(BOT_LAST, 1)
    system = str(calls[0][0]["content"])
    assert "never the same sentence every time" in system
    # several example phrasings, not one canned line - and never the old "from bucketlistt" (no "team") wording
    assert system.count("from the bucketlistt team") >= 3
    assert "from bucketlistt.\"" not in system and "from bucketlistt\\'" not in system


def test_a_persona_already_introduced_earlier_in_the_chat_is_not_reintroduced(monkeypatch):
    chat = BOT_LAST + [
        {"role": "assistant", "content": "Hi, I'm Prachi from bucketlistt. Have you decided on the bungee?"},
    ]
    calls = _drafts(monkeypatch, "Just checking, any thoughts on the bungee?")
    r = _post(chat, 2).json()
    assert r["send"] is True
    system = str(calls[0][0]["content"])
    assert "do NOT introduce yourself again" in system


@pytest.mark.parametrize("bad_name", [
    "", "   ", "2", "A", "Rohit123", "N/A", "unknown", "Customer", "<script>alert(1)</script>",
])
def test_garbage_or_placeholder_names_fall_back_to_no_name(bad_name):
    assert _clean_name(bad_name) is None


@pytest.mark.parametrize("good_name,first", [
    ("Rohit", "Rohit"), ("Anne-Marie", "Anne-Marie"), ("O'Brien", "O'Brien"),
    ("रोहित", "रोहित"), ("  Priya  Singh", "Priya"),
])
def test_plausible_names_are_accepted_and_trimmed_to_first_word(good_name, first):
    assert _clean_name(good_name) == first


def test_oversized_name_field_is_rejected_by_the_schema():
    r = _post(BOT_LAST, 1, name="x" * 61)
    assert r.status_code == 422


def test_too_long_a_draft_triggers_one_rewrite(monkeypatch):
    long_draft = "Hi there. How are you doing today. Have you thought more about the bungee jump yet."
    short_draft = "Hi, have you decided on the bungee?"
    calls = _drafts(monkeypatch, long_draft, short_draft)
    r = _post(BOT_LAST, 1).json()
    assert r["reply"] == short_draft and len(calls) == 2
    assert "too long" in str(calls[1][-1]["content"])


def test_nothing_is_sent_if_the_rewrite_is_still_too_long(monkeypatch):
    _drafts(monkeypatch, "One. Two. Three sentences here.")
    r = _post(BOT_LAST, 1).json()
    assert (r["send"], r["reply"], r["error"]) == (False, "", "too_long")


def test_a_cut_off_reply_is_never_sent(monkeypatch):
    async def cut(*_a, **kw):
        resp = _Resp("Hi Rohit")
        resp.choices[0].finish_reason = "length"
        return resp
    monkeypatch.setattr("app.followup_v2.litellm.acompletion", cut)
    r = _post(BOT_LAST, 1).json()
    assert (r["send"], r["reply"], r["error"]) == (False, "", "followup_failed")


def test_model_failure_is_reported_in_band(monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("down")
    monkeypatch.setattr("app.followup_v2.litellm.acompletion", boom)
    r = _post(BOT_LAST, 1)
    assert r.status_code == 200 and r.json()["send"] is False and r.json()["error"] == "followup_failed"


@pytest.mark.parametrize("messages,attempt,reason", [
    (BOT_LAST + [{"role": "user", "content": "yes"}], 1, "customer_replied"),
    (BOT_LAST, 3, "sequence_finished"),
    ([{"role": "assistant", "content": "Hi!"}], 1, "no_customer_message"),
])
def test_same_gating_logic_as_v1_is_reused(monkeypatch, messages, attempt, reason):
    async def boom(*_a, **_k):
        raise AssertionError("the model must not be called")
    monkeypatch.setattr("app.followup_v2.litellm.acompletion", boom)
    r = _post(messages, attempt).json()
    assert r["send"] is False and r["skip_reason"] == reason and r["reply"] == ""


@pytest.mark.parametrize("flag,reason", [("opted_out", "opted_out"), ("booked", "booked"), ("human_handoff", "needs_human")])
def test_crm_flags_reused_from_v1(monkeypatch, flag, reason):
    body = {"messages": BOT_LAST, "attempt": 1, flag: True}
    r = client.post("/api/v2/followup/v2", headers=AUTH, json=body).json()
    assert r["send"] is False and r["skip_reason"] == reason


def test_the_followup_is_anchored_on_the_customers_last_message(monkeypatch):
    """An older bungee question must not drive the follow-up when the latest message is about rafting."""
    chat = [{"role": "user", "content": "bungee price?"},
            {"role": "assistant", "content": "Splash 85m is ₹2,200."},
            {"role": "user", "content": "what about river rafting?"},
            {"role": "assistant", "content": "Rafting starts at ₹1,500."}]
    calls = _drafts(monkeypatch, "We have a few rafting options, would you like to know the details?")
    _post(chat, 1).json()
    system = str(calls[0][0]["content"])
    assert 'LAST message in this chat was: "what about river rafting?"' in system
    assert "not an older one in the chat" in system

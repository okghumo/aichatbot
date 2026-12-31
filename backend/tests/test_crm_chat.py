"""POST /api/v2/chat: auth, JSON contract, handoff (tool + backstop), idempotency."""
import re
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import llm as llm_module
from app import session_store
from app.config import settings
from app.crm_chat import HANDOFF_FALLBACK_REPLY
from app.main import app
from app.rate_limit import _hits

client = TestClient(app)
AUTH = {"Authorization": "Bearer k"}


def _body(text="hi", **extra):
    return {"messages": [{"role": "user", "content": text}], "session_id": "wa-1-1", **extra}


def _frame(**payload):
    return f"data: {json.dumps(payload)}\n\n"


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    _hits.clear()
    monkeypatch.setattr(settings, "chat_api_key", "k")
    monkeypatch.setattr(session_store, "redis_client", None)
    yield
    _hits.clear()


def _fake_stream(monkeypatch, frames, reason=None, calls=None, voice_transcript=None):
    async def _s(_msgs, _sid, channel=None, handoff_state=None):
        if calls is not None:
            calls.append(channel)
        if reason:
            handoff_state["reason"] = reason
        if voice_transcript:
            handoff_state["voice_transcript"] = voice_transcript
        for f in frames:
            yield f

    monkeypatch.setattr("app.crm_chat.stream_chat_response", _s)


OK_FRAMES = [_frame(delta="Hello ", done=False), _frame(delta="there", done=False), _frame(delta="", done=True)]


def test_auth_required_and_503_when_unconfigured(monkeypatch):
    _fake_stream(monkeypatch, OK_FRAMES)
    assert client.post("/api/v2/chat", json=_body()).status_code == 401
    assert client.post("/api/v2/chat", json=_body(), headers={"Authorization": "Bearer x"}).status_code == 401
    monkeypatch.setattr(settings, "chat_api_key", "")
    assert client.post("/api/v2/chat", json=_body(), headers=AUTH).status_code == 503


def test_json_contract_and_default_channel(monkeypatch):
    calls = []
    _fake_stream(monkeypatch, OK_FRAMES, calls=calls)
    r = client.post("/api/v2/chat", json=_body(), headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert re.fullmatch(r"resp_[0-9a-f]{24}", body.pop("response_id"))   # our id for the reply, echoed back in CRM feedback
    assert body == {
        "session_id": "wa-1-1", "reply": "Hello there", "messages": ["Hello there"], "handoff": False,
        "handoff_reason": None, "session_capped": False, "error": None,
    }
    assert calls == ["whatsapp"]


def test_handoff_from_model_tool(monkeypatch):
    _fake_stream(monkeypatch, OK_FRAMES, reason="payment_issue")
    j = client.post("/api/v2/chat", json=_body("what is the price"), headers=AUTH).json()
    assert j["handoff"] is True and j["handoff_reason"] == "payment_issue" and j["reply"] == "Hello there"


def test_handoff_backstop_and_fallback_reply(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="", done=True)])
    j = client.post("/api/v2/chat", json=_body("I want to talk to a human please"), headers=AUTH).json()
    assert j["handoff"] and j["handoff_reason"] == "customer_requested_human"
    assert "team" in j["reply"]


def test_no_false_handoff_for_ordinary_question(monkeypatch):
    _fake_stream(monkeypatch, OK_FRAMES)
    j = client.post("/api/v2/chat", json=_body("bungee price in rishikesh?"), headers=AUTH).json()
    assert j["handoff"] is False


def test_handoff_backstop_catches_a_voice_note_the_model_missed(monkeypatch):
    """Same words, spoken instead of typed, must trip the same backstop — see HANDOFF_VOICE.md.
    The customer's typed content is just the placeholder; only the transcript says the trigger phrase."""
    _fake_stream(monkeypatch, [_frame(delta="", done=True)], voice_transcript="I want to talk to a human please")
    j = client.post("/api/v2/chat", json=_body("[Voice message]"), headers=AUTH).json()
    assert j["handoff"] and j["handoff_reason"] == "customer_requested_human"
    assert "team" in j["reply"]


def test_no_false_handoff_from_an_ordinary_voice_note(monkeypatch):
    _fake_stream(monkeypatch, OK_FRAMES, voice_transcript="bungee price in rishikesh?")
    j = client.post("/api/v2/chat", json=_body("[Voice message]"), headers=AUTH).json()
    assert j["handoff"] is False


def test_session_capped_now_hands_off_to_a_human(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="start fresh", done=False), _frame(delta="", done=True, session_capped=True)])
    j = client.post("/api/v2/chat", json=_body("human please"), headers=AUTH).json()
    assert j["session_capped"] is True and j["handoff"] is True and j["handoff_reason"] == "other"
    assert j["reply"] == HANDOFF_FALLBACK_REPLY


def test_error_frame_surfaces_in_error_field(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="", done=True, error="overloaded")])
    j = client.post("/api/v2/chat", json=_body(), headers=AUTH).json()
    assert j["error"] == "overloaded"


class _IdemRedis:
    def __init__(self):
        self.d = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.d:
            return None
        self.d[k] = v
        return True

    async def get(self, k):
        return self.d.get(k)

    async def delete(self, k):
        self.d.pop(k, None)


def test_request_id_replays_instead_of_rerunning(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", _IdemRedis())
    calls = []
    _fake_stream(monkeypatch, OK_FRAMES, calls=calls)
    first = client.post("/api/v2/chat", json=_body(request_id="wamid.1"), headers=AUTH)
    second = client.post("/api/v2/chat", json=_body(request_id="wamid.1"), headers=AUTH)
    assert len(calls) == 1
    assert second.json() == first.json()
    assert second.headers["Idempotency-Replayed"] == "true"
    # a different request_id is a new request
    client.post("/api/v2/chat", json=_body(request_id="wamid.2"), headers=AUTH)
    assert len(calls) == 2


def test_in_flight_duplicate_gets_409_and_errors_are_not_cached(monkeypatch):
    r = _IdemRedis()
    monkeypatch.setattr(session_store, "redis_client", r)
    r.d["idem:v2:wa-1-1:wamid.9"] = "pending"
    _fake_stream(monkeypatch, OK_FRAMES)
    assert client.post("/api/v2/chat", json=_body(request_id="wamid.9"), headers=AUTH).status_code == 409

    _fake_stream(monkeypatch, [_frame(delta="", done=True, error="boom")])
    client.post("/api/v2/chat", json=_body(request_id="wamid.7"), headers=AUTH)
    assert "idem:v2:wa-1-1:wamid.7" not in r.d  # retry may run again


def test_idempotency_skipped_without_redis(monkeypatch):
    calls = []
    _fake_stream(monkeypatch, OK_FRAMES, calls=calls)
    client.post("/api/v2/chat", json=_body(request_id="a"), headers=AUTH)
    client.post("/api/v2/chat", json=_body(request_id="a"), headers=AUTH)
    assert len(calls) == 2


def test_wrong_key_on_v2_is_rate_limited(monkeypatch):
    _fake_stream(monkeypatch, OK_FRAMES)
    codes = [client.post("/api/v2/chat", json=_body(), headers={"Authorization": "Bearer x"}).status_code for _ in range(25)]
    assert codes[-1] == 429


# --- real tool loop: handoff tool is v2-only, and v1 is unchanged -----------


class _ToolCallStream:
    def __init__(self, name, args):
        self._chunks = [type("C", (), {"choices": [type("Ch", (), {"delta": type("D", (), {
            "content": None,
            "tool_calls": [type("T", (), {"index": 0, "id": "c1", "function": type("F", (), {"name": name, "arguments": args})()})()],
        })()})()]})()]

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


class _TextStream(_ToolCallStream):
    def __init__(self):
        self._chunks = [type("C", (), {"choices": [type("Ch", (), {"delta": type("D", (), {"content": "Team will follow up.", "tool_calls": None})()})()]})()]


def _drive(monkeypatch, handoff_state):
    async def no_tools():
        return []

    monkeypatch.setattr(llm_module, "load_catalog_tools", no_tools)
    offered, n = [], {"i": 0}

    async def fake_acompletion(*_a, **kw):
        offered.append({t["function"]["name"] for t in kw["tools"]})
        n["i"] += 1
        return _ToolCallStream("request_human_handoff", '{"reason": "complaint"}') if n["i"] == 1 else _TextStream()

    monkeypatch.setattr(llm_module.litellm, "acompletion", fake_acompletion)

    async def run():
        return [e async for e in llm_module._run_tool_loop([{"role": "user", "content": "x"}], "s", handoff_state)]

    return asyncio.run(run()), offered


def test_handoff_tool_sets_state_when_enabled(monkeypatch):
    state = {}
    events, offered = _drive(monkeypatch, state)
    assert state == {"reason": "complaint"}
    assert "request_human_handoff" in offered[0]
    assert ("delta", "Team will follow up.") in events


def test_lead_ticket_tool_not_offered_to_crm_but_kept_for_web(monkeypatch):
    _, offered = _drive(monkeypatch, {})
    assert "escalate_and_capture_lead" not in offered[0]
    assert "search_web" in offered[0]
    _, offered = _drive(monkeypatch, None)
    assert "escalate_and_capture_lead" in offered[0]


def test_invented_ticket_numbers_never_reach_the_customer(monkeypatch):
    from app.handoff import strip_ticket_numbers
    assert strip_ticket_numbers("Team will call you. Your ticket *LEAD-11505* is created.") == "Team will call you. Your is created."
    assert strip_ticket_numbers("Ticket number: LEAD-12345, we will call.") == "we will call."
    assert strip_ticket_numbers("Ref #LEAD-XXXXX saved.") == "saved."
    assert strip_ticket_numbers("Done! (LEAD-99999).") == "Done!."
    assert strip_ticket_numbers("No ticket here, lead time is short.") == "No ticket here, lead time is short."
    _fake_stream(monkeypatch, [_frame(delta="Team will follow up. Ticket LEAD-11505", done=False), _frame(delta="", done=True)])
    j = client.post("/api/v2/chat", json=_body(), headers=AUTH).json()
    assert j["reply"] == "Team will follow up." and "LEAD" not in "".join(j["messages"])


def test_groups_of_five_plus_and_custom_requests_hand_off():
    from app.handoff import detect_handoff
    for text in ["25 December, 8 loko nu rate", "group of 12 for rafting", "we are 6 people", "custom package please",
                 "college trip for bungee"]:
        assert detect_handoff(text) == "group_booking", text
    for text in ["4 people, bungee", "15 jan ko slot hai?", "8", "rafting price", "2 adults 1 child"]:
        assert detect_handoff(text) is None, text


def test_handoff_prompt_forbids_ticket_numbers():
    from app.handoff import HANDOFF_PROMPT
    assert "never mention or invent a ticket" in HANDOFF_PROMPT


def test_handoff_tool_not_offered_to_web_chat(monkeypatch):
    async def no_tools():
        return []

    monkeypatch.setattr(llm_module, "load_catalog_tools", no_tools)
    seen = []

    async def fake_acompletion(*_a, **kw):
        seen.append({t["function"]["name"] for t in kw["tools"]})
        return _TextStream()

    monkeypatch.setattr(llm_module.litellm, "acompletion", fake_acompletion)

    async def run():
        return [e async for e in llm_module._run_tool_loop([{"role": "user", "content": "x"}], "s")]

    asyncio.run(run())
    assert "request_human_handoff" not in seen[0]


def test_handoff_still_gets_a_reply_when_the_model_call_fails(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="", done=True, error="overloaded")])
    j = client.post("/api/v2/chat", json=_body("I want a human"), headers=AUTH).json()
    assert j["handoff"] is True and "team" in j["reply"] and j["error"] == "overloaded"


def test_struck_through_original_prices_are_removed_on_whatsapp(monkeypatch):
    frames = [_frame(delta="- Freestyle: ~~₹2,500~~ *₹2,000* and ~₹3,000~ ₹2,500, ~~old~~ news", done=False),
              _frame(delta="", done=True)]
    _fake_stream(monkeypatch, frames)
    reply = client.post("/api/v2/chat", json=_body(), headers=AUTH).json()["reply"]
    assert reply == "- Freestyle: *₹2,000* and ₹2,500, ~old~ news"


def test_strikethrough_left_alone_on_other_channels(monkeypatch):
    frames = [_frame(delta="~~₹2,500~~ ₹2,000", done=False), _frame(delta="", done=True)]
    _fake_stream(monkeypatch, frames)
    reply = client.post("/api/v2/chat", json=_body(channel="web"), headers=AUTH).json()["reply"]
    assert reply == "~~₹2,500~~ ₹2,000"


def test_reply_is_split_into_bubbles_by_paragraph():
    from app.crm_chat import _split_messages
    reply = "Nice one!\n\nHere are the prices:\n- A: ₹1\n- B: ₹2\n\nWant me to check slots?"
    assert _split_messages(reply) == ["Nice one!", "Here are the prices:\n- A: ₹1\n- B: ₹2", "Want me to check slots?"]


def test_bubbles_capped_at_four_and_length_limited():
    from app.crm_chat import _split_messages, MAX_BUBBLES, WHATSAPP_TEXT_LIMIT
    many = _split_messages("\n\n".join(f"p{i}" for i in range(7)))
    assert len(many) == MAX_BUBBLES and many[-1] == "p3\n\np4\n\np5\n\np6"
    long = _split_messages("\n".join("x" * 100 for _ in range(60)))   # one 6000-char paragraph
    assert len(long) == 2 and all(len(b) <= WHATSAPP_TEXT_LIMIT for b in long)
    assert _split_messages("") == []


def test_handoff_fallback_reply_gets_a_bubble(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="", done=True)])
    body = client.post("/api/v2/chat", json=_body("I want to talk to a human"), headers=AUTH).json()
    assert body["handoff"] and body["messages"] == [body["reply"]]


def _sse_frames(text):
    return [json.loads(line[5:]) for line in text.split("\n\n") if line.startswith("data:")]


def test_stream_endpoint_sends_status_deltas_and_one_final_frame(monkeypatch):
    frames = [
        _frame(status="Checking availability…", done=False),
        _frame(delta="Nice! ~~₹2,500~~ ₹2,000", done=False),
        _frame(delta="\n\nWant slots?", done=False),
        _frame(delta="", done=True),
    ]
    _fake_stream(monkeypatch, frames)
    r = client.post("/api/v2/chat/stream", json=_body(), headers=AUTH)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    out = _sse_frames(r.text)
    assert out[0] == {"status": "Checking availability…", "done": False}
    assert [f["delta"] for f in out if f.get("delta")] == ["Nice! ~~₹2,500~~ ₹2,000", "\n\nWant slots?"]  # raw
    final = out[-1]
    assert final["done"] is True and sum(1 for f in out if f["done"]) == 1
    assert final["reply"] == "Nice! ₹2,000\n\nWant slots?"                   # canonical: old price removed
    assert final["messages"] == ["Nice! ₹2,000", "Want slots?"]
    assert final["handoff"] is False and final["error"] is None


def test_stream_endpoint_requires_the_key(monkeypatch):
    _fake_stream(monkeypatch, OK_FRAMES)
    assert client.post("/api/v2/chat/stream", json=_body()).status_code == 401
    assert client.post("/api/v2/chat/stream", json=_body(), headers={"Authorization": "Bearer x"}).status_code == 401


def test_stream_final_frame_carries_handoff_and_error(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="", done=True, error="boom")])
    final = _sse_frames(client.post("/api/v2/chat/stream", json=_body("I want a human agent"), headers=AUTH).text)[-1]
    assert final["handoff"] is True and final["error"] == "boom" and final["reply"]


def test_empty_reply_without_error_is_reported_as_an_error(monkeypatch):
    _fake_stream(monkeypatch, [_frame(delta="", done=True)])
    body = client.post("/api/v2/chat", json=_body("what is the weather like on mars today"), headers=AUTH).json()
    assert body["reply"] == "" and body["messages"] == [] and body["error"] == "empty_reply"


def test_response_id_is_logged_with_prompt_versions_and_replayed_unchanged(monkeypatch):
    from app import db
    monkeypatch.setattr(session_store, "redis_client", _IdemRedis())
    _fake_stream(monkeypatch, OK_FRAMES)
    body = {**_body(), "request_id": "req-9"}
    first = client.post("/api/v2/chat", json=body, headers=AUTH).json()
    again = client.post("/api/v2/chat", json=body, headers=AUTH).json()
    assert first["response_id"] == again["response_id"]
    [row] = db.query("SELECT * FROM response_log")
    assert row["response_id"] == first["response_id"] and row["request_id"] == "req-9"
    assert json.loads(row["prompt_versions_json"]) == {"knowledge_base": 1, "whatsapp_persona": 1, "whatsapp_style": 1}

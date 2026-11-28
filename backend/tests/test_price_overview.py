"""The fixed WhatsApp price message: sent word for word for "all prices" asks, never for one activity."""
import pytest
from fastapi.testclient import TestClient

from app import llm as llm_module
from app import offer_store
from app import session_store
from app.config import settings
from app.main import app
from app import price_overview as po
from app.price_overview import price_overview_text, should_send_overview, wants_price_overview
from app.rate_limit import _hits

client = TestClient(app)
AUTH = {"Authorization": "Bearer k"}


@pytest.mark.parametrize("text", [
    "send me the price list", "all prices please", "what all activities do you offer?", "Price range?",
    "rate card", "details of all the activities", "sabhi activities ke prices batao", "what are your prices",
    "full details please", "tell me everything you offer", "prices", "options", "tell me about activities",
    "kya prices hai", "what is the cost",
])
def test_overview_asks_match(text):
    assert wants_price_overview(text)


@pytest.mark.parametrize("text", [
    "bungee price?", "what are the prices for rafting", "I want to book bungee", "hi", "",
    "rafting options", "price of 111m", "price for 4 people", "I want both with package", "I want to book bungee and rafting",
    "Hi! I want to book Bungee in Rishikesh. Please share price. (GJ)",
    "x " * 400 + "price list",
    # Naming one or more activities always goes to the model (per-activity prices, then date+headcount),
    # never the fixed/offer template, even when phrased as a general price ask.
    "Hi I want to know about bungee and rafting prices",
    "Hi! I want to book Bungee or Rafting in Rishikesh. Please share price. (MH)",
    "Hi! I want to book Bungee or Rafting in Rishikesh. Please share price. (GJ)",
    "Hi! I want to book Bungee or Rafting in Rishikesh. Please share price. (DL)",
    "rafting ane bungee no bhav shu chhe", "bungee and rafting prices",
])
def test_specific_or_other_messages_do_not_match(text):
    assert not wants_price_overview(text)


def test_only_early_in_the_chat_and_only_once():
    ask = "prices"
    assert should_send_overview([ask], [])
    assert should_send_overview(["hi", "hello", ask], ["Hi!", "Hey"])
    assert not should_send_overview(["a", "b", "c", ask], [])                         # booking stage by now
    assert not should_send_overview([ask], [price_overview_text()])                    # already sent
    assert not should_send_overview([], [])


def _no_offers(monkeypatch):
    monkeypatch.setattr(po, "_active_offers", lambda _today: [])


def test_message_is_the_one_the_user_wrote(monkeypatch):
    _no_offers(monkeypatch)
    t = price_overview_text()
    assert t.startswith("Hi! Welcome to Bucketlistt!") and t.endswith("📞 Call/WhatsApp: 8511838237")
    assert "~₹2,500~ ₹2,000" in t and "219m Maa Ganga Bungy, Devprayag: ₹6,000" in t


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    _hits.clear()
    monkeypatch.setattr(settings, "chat_api_key", "k")
    monkeypatch.setattr(session_store, "redis_client", None)
    yield
    _hits.clear()


def _no_llm(monkeypatch):
    async def boom(*_a, **_k):
        raise AssertionError("the model must not be called")
    monkeypatch.setattr(llm_module.litellm, "acompletion", boom)


def test_v2_whatsapp_gets_exact_message_in_one_bubble_without_calling_the_model(monkeypatch):
    _no_llm(monkeypatch)
    r = client.post("/api/v2/chat", headers=AUTH, json={
        "messages": [{"role": "user", "content": "send me the price list"}], "session_id": "wa-po-1"}).json()
    assert r["reply"] == price_overview_text()
    assert r["messages"] == [price_overview_text()]      # strikethrough kept, not split
    assert not r["handoff"] and not r["error"]


def test_discount_ask_still_goes_to_the_normal_flow(monkeypatch):
    seen = []

    async def fake(*_a, **_k):
        seen.append(1)
        raise RuntimeError("normal flow reached")
    monkeypatch.setattr(llm_module.litellm, "acompletion", fake)
    r = client.post("/api/v2/chat", headers=AUTH, json={
        "messages": [{"role": "user", "content": "all prices and any extra discount?"}], "session_id": "wa-po-2"}).json()
    assert seen and r["reply"] != price_overview_text()


def test_web_chat_never_gets_it(monkeypatch):
    async def fake(*_a, **_k):
        raise RuntimeError("normal flow reached")
    monkeypatch.setattr(llm_module.litellm, "acompletion", fake)
    body = client.post("/api/chat", json={"messages": [{"role": "user", "content": "send me the price list"}]}).text
    assert "Welcome to Bucketlistt" not in body


def test_state_tag_language_is_remembered_even_though_the_fixed_message_is_sent(monkeypatch):
    import asyncio
    from app.schemas import ChatMessage
    from tests.conftest import FakeRedis
    _no_llm(monkeypatch)
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())

    async def run():
        msgs = [ChatMessage(role="user", content="Hi! Please share the full price list. (GJ)")]
        _ = [f async for f in llm_module.stream_chat_response(msgs, "wa-po-region", channel="whatsapp", handoff_state={})]
        return await session_store.get_region("wa-po-region")
    assert asyncio.run(run()) == "GJ"


def test_live_offer_replaces_the_standard_message_and_expires_after_its_last_day():
    from datetime import date
    live = po._offer_text(date(2027, 12, 31))                 # last day still counts
    assert live.startswith("Hi! Welcome to Bucketlistt!") and po.SENT_MARKER in live
    assert "117M Bungee Jump: Rs. 5,000" in live and "31 Dec 2027" in live and "9286136741" in live
    assert po._offer_text(date(2028, 1, 1)) == ""             # expired -> caller falls back to price_overview.md


def test_offer_prompt_lists_the_offer_only_while_live(monkeypatch):
    assert "117M Bungee Jump: Rs. 5,000" in po.offer_prompt()
    assert "Offers after 31 Dec 2027" in po.offer_prompt() and "special offer" in po.offer_prompt()
    _no_offers(monkeypatch)
    assert po.offer_prompt() == ""


def test_tagged_offer_hint_matches_a_running_offer_by_whole_word_tag():
    offer_store.create({"name": "Bungee+Rafting Combo", "body": "Save big", "price_text": "Rs. 4,000",
                         "tags": ["bungee", "rafting"]}, "tester")
    hint = po.tagged_offer_hint("searching for bungee jumping options in rishikesh")
    assert "Bungee+Rafting Combo" in hint and "Rs. 4,000" in hint
    assert "do NOT lead with these" in hint


def test_tagged_offer_hint_ignores_unrelated_or_inactive_offers():
    offer_store.create({"name": "Paragliding deal", "body": "x", "tags": ["paragliding"]}, "tester")
    switched_off = offer_store.create({"name": "Old bungee combo", "body": "x", "tags": ["bungee"]}, "tester")
    offer_store.set_active(switched_off["id"], False, "tester")
    assert po.tagged_offer_hint("bungee jumping prices") == ""


def test_tagged_offer_hint_does_not_match_a_substring_of_another_word():
    offer_store.create({"name": "Raft deal", "body": "x", "tags": ["raft"]}, "tester")
    assert po.tagged_offer_hint("searching for crafting workshops") == ""   # "craft" contains "raft" but isn't the word


def test_tagged_offer_hint_is_empty_with_no_offers():
    assert po.tagged_offer_hint("bungee jumping options") == ""

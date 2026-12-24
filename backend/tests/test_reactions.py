import asyncio

import pytest
from conftest import FakeRedis

from app import crm_chat, reactions, session_store
from app.config import settings
from app.schemas import ChatMessage, ChatRequest


@pytest.mark.parametrize("text, expected", [
    ("ok thank you so much!", reactions.THUMBS_UP),
    ("haha nice one", reactions.LAUGH),
    ("wow omg really?!", reactions.WOW),
    ("I love this, amazing!", reactions.HEART),
    ("please, I hope it works", reactions.PRAY),
    ("sorry, please cancel my booking", reactions.SAD),
])
def test_pick_emoji_matches_tone(text, expected):
    assert reactions.pick_emoji(text) == expected


def test_pick_emoji_none_when_tone_unclear():
    assert reactions.pick_emoji("what time does the activity start") is None


@pytest.mark.parametrize("text", [
    "ok please",
    "please book it",
    "please do the needful",
    "please proceed",
])
def test_pick_emoji_bare_please_is_not_treated_as_prayer(text):
    """'please' is everyday politeness in a request, not genuine hoping/pleading — it used to
    swamp almost every message with PRAY (🙏). It must never win PRAY on its own."""
    assert reactions.pick_emoji(text) != reactions.PRAY


@pytest.mark.parametrize("text", [
    "thank you please confirm",
    "okay thanks",
    "thanks a lot",
    "noted, thank you",
])
def test_pick_emoji_thanks_wins_even_with_please_present(text):
    """Once 'please' no longer hijacks PRAY, a real 'thanks' in the same message should surface."""
    assert reactions.pick_emoji(text) == reactions.THUMBS_UP


@pytest.mark.parametrize("text", [
    "booking confirmed, all set!",
    "great, all sorted then",
    "perfect, that's finalized",
    "locked in, see you then",
])
def test_pick_emoji_confirmation_language_gets_checkmark(text):
    assert reactions.pick_emoji(text) == reactions.CONFIRMED


@pytest.mark.parametrize("text", [
    "lol my flight got cancelled, missed my connecting flight, this trip is ruined",
    "haha my wallet got stolen at the station, not sure what to do now",
    "my father passed away yesterday, I need to cancel the whole booking",
    "that was not great tbh, pretty disappointing experience",
])
def test_pick_emoji_never_laughs_or_thumbs_up_at_bad_news(text):
    """A customer telling us something went wrong, even using 'lol'/'haha' as filler or a
    positive word that's negated, must never get back a laughing or thumbs-up reaction."""
    assert reactions.pick_emoji(text) == reactions.SAD


@pytest.mark.parametrize("text", [
    "is cash on delivery or wallet payment available?",
    "love the new wallet feature on the app!",
    "wallet-friendly prices, nice",
    "this is sick!! amazing view",
    "that sunset view? absolutely sick, 10/10",
    "worst case scenario averted, thanks for the help!",
    "not stuck in traffic, all good now thanks",
    "stuck between two great options, both look amazing!",
])
def test_pick_emoji_does_not_misread_ambiguous_slang_as_bad_news(text):
    """'wallet'/'sick'/'worst'/'stuck' are common in routine questions or as positive slang
    ("that's sick", "worst case averted") and must not be mistaken for bad news on their own."""
    assert reactions.pick_emoji(text) != reactions.SAD


@pytest.mark.parametrize("text, expected", [
    ("sorry, one quick question - what time do you open tomorrow?", None),
    ("sorry for the late reply, all good now, thanks!", reactions.THUMBS_UP),
    ("no problem at all, thanks for checking", reactions.THUMBS_UP),
    ("is there any issue with paying via UPI?", None),
    ("sorry to bother you again", None),
    ("not sorry I booked this, it was amazing!", reactions.HEART),
])
def test_pick_emoji_does_not_treat_politeness_as_bad_news(text, expected):
    """'sorry'/'problem'/'issue' used as everyday politeness or in a neutral question must not
    be mistaken for the customer reporting something going wrong."""
    assert reactions.pick_emoji(text) == expected


def test_pick_emoji_never_outside_allowed_set():
    allowed = {reactions.THUMBS_UP, reactions.HEART, reactions.LAUGH, reactions.WOW, reactions.SAD,
               reactions.PRAY, reactions.CONFIRMED, reactions.SMILE, reactions.SPARKLE, reactions.STRONG}
    for text in ["thanks", "haha", "wow", "love it", "please help", "sorry", "random text",
                 "hi there", "magical trip", "nervous but excited", "first time doing this"]:
        emoji = reactions.pick_emoji(text)
        assert emoji is None or emoji in allowed


@pytest.mark.parametrize("text, expected", [
    ("hi, good morning!", reactions.SMILE),
    ("hello there", reactions.SMILE),
    ("how are you today", reactions.SMILE),
])
def test_pick_emoji_smile_for_casual_greetings(text, expected):
    assert reactions.pick_emoji(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("that sunset was magical, unforgettable trip", reactions.SPARKLE),
    ("honestly the trip of a lifetime", reactions.SPARKLE),
    ("such an incredible experience, dream come true", reactions.SPARKLE),
])
def test_pick_emoji_sparkle_for_standout_moments(text, expected):
    assert reactions.pick_emoji(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("nervous but excited for the bungee jump!", reactions.STRONG),
    ("first time doing this, wish me luck", reactions.STRONG),
    ("let's do this!!", reactions.STRONG),
])
def test_pick_emoji_strong_for_encouragement_before_an_adventure(text, expected):
    assert reactions.pick_emoji(text) == expected


def test_pick_emoji_negative_override_still_wins_over_a_greeting():
    """'hi' must never mask a real problem mentioned in the same message."""
    assert reactions.pick_emoji("hi, is my booking cancelled?") == reactions.SAD


def test_pick_emoji_a_specific_signal_outranks_a_bare_greeting():
    assert reactions.pick_emoji("hi, loved the view, amazing trip") == reactions.HEART


@pytest.mark.asyncio
async def test_should_react_cadence_is_1_and_3_of_every_3(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    results = [await reactions._should_react("s1") for _ in range(6)]
    assert results == [True, False, True, True, False, True]


@pytest.mark.asyncio
async def test_should_react_false_without_redis(monkeypatch):
    monkeypatch.setattr(session_store, "redis_client", None)
    assert await reactions._should_react("s1") is False


class _SlowFakeRedis(FakeRedis):
    """FakeRedis's get/set never actually yield control, so they can't reproduce a race between
    concurrent coroutines. This adds a real await (like a network round trip) around incr, so a
    non-atomic get-then-set implementation would lose updates here, while atomic incr won't."""

    async def incr(self, key):
        await asyncio.sleep(0)
        return await super().incr(key)


@pytest.mark.asyncio
async def test_should_react_cadence_survives_concurrent_messages(monkeypatch):
    """Several customer messages arriving in a burst (common on WhatsApp) must still land on
    exactly the 1st/3rd-of-3 cadence, not all react (or all skip) from reading the same count."""
    monkeypatch.setattr(session_store, "redis_client", _SlowFakeRedis())
    results = await asyncio.gather(*[reactions._should_react("burst") for _ in range(6)])
    assert sorted(results) == [False, False, True, True, True, True]  # 4 react, 2 skip out of 6


def _request(channel):
    return ChatRequest(messages=[ChatMessage(role="user", content="thanks!")], channel=channel, request_id="r1")


@pytest.mark.asyncio
async def test_react_in_background_skips_non_whatsapp_channel():
    """The CRM reactions endpoint reacts to a WhatsApp message; a website-widget request_id
    has no matching CRM message, so no background call should even be scheduled for it."""
    before = len(crm_chat._background_tasks)
    crm_chat._react_in_background("s1", _request("web"))
    assert len(crm_chat._background_tasks) == before


@pytest.mark.asyncio
async def test_react_in_background_schedules_for_whatsapp():
    before = len(crm_chat._background_tasks)
    crm_chat._react_in_background("s1", _request("whatsapp"))
    assert len(crm_chat._background_tasks) == before + 1
    await asyncio.gather(*crm_chat._background_tasks)  # let it finish so it doesn't leak into other tests


@pytest.mark.asyncio
async def test_maybe_react_noop_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "crm_reactions_url", "")
    monkeypatch.setattr(settings, "crm_reactions_api_key", "")
    # Would raise if it tried an HTTP call with no URL configured.
    await reactions.maybe_react("s1", "req1", "thank you!")


class _FakeResponse:
    def __init__(self, status_code, body="{}"):
        self.status_code = status_code
        self.text = body

    def json(self):
        return {}


class _FakeHttpxClient:
    """Stands in for httpx.AsyncClient so tests never make a real network call."""

    def __init__(self, response):
        self._response = response
        self.posted_to = None
        self.posted_json = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        self.posted_to, self.posted_json = url, json
        return self._response


def _configure_crm(monkeypatch, session_id="wa-1-1"):
    monkeypatch.setattr(session_store, "redis_client", FakeRedis())
    monkeypatch.setattr(settings, "reactions_enabled", True)
    monkeypatch.setattr(settings, "crm_reactions_url", "https://crm.example.com/reactions")
    monkeypatch.setattr(settings, "crm_reactions_api_key", "k")
    return session_id


@pytest.mark.asyncio
async def test_maybe_react_logs_the_attempt_and_the_sent_outcome(monkeypatch, caplog):
    """This is what 'are reactions actually going out' is monitored by in production logs —
    one line before the CRM call, one line confirming it was sent (or why it wasn't)."""
    session_id = _configure_crm(monkeypatch)
    fake_client = _FakeHttpxClient(_FakeResponse(200))
    monkeypatch.setattr(reactions.httpx, "AsyncClient", lambda timeout=5: fake_client)

    with caplog.at_level("INFO", logger="app.reactions"):
        await reactions.maybe_react(session_id, "req_abc123", "thank you so much!")

    assert fake_client.posted_to == "https://crm.example.com/reactions"
    assert fake_client.posted_json == {"message_id": "req_abc123", "emoji": reactions.THUMBS_UP}
    messages = [r.getMessage() for r in caplog.records]
    assert any("Reacting with" in m and "req_abc123" in m for m in messages)
    assert any("CRM reaction sent" in m and "req_abc123" in m for m in messages)
    # The real session_id (which embeds a phone number) must never appear in a log line.
    assert not any(session_id in m for m in messages)


@pytest.mark.asyncio
async def test_maybe_react_logs_a_warning_on_crm_failure(monkeypatch, caplog):
    session_id = _configure_crm(monkeypatch)
    fake_client = _FakeHttpxClient(_FakeResponse(409, '{"error":{"code":"CONFLICT"}}'))
    monkeypatch.setattr(reactions.httpx, "AsyncClient", lambda timeout=5: fake_client)

    with caplog.at_level("INFO", logger="app.reactions"):
        await reactions.maybe_react(session_id, "req_xyz", "thank you so much!")

    messages = [r.getMessage() for r in caplog.records]
    assert any("CRM reaction failed" in m and "409" in m for m in messages)


@pytest.mark.asyncio
async def test_kill_switch_short_circuits_before_anything_else(monkeypatch):
    """REACTIONS_ENABLED=false must stop everything, even with a fully configured CRM URL/key —
    and before the cadence counter is even touched, so turning it off mid-incident doesn't also
    depend on Redis cooperating."""
    monkeypatch.setattr(settings, "reactions_enabled", False)
    monkeypatch.setattr(settings, "crm_reactions_url", "https://crm.example.com/reactions")
    monkeypatch.setattr(settings, "crm_reactions_api_key", "k")

    async def _boom(_session_id):
        raise AssertionError("_should_react must not run while the kill switch is off")

    monkeypatch.setattr(reactions, "_should_react", _boom)
    await reactions.maybe_react("s1", "req1", "thank you so much!")

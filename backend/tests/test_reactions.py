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
    allowed = {reactions.THUMBS_UP, reactions.HEART, reactions.LAUGH, reactions.WOW, reactions.SAD, reactions.PRAY}
    for text in ["thanks", "haha", "wow", "love it", "please help", "sorry", "random text"]:
        emoji = reactions.pick_emoji(text)
        assert emoji is None or emoji in allowed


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

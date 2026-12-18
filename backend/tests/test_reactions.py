import pytest
from conftest import FakeRedis

from app import reactions, session_store
from app.config import settings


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


@pytest.mark.asyncio
async def test_maybe_react_noop_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "crm_reactions_url", "")
    monkeypatch.setattr(settings, "crm_reactions_api_key", "")
    # Would raise if it tried an HTTP call with no URL configured.
    await reactions.maybe_react("s1", "req1", "thank you!")

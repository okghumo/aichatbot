"""Bucky -> CRM: put an emoji reaction on a customer's WhatsApp message.

Contract: the CRM team's bucky-reactions-api.md — POST {crm_reactions_url} with header
x-bucky-api-key, body {"message_id": <the request_id the CRM sent us for that message>,
"emoji": <one emoji or null>}. A reaction is a nice touch, never essential: every failure
(network, redis down, non-200) is logged and swallowed here, never raised — it must never
delay or block the reply to the customer. ponytail: no retry on 429/502 (the doc allows one),
add if the CRM reports reactions going missing.
"""
import logging
import re

import httpx

from app import session_store
from app.config import settings
from app.session_store import mask_session_id

logger = logging.getLogger(__name__)

# A small, deliberately curated allowlist — picking only from this fixed list, instead of trying
# to blacklist "vulgar" out of the thousands of emojis that exist, is what keeps every reaction
# appropriate by construction. The first six are WhatsApp's own long-press quick-reaction set, so
# every WhatsApp user already recognizes them. The rest are deliberate, vetted additions, each for
# a specific moment WhatsApp's default six don't cover well: CONFIRMED (✅, booking confirmations —
# checkmarks are flagged as universally safe for business use), SMILE (😊, casual small talk/
# greetings — warm without being an emotional statement), SPARKLE (✨, a standout/magical moment —
# more distinctive than plain WOW), STRONG (💪, encouragement before something nerve-wracking —
# specific to an adventure-activity business, supportive rather than generic).
THUMBS_UP, HEART, LAUGH, WOW, SAD, PRAY, CONFIRMED, SMILE, SPARKLE, STRONG = \
    "👍", "❤️", "😂", "😮", "😢", "🙏", "✅", "😊", "✨", "💪"

# Checked FIRST and wins over every other match (see pick_emoji): a customer telling us
# something went wrong for them — even while using "lol"/"haha" as a verbal tic, which people
# do — must never get a laughing or thumbs-up reaction back. SAD is the only non-neutral
# reaction we send for this; everything else about the message is ignored once this matches.
#
# Deliberately NOT in this list: "sorry", "problem", "issue", "wrong", "mistake" — words people
# use just as politeness or in a neutral question ("sorry, quick question", "is there an issue
# with UPI?"), not to report something bad happening to them. Only concrete incident/complaint
# words are here, so this only fires when something actually went wrong.
#
# Also deliberately NOT here: "wallet" alone (routine payment questions — "cash or wallet
# payment?" — would wrongly match; "lost"/"stolen"/"robbed" below already catch an actual
# stolen-wallet message), "sick"/"worst" alone (both are common positive slang — "that view is
# sick", "worst case averted" — and would wrongly match), "stuck" alone (ambiguous — "stuck
# between two great options" is positive; "stranded" below is the unambiguous version of this).
_NEGATIVE_RE = re.compile(
    r"\b(sad|unfortunate(?:ly)?|bad news|cancell?ed|cancel(?:ling|lation)?|disappoint(?:ed|ing)|refund|"
    r"lost|stolen|robbed|scam(?:med)?|cheated|terrible|horrible|awful|ruin(?:ed)?|"
    r"hurt|injur(?:ed|y)|accident|hospital|died|passed away|unwell|broken|"
    r"stranded|missed (?:my |the )?(?:flight|bus|train|connection)|delay(?:ed)?|"
    r"complain(?:t|ing)?|unacceptable|angry|frustrat(?:ed|ing)|emergency|scared|afraid|"
    r"worried|damaged|not (?:great|good|happy|okay|ok))\b",
    re.I,
)

# Everything else: checked only once _NEGATIVE_RE has had first refusal. LAUGH is last and
# least trusted — "haha"/"lol" are the words most often used sarcastically or as filler in an
# otherwise bad-news message, which is exactly the case _NEGATIVE_RE exists to catch first.
#
# "please" is deliberately NOT a PRAY trigger (only "pray"/"hope"/"fingers crossed"/"bless" are):
# "please" is just everyday politeness in requests ("please book it", "please confirm") far more
# often than genuine hoping/pleading, and it used to swamp almost every other reaction with 🙏.
_KEYWORDS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(wow|omg|no way|really\??|shock(?:ed|ing)?|unbelievable|seriously)\b", re.I), WOW),
    # Checked before HEART: "nervous but excited" / "first time doing this" should read as
    # encouragement (💪), not get swallowed by HEART just because "excited" is also in there.
    (re.compile(r"\b(nervous|first time|let.s do this|can.t wait to try)\b", re.I), STRONG),
    (re.compile(r"\b(love|loved|amazing|wonderful|excited|best|awesome|fantastic|beautiful)\b", re.I), HEART),
    # Deliberately non-overlapping with HEART's words above, so it isn't shadowed by ordering.
    (re.compile(r"\b(magical|unforgettable|dream come true|trip of a lifetime|incredible experience)\b", re.I), SPARKLE),
    (re.compile(r"\b(pray|hope|fingers crossed|bless)\b", re.I), PRAY),
    (re.compile(r"\b(confirmed|booked|all set|sorted|finalized|locked in)\b", re.I), CONFIRMED),
    (re.compile(r"\b(thanks?|thank you|ty|okay?|great|perfect|sure|got it|sounds good|cool|done)\b", re.I), THUMBS_UP),
    # Casual small talk/greetings — checked late since it's low-signal and easily outranked by
    # anything more specific said in the same message.
    (re.compile(r"\b(hi|hello|hey|good morning|good afternoon|good evening|how are you)\b", re.I), SMILE),
    (re.compile(r"\b(haha+|hehe+|lol+|lmao|rofl|hilarious|funny)\b", re.I), LAUGH),
]


def pick_emoji(customer_text: str) -> str | None:
    """An emoji that matches what the customer actually said, or None if nothing clearly does.
    Never guess: a reaction unrelated to the message is worse than no reaction at all, and a
    happy/laughing reaction to bad news is worse than either — so bad news always wins."""
    if _NEGATIVE_RE.search(customer_text):
        return SAD
    for pattern, emoji in _KEYWORDS:
        if pattern.search(customer_text):
            return emoji
    return None


_CYCLE = 3  # of every 3 consecutive customer messages, react to the 1st and 3rd, skip the 2nd


async def _should_react(session_id: str) -> bool:
    """True on the 1st and 3rd message of every 3-message cycle. No Redis = feature off: a
    missed reaction is never worth adding a hard dependency for.

    Uses INCR, not get-then-set: get-then-set is two round trips, so two customer messages
    arriving close together (a common WhatsApp pattern — people send several short texts in a
    burst) can both read the same starting count before either writes back, undercounting and
    desyncing the 1st/3rd cadence. INCR does the read-and-write as one atomic server-side step."""
    client = session_store.redis_client
    if not client:
        return False
    key = f"reactions:n:{session_id}"
    try:
        n = await client.incr(key)
        await client.expire(key, settings.session_ttl_seconds)
    except Exception:  # pylint: disable=broad-except
        logger.exception("Reaction cadence check failed for %s", mask_session_id(session_id))
        return False
    return n % _CYCLE != 2


async def maybe_react(session_id: str, request_id: str | None, customer_text: str) -> None:
    """Fire-and-forget: react to the customer's message if it's this session's turn in the
    cadence and the message has a clear-enough tone to react to. Never raises."""
    if not settings.reactions_enabled:   # kill switch — checked first, before any other work
        return
    if not (settings.crm_reactions_url and settings.crm_reactions_api_key and request_id and customer_text):
        return
    emoji = pick_emoji(customer_text)
    if not emoji or not await _should_react(session_id):
        return
    masked = mask_session_id(session_id)
    logger.info("Reacting with %s to message %s (session %s)", emoji, request_id, masked)
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.post(
                settings.crm_reactions_url,
                json={"message_id": request_id, "emoji": emoji},
                headers={"x-bucky-api-key": settings.crm_reactions_api_key},
            )
        if resp.status_code == 200:
            logger.info("CRM reaction sent: emoji=%s message=%s session=%s", emoji, request_id, masked)
        else:
            logger.warning("CRM reaction failed: %s %s (message=%s session=%s)",
                            resp.status_code, resp.text[:200], request_id, masked)
    except Exception:  # pylint: disable=broad-except
        logger.exception("CRM reaction call failed for session %s", masked)


def demo() -> None:
    assert pick_emoji("ok thank you so much!") == THUMBS_UP
    assert pick_emoji("omg that's amazing, I love it!") in (WOW, HEART)
    assert pick_emoji("haha nice one") == LAUGH
    assert pick_emoji("sorry, please cancel my booking") in (SAD, PRAY)
    assert pick_emoji("what time does it open") is None  # no clear tone -> no reaction
    print("reactions.demo: ok")


if __name__ == "__main__":
    demo()

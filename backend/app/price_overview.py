"""Fixed WhatsApp price-and-details message (data/price_overview.md), sent word for word, no LLM call.

Used when a WhatsApp customer asks for the whole price list or "everything you offer". Edit the markdown
file to change it (restart to reload). A question about ONE activity ("bungee price?") is not matched and
goes to the model as usual. Prices in the file are typed by hand: update them when the catalog changes.
"""
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app import offer_store
from app.config import settings

logger = logging.getLogger(__name__)

MAX_ASK_CHARS = 300   # a long message is almost always a specific question

# Matched on the text with whitespace collapsed to single spaces, so the patterns need no \s+ (linear time).
_STRONG = re.compile(
    r"\b(?:price|prices|rate|rates|pricing|cost|package|packages) (?:list|chart|card|range|ranges|details)\b|"
    r"\b(?:rate|price) (?:card|list|chart)\b|"
    r"\ball (?:the )?(?:prices|rates|activities|packages|options|things|details)\b|"
    r"\b(?:prices|rates|details) (?:of|for) (?:all|everything)\b|"
    r"\b(?:everything|all) (?:you|that you|u) (?:offer|have|provide)\b|"
    r"\bwhat (?:all )?(?:activities|things) (?:do )?(?:you|u) (?:offer|have|provide)\b|"
    r"\b(?:sab|sabhi|saare|sare) [a-z ]{0,20}(?:price|prices|rate|rates|activities)\b|"
    r"\bfull (?:price|details)\b|\bcomplete (?:price|details)\b",
    re.IGNORECASE,
)
# A general ask: a price/options word with no single activity named (or two or more named), and no specifics
# (a height or distance, a named jump, a date, a head-count). "bungee prices?" or "price of 111m"
# stay with the model, which answers for that one activity.
_ASK = re.compile(
    r"\b(?:price|prices|pricing|rate|rates|cost|costs|charges|fees|kimat|kimmat|bhav|bhaav|daam|kitna|kitne|options|activities|"
    r"details|detail|offers|list|info|information)\b",
    re.IGNORECASE,
)
_SPECIFIC = re.compile(
    r"\b\d+ ?(?:m|km|meter|metre|meters|metres)\b|thrill factory|splash|jumpin|himalayan|ganga|drone|freestyle|"
    r"\bdate\b|today|tomorrow|weekend|\bpeople\b|\bpersons\b|\bfor \d|\b\d+ (?:of us|persons?|people|log)\b",
    re.IGNORECASE,
)
_ACTIVITIES = (
    re.compile(r"bung|jump", re.IGNORECASE), re.compile(r"raft", re.IGNORECASE), re.compile(r"paraglid", re.IGNORECASE),
    re.compile(r"zipline|flying fox", re.IGNORECASE), re.compile(r"camp", re.IGNORECASE),
    re.compile(r"balloon", re.IGNORECASE), re.compile(r"paramotor", re.IGNORECASE), re.compile(r"swing", re.IGNORECASE),
)
MAX_USER_MESSAGES = 3   # only early in a chat: later "what's the price?" is a booking-stage question
SENT_MARKER = "Welcome to Bucketlistt!"   # first line of the message: never send it twice in one chat


def wants_price_overview(text: str) -> bool:
    """True only for a fully generic ask with no activity named at all (e.g. "send me the price list").
    Naming even one activity, or several ("bungee or rafting... price"), sends it to the model instead,
    which walks through each named activity's own prices before asking date + group size."""
    text = " ".join(text.split())
    if not text or len(text) > MAX_ASK_CHARS:
        return False
    if any(r.search(text) for r in _ACTIVITIES):
        return False
    if _STRONG.search(text):
        return True
    if not _ASK.search(text) or _SPECIFIC.search(text):
        return False
    return True


def should_send_overview(user_texts: list[str], assistant_texts: list[str]) -> bool:
    """Latest user message is a general price/options ask, early in the chat, and the message was not sent yet."""
    return (bool(user_texts) and len(user_texts) <= MAX_USER_MESSAGES and wants_price_overview(user_texts[-1])
            and not any(SENT_MARKER in t for t in assistant_texts))


def _data_dir() -> Path:
    return Path(settings.system_prompt_file).parent


def _active_offers(today: date) -> list[dict]:
    """Offers in data/offers.json whose `expires` (YYYY-MM-DD, inclusive) is not past. Bad/missing file -> none."""
    try:
        offers = json.loads((_data_dir() / "offers.json").read_text(encoding="utf-8"))
        return [o for o in offers if date.fromisoformat(o["expires"]) >= today and o["text"].strip()]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _offer_text(today: date) -> str:
    """data/offer-template.json filled with the live offers, or "" when none is live (or the template is broken)."""
    offers = _active_offers(today)
    if not offers:
        return ""
    try:
        template = json.loads((_data_dir() / "offer-template.json").read_text(encoding="utf-8"))["template"]
        expires = min(date.fromisoformat(o["expires"]) for o in offers).strftime("%d %b %Y")
        return template.format(offers="\n\n".join(o["text"].strip() for o in offers), expires=expires).strip()
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Offer template unusable: falling back to the standard price message")
        return ""


def offer_prompt() -> str:
    """System-prompt section making the model quote live-offer prices for single-activity questions too."""
    offers = _active_offers(datetime.now(ZoneInfo("Asia/Kolkata")).date())
    if not offers:
        return ""
    end = min(date.fromisoformat(o["expires"]) for o in offers).strftime("%d %b %Y")
    return ("## Live offer (a combo running on top of the normal price)\n"
            "A limited-time combo offer is running on the activities listed below. Do NOT mention it by default, "
            "not even after quoting that activity's normal price. Only bring it up when the customer's own message "
            "explicitly asks for an offer, combo, deal or discount (or a direct follow-up to one), by name. In that "
            "case answer in two parts: (1) first give that activity's own price from the live catalog, plainly; "
            "(2) then, as a separate short paragraph, say we are currently running a combo on it and give the offer "
            "price and what is free (rafting, video, transport) exactly as listed below. Present it as a nice extra "
            "they can pick, not as the only option, and do not push it further if they decline. If the catalog "
            "cannot be checked, give the offer line alone. Activities not listed here have no offer: quote only "
            "their normal price, and never bring up a combo for them.\n"
            f"**Offers after {end}:** if the customer asks about an offer, discount or price for dates after {end}, "
            "or about a later month's offer (e.g. 'January offer?'), never refuse and never invent one. Reply in "
            f"their language, in very polite words and at most two short sentences: we have a fixed offer until {end}, "
            "and after that we can try to make a special offer for them if possible; you will check with the team and "
            "let them know. Say this in the first person, one time. Then call request_human_handoff with reason "
            "discount_request in the same turn. This is the one case where you may say you will check with the team.\n\n"
            + "\n\n".join(o["text"].strip() for o in offers))


def tagged_offer_hint(search_text: str) -> str:
    """For a search_activities_by_destination_and_tag tool call: any RUNNING, CRM-pushed offer
    (app/offer_store.py) whose tags appear as whole words in `search_text` (the tool's own
    arguments plus its result — whatever is actually being asked about/shown) is surfaced here as
    a separate, clearly optional hint. Never mixed into the price list itself: the model's existing
    "every option before any combo" manners (knowledge_base.md) decide what to do with it, same as
    the file-based offer_prompt() above. "" if nothing matches (the common case)."""
    words = set(re.sub(r"[^a-z0-9]+", " ", search_text.lower()).split())
    try:
        matches = [o for o in offer_store.list_offers(status="running") if words & set(o["tags"])]
    except Exception:  # pylint: disable=broad-except  # unreachable offers table: no hint, never break the tool call
        logger.exception("Could not check for tagged offers")
        return ""
    if not matches:
        return ""
    lines = "\n\n".join(
        f"{o['name']}: {o['body']}" + (f" ({o['price_text']})" if o["price_text"] else "")
        for o in matches)
    return (
        "OPTIONAL related offer(s) exist for this activity (do NOT lead with these: show every "
        "individual option and its own price first, per the rules above). Only after that, you may "
        "mention ONE of these once, framed as an optional add-on the customer can take or leave, "
        "never as a replacement for the plain activity:\n\n" + lines)


def price_overview_text() -> str:
    """The live-offer message while an offer is unexpired (IST), else the standard one; "" if the file is missing.
    Read on every call (tiny files) so an offer ends at midnight with no restart or cron job."""
    offer = _offer_text(datetime.now(ZoneInfo("Asia/Kolkata")).date())
    if offer:
        return offer
    path = _data_dir() / "price_overview.md"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("Price overview file missing (%s): the fixed price message is disabled", path)
        return ""

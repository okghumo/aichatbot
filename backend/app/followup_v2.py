"""POST /api/v2/followup/v2: a shorter, more personal variant of POST /api/v2/followup.

Same business rules as the original endpoint (schedule, opt-out/booked/handoff checks, the
WhatsApp 24h template window) - this module imports and reuses them from app.followup rather
than duplicating them. The only difference is the message itself:
- At most two short sentences.
- Opens with the customer's first name if one is known - either passed in by the CRM
  (`customer_name`, e.g. from the WhatsApp contact's saved name) or given by the customer
  themselves earlier in the chat. Never guessed, invented, or taken from someone else
  mentioned in the chat (a friend, a family member).
- If no name is known anywhere, introduces itself once as the WhatsApp persona
  (`settings.whatsapp_persona_name`) from bucketlistt - the one case where it is allowed to
  introduce itself unprompted, since a follow-up may be the first message in a while.
- Asks whether they've decided, naming the specific activity/detail already discussed if the
  chat makes it clear (e.g. "the river rafting for 2"), else asks generally.
Contract: CHAT_API.md section 12.9c.
"""
import logging
import re
import unicodedata

import litellm
from fastapi import APIRouter, Request
from pydantic import Field

from app.cache_limiter import _enforce_cache_limits
from app.config import settings
from app.crm_chat import _require_key
from app.emoji_limit import strip_emojis
from app.followup import (
    FollowupRequest,
    FollowupResponse,
    WINDOW_SAFE_MINUTES,
    _known_details,
    _normalise,
    _recent,
    _skip,
    _stop_reason,
    schedule,
)
from app.llm import MAX_OUTPUT_TOKENS, build_messages
from app.region import region_from_messages, region_prompt, split_region_tag
from app.session_store import mask_session_id, save_region

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_SENTENCES = 2

# A first name: letters or combining marks (any script, so Devanagari/Gujarati vowel signs count
# too - unicodedata category L*/M*), optionally joined by a hyphen or apostrophe - "Anne-Marie",
# "O'Brien", "रोहित". No digits, no other punctuation.
_NAME_BLOCKLIST = {"unknown", "na", "customer", "guest", "test", "none", "user", "sir", "maam", "madam"}


def _is_name_word(word: str) -> bool:
    return bool(word) and all(unicodedata.category(c)[0] in ("L", "M") for c in word)


def _is_name_token(token: str) -> bool:
    return all(_is_name_word(part) for part in re.split(r"['\u2019-]", token))


def _clean_name(raw: str | None) -> str | None:
    """A plausible first name from CRM-supplied text, else None.

    Only validates what was explicitly given, never guesses one - a malformed or missing value
    just falls back to the no-name case rather than failing the request. Takes the first word
    only: a CRM contact name like "Rohit Sharma (Work)" becomes "Rohit".
    """
    if not raw or not raw.strip():
        return None
    # NFKC first: folds Unicode-confusable lookalikes (e.g. fullwidth "ｕnknown") onto their plain
    # equivalents before the blocklist check, so a placeholder can't dodge it via a different encoding.
    first = unicodedata.normalize("NFKC", raw.strip()).split()[0].strip("'\u2019-")
    if len(first) < 2 or len(first) > 30 or first.lower() in _NAME_BLOCKLIST or not _is_name_token(first):
        return None
    return first


_SENTENCE_SPLIT = re.compile(r"[.!?]+(?:\s|$)")


def _sentence_count(text: str) -> int:
    return len([s for s in _SENTENCE_SPLIT.split(text.strip()) if s.strip()])


class FollowupV2Request(FollowupRequest):
    customer_name: str | None = Field(
        default=None, max_length=60,
        description="First name, if the CRM already knows it (e.g. the WhatsApp contact's saved "
                    "name). Optional - if omitted, the model may still use a name the customer gave "
                    "themselves earlier in the chat; never guessed either way.")


_NAME_KNOWN_RULE = (
    '- Their first name is {name}. Open with a short, warm greeting using it, e.g. "Hi {name}, how '
    'are you?" - part of the first sentence, not a separate line. Exception: if the customer\'s OWN '
    "messages in this chat clearly give a different name for themselves, use that one instead - it "
    "is more reliable than a name supplied separately.")
_NAME_UNKNOWN_RULE = (
    "- Their name is not known. If the customer gave their OWN first name anywhere in this chat "
    "(never a friend's, family member's, or anyone else's name they mentioned), use it the same way "
    "as above.\n"
    "- Otherwise: if you can see you already introduced yourself as \"{persona}\" earlier in this "
    "chat, do NOT introduce yourself again - just continue naturally, no name needed.\n"
    "- If you have not introduced yourself yet in this chat, do it once, briefly, as \"{persona} "
    "from the bucketlistt team\" (never just \"from bucketlistt\" - that is not how you introduce "
    "yourself) - but phrase it naturally in your own words, never the same sentence every time. For "
    "example (vary which one, do not always pick the first): \"Hi, I'm {persona} from the "
    "bucketlistt team.\", \"This is {persona} from the bucketlistt team.\", \"Hey, {persona} here "
    "from the bucketlistt team, just checking in.\", \"Hi there, {persona} from the bucketlistt "
    "team.\"\n"
    "- Never invent or guess a name for the customer.")

_ASK_RULE = (
    "- The rest of the message: follow up on the topic of the customer's LAST message (shown below), "
    "not an older one in the chat. If that message asked about something (an activity, a place, a price, "
    "a date), offer to help with that exact thing, e.g. for a bungee question: \"we have a wide range of "
    "bungee options, would you like to know the details?\" Ask ONE short question, only about that topic. "
    "If the last message did not ask about anything specific, gently ask whether they have decided on "
    "the activity they were looking at.")
_LAST_ATTEMPT_RULE = (
    "- This is the LAST follow-up in the sequence. Do NOT ask a question here. The rest of the "
    "message: a short, gracious close - it's completely fine if they're still deciding, and they're "
    "welcome to message any time.")

FOLLOWUP_V2_PROMPT = (
    "## Short personalized follow-up (OVERRIDES any instruction above not to follow up, and the rule "
    "against introducing yourself unprompted, ONLY for the no-name case below)\n"
    "Write a SHORT WhatsApp follow-up from you to this customer, continuing this chat. At most TWO "
    "short sentences in total - never more, never a list.\n"
    "{name_rule}\n"
    "- The customer's LAST message in this chat was: \"{last}\"\n"
    "{ask_rule}\n"
    "- First read the whole chat. NEVER ask for anything the customer has already told you (activity, "
    "height or route, date, number of people, pickup, or anything else), not even reworded. {known}\n"
    "- Be warm and polite. Never pressure, guilt or chase: no urgency or scarcity, no \"you didn't "
    "reply\", \"reminder\" or \"just checking in\", no upselling.\n"
    "- Never invent feelings, plans or facts about them, and never say you or a teammate will call them.\n"
    "- In the customer's language and spelling, the way the team texts. Address them respectfully "
    "('aap' or the same in their language).\n"
    "- NO emoji at all, and no dashes used as punctuation.\n"
    "- Never quote or invent a price, availability, discount or offer. Do not repeat an earlier message "
    "of yours word for word. Do not mention how long it has been, timers, or that this is automated.\n"
    "- Output only the message text, nothing else."
)


@router.post("/api/v2/followup/v2", response_model=FollowupResponse)
async def followup_v2(request: FollowupV2Request, http_request: Request) -> FollowupResponse:
    _require_key(http_request)
    sched = schedule()
    total, attempt = len(sched), request.attempt
    if stop := _stop_reason(request):   # first, so the CRM always learns of an opt-out or complaint
        return _skip(attempt, total, *stop)
    if attempt > total:
        return _skip(attempt, total, "sequence_finished")
    if not any(m.role == "user" for m in request.messages):
        return _skip(attempt, total, "no_customer_message")
    if request.messages[-1].role == "user":
        return _skip(attempt, total, "customer_replied")

    result = FollowupResponse(
        send=True, attempt=attempt, total=total,
        template_required=sched[attempt - 1] >= WINDOW_SAFE_MINUTES,
        next_in_minutes=sched[attempt] - sched[attempt - 1] if attempt < total else None,
    )
    name = _clean_name(request.customer_name)
    name_rule = (_NAME_KNOWN_RULE.format(name=name) if name
                 else _NAME_UNKNOWN_RULE.format(persona=settings.whatsapp_persona_name))
    ask_rule = _LAST_ATTEMPT_RULE if attempt == total else _ASK_RULE
    repeated: list[str] = []
    too_long = False
    try:
        # The state tag sits on the first message, which the window may cut off: read it from the full chat.
        cleaned, region = region_from_messages(request.messages)
        if region and request.session_id:
            await save_region(request.session_id, region)
        window = _recent(cleaned)
        built = await build_messages(window, request.session_id, channel="whatsapp")
        blocks = built[0]["content"]
        if region and not any(b.get("text", "").endswith(region_prompt(region)) for b in blocks):
            blocks.append({"type": "text", "text": region_prompt(region)})
        known = _known_details(request.messages)
        told = f"They have already given: {', '.join(label for label, _ in known)}." if known else ""
        last = next(split_region_tag(m.content)[0].strip() for m in reversed(request.messages) if m.role == "user")
        blocks.append({"type": "text", "text": FOLLOWUP_V2_PROMPT.format(
            name_rule=name_rule, last=last, ask_rule=ask_rule, known=told)})
        built.append({"role": "user", "content": "(The customer has not replied. Write the short follow-up now.)"})
        for _ in range(2):   # one rewrite if the draft repeats a known detail or runs too long
            response = await litellm.acompletion(
                model=settings.llm_model, messages=_enforce_cache_limits(built),
                max_tokens=MAX_OUTPUT_TOKENS,   # the model's hidden reasoning counts too: 200 cut replies off
                num_retries=2, timeout=30)
            if getattr(response.choices[0], "finish_reason", None) == "length":
                result.error = "followup_failed"   # never send half a sentence
                break
            draft = strip_emojis((response.choices[0].message.content or "").strip())
            repeated = [label for label, asks in known if asks.search(_normalise(draft))]
            too_long = _sentence_count(draft) > MAX_SENTENCES
            if not repeated and not too_long:
                result.reply = draft
                break
            note = []
            if repeated:
                note.append(f"already told you: {', '.join(repeated)} - do not ask for that")
            if too_long:
                note.append(f"too long - at most {MAX_SENTENCES} short sentences in total")
            built += [{"role": "assistant", "content": draft},
                      {"role": "user", "content": f"(Rewrite it. {'; '.join(note)}.)"}]
        else:
            result.error = "repeated_question" if repeated else "too_long"
    except Exception:  # pylint: disable=broad-except
        logger.exception("Follow-up v2 %d failed for session %s",
                         attempt, mask_session_id(request.session_id))
        result.error = "followup_failed"
    if not result.reply:
        result.send = False
        result.error = result.error or "empty_reply"
    return result

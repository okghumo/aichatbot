"""POST /api/v2/followup: the text of a nudge for a WhatsApp chat where the customer went quiet.

The CRM owns the clock and the sending (it knows the 24-hour window, who has taken a chat over, and
whether the customer replied). It calls this when a timer fires: send the chat so far and which follow-up
it is (1 = first). The answer says whether to send, the text, and how long to wait for the next one.
Schedule: FOLLOWUP_SCHEDULE_MINUTES (default 15 and 360 minutes of silence after the bot's last
message). A follow-up due 23 hours or more after that message is outside WhatsApp's free-text window, so
`template_required` is true and the CRM must send an approved template.
Contract: CHAT_API.md section 12.9a.
"""
import logging
import re

import litellm
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.cache_limiter import _enforce_cache_limits
from app.config import settings
from app.crm_chat import _require_key
from app.emoji_limit import strip_emojis
from app.handoff import detect_handoff
from app.llm import MAX_OUTPUT_TOKENS, build_messages
from app.region import region_from_messages, region_prompt, split_region_tag
from app.schemas import ChatMessage
from app.session_store import mask_session_id, save_region

logger = logging.getLogger(__name__)
router = APIRouter()

WINDOW_SAFE_MINUTES = 23 * 60   # past this, free text may fall outside WhatsApp's 24 h window

CONTEXT_MESSAGES = 30           # how much of the chat the model sees; the stop checks read everything sent
# A customer with one of these anywhere in the chat is never nudged; other handoff reasons only count
# when they are in the customer's latest message.
_SERIOUS_HANDOFF = {"complaint", "payment_issue", "customer_requested_human"}

# All of these match _normalise()d text: lower case, no punctuation or apostrophes, single spaces.
# ponytail: phrase lists in Roman script only; the CRM's own opted_out / booked flags are the reliable signal.
_OPT_OUT = re.compile(
    r"\bunsubscribe\b|\bleave me alone\b|\bremove my number\b|"
    r"\bstop (?:messaging|msging|texting|contacting|disturbing|spamming|the (?:messages|msgs)|"
    r"sending (?:me|these|this|messages|msgs|texts))\b|"
    r"\b(?:dont|do not|never) (?:message|msg|text|contact|disturb|ping)(?: (?:me|us|again|anymore)\b|$)|"
    r"\bnot interested\b(?! in\b)|\bnot interested in (?:this|it|anything|booking)\b|"
    r"\b(?:message|messages|msg|msgs) (?:mat|nako)\b|\bmat (?:message|msg) (?:karo|kro|karna)\b|"
    r"\b(?:message|messages|msg|msgs) (?:na (?:karo|karso|karsho|karta)|bandh? (?:karo|karu|kar do))\b|"
    r"\b(?:disturb|pareshan) mat\b")
# The whole message, wherever it is in the chat.
_OPT_OUT_WHOLE = re.compile(
    r"^(?:(?:please|pls|plz|ok|okay|no) )*(?:stop(?: it| this)?|band (?:karo|kar do)|mat (?:bhejo|bhejna))"
    r"(?: (?:please|pls|plz|now|bhai|sir|maam))*$")
# A soft "no": only counts as the latest message ("no thanks" to an add-on earlier is not an opt-out).
_SOFT_NO = re.compile(
    r"^(?:(?:ok|okay|no) )*(?:no thanks|no thank you|no need|not needed|(?:kuch )?nahi chahiye|"
    r"interest nahi(?: hai)?|nako|nathi joitu)(?: (?:thanks|thank you|bhai|sir|maam))*$")
_BOOKED = re.compile(
    r"\b(?:(?:i|we|ive|weve) (?:have )?(?:already |just )?(?:booked|paid)|already booked|(?:booked|paid) it|"
    r"(?:payment|booking) (?:is )?(?:done|completed?|confirmed|ho ga?ya|ho gayi|kar (?:diya|di))|"
    r"book (?:kar (?:liya|diya)|ho ga?ya|ho gayi))\b|^(?:done )?booked$")
_HYPOTHETICAL = re.compile(r"\b(?:if|once|after|when|how|before|agar|kaise|jab)\b")

# Details the customer may already have given, so a follow-up never asks for them again:
# (what to call it, customer gave it, a message asks for it, a bare number answering that question counts).
# Matched on _normalise()d text.
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]{0,6}"
_DETAILS = (
    ("number of people",
     re.compile(r"\b\d{1,2} (?:people|persons?|pax|log|logo|loko|jan|jana|members|friends|adults|of us)\b|"
                r"\b(?:we are|hum) \d{1,2}\b|\b(?:solo|alone|just me|only me|akela|akeli|couple)\b"),
     re.compile(r"\bhow many (?:people|persons?|of you|are|will)\b|\bnumber of (?:people|persons)\b|"
                r"\b(?:kitne|ketla|kiti) (?:log|logo|loko|jan|jana|lok|person|people)\b"),
     True),
    ("date",
     re.compile(r"\b(?:today|tomorrow|tonight|aaj|kal|parso|weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
                r"next (?:week|month))\b|\b\d{1,2}(?:st|nd|rd|th)\b|\b\d{1,2} (?:tarikh|ko)\b|"
                rf"\b\d{{1,2}} {_MONTH}\b|\b{_MONTH} \d{{1,2}}\b"),
     re.compile(r"\b(?:which|what) (?:date|day)\b|\bwhen (?:are|r|do|would|will)\b|\b(?:kab|kyare|kevha|kadhi)\b|"
                r"\b(?:konsi|kaunsi|kis|konti|kai) (?:date|tarikh|din)\b|\bdate (?:bata|share|kya|kai|konti)|"
                r"\bshare (?:your|the|a) date\b"),
     False),
    ("activity",
     re.compile(r"\b(?:bungee|bungy|bunji|rafting|swing|zipline|zip line|paragliding|camping|paramotoring)\b"),
     re.compile(r"\b(?:which|what|konsi|kaunsi|konti|kai) activity\b|\bbungee (?:or|ya|ke) rafting\b"),
     False),
    ("jump height",
     re.compile(r"\b\d{2,3} ?(?:m|mtr|meters?|metres?)\b"),
     re.compile(r"\b(?:which|what|konsi|kaunsi|kitni|konti) (?:height|unchai)\b|\b\d{2,3} ?m (?:or|ya|ke) \d"),
     True),
)
_NUMBER = re.compile(r"\b(?:\d{1,3}|one|two|three|four|five|ek|teen|char|paanch)\b")
_EITHER = re.compile(r"\b(?:or|ya|ke)\b")    # "bungee or rafting" is not a choice yet

_FIRST_GUIDE = (
    "This is the first follow-up, shortly after they went quiet. Ask the ONE most useful thing that is "
    "still unknown, as a simple direct question. If nothing is unknown, ask gently whether they would "
    "like to go ahead or have any doubt.")
_MIDDLE_GUIDE = (
    "Several hours of silence. Offer one small, genuine piece of help that moves their plan forward. It "
    "must feel like a favour, not a reminder.")
_LAST_GUIDE = (
    "This is the last message. A short, gracious close: it is completely fine if they are still deciding, "
    "and they are welcome to message any time. No question, no pressure.")

FOLLOWUP_PROMPT = (
    "## Follow-up message: the customer has gone quiet (OVERRIDES any instruction above not to follow up)\n"
    "Write ONE short WhatsApp follow-up from you to this customer, continuing this chat. "
    "{guide}\n"
    "- First read the whole chat. NEVER ask for anything the customer has already told you (activity, "
    "height or route, date, number of people, pickup, name or anything else), not even reworded or as a "
    "confirmation. {known}\n"
    "- Be very polite and warm, and make it easy to reply later or say no. Never pressure, guilt or "
    "chase: no urgency or scarcity ('hurry', 'last slots', 'book now'), no 'you didn't reply', 'still "
    "waiting', 'reminder' or 'just checking in', no upselling.\n"
    "- Never invent feelings, plans or facts about them.\n"
    "- If they said they will think, ask someone or tell you later, or they sounded worried or unhappy: "
    "only a gentle line that leaves the door open, with no question.\n"
    "- At most one easy question. Never say you or a teammate will call or message them.\n"
    "- ONE line, ideally under 80 characters, never over 150. In the customer's language and spelling, "
    "the way the team texts.\n"
    "- Address them respectfully ('aap' or the same in their language). Use 'sir' or 'ma'am' only if this "
    "chat already used it for them; never guess.\n"
    "- Use their first name once, naturally, ONLY if they gave it themselves anywhere in this chat. If "
    "their name is not in the chat, do not use any name, placeholder, or ask for it.\n"
    "- NO emoji at all, and no dashes used as punctuation.\n"
    "- Never quote or invent a price, availability, discount or offer. Do not repeat an earlier message of "
    "yours word for word. Do not mention how long it has been, timers, or that this is automated.\n"
    "- Output only the message text."
)


class FollowupRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=200)
    session_id: str | None = Field(default=None, max_length=128)
    attempt: int = Field(ge=1, le=20, description="1 = first follow-up")
    opted_out: bool = False       # the CRM's own record of an opt-out
    booked: bool = False          # a booking or payment exists for this customer
    human_handoff: bool = False   # a person owns this chat, or Bucky's reply returned handoff: true


class FollowupResponse(BaseModel):
    send: bool
    reply: str = ""
    attempt: int
    total: int
    template_required: bool = False
    next_in_minutes: int | None = None   # wait this long, then ask for the next follow-up (None = last)
    # opted_out | booked | needs_human | sequence_finished | no_customer_message | customer_replied
    skip_reason: str | None = None
    handoff_reason: str | None = None    # set with needs_human when the customer's own words triggered it
    error: str | None = None


def schedule() -> list[int]:
    return [int(x) for x in settings.followup_schedule_minutes.split(",") if x.strip().isdigit()]


def _normalise(text: str) -> str:
    text = split_region_tag(text)[0].lower().replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def _stop_reason(request: FollowupRequest) -> tuple[str, str | None] | None:
    """(skip_reason, handoff_reason) if this chat must not be nudged, from the CRM's flags or any
    customer message sent, not just the latest one."""
    raw = [m.content for m in request.messages if m.role == "user"]
    texts = [_normalise(t) for t in raw]
    if (request.opted_out or any(_OPT_OUT.search(t) or _OPT_OUT_WHOLE.search(t) for t in texts)
            or (texts and _SOFT_NO.search(texts[-1]))):
        return "opted_out", None
    if request.booked or any(
            "?" not in r and _BOOKED.search(t) and not _HYPOTHETICAL.search(t) for r, t in zip(raw, texts)):
        return "booked", None
    if request.human_handoff:
        return "needs_human", None
    for i, text in enumerate(raw):
        reason = detect_handoff(text)
        if reason and (reason in _SERIOUS_HANDOFF or i == len(raw) - 1):
            return "needs_human", reason
    return None


def _recent(messages: list[ChatMessage]) -> list[ChatMessage]:
    """The last CONTEXT_MESSAGES messages, starting at a customer message where possible."""
    window = messages[-CONTEXT_MESSAGES:]
    first = next((i for i, m in enumerate(window) if m.role == "user"), 0)
    return window[first:]


def _known_details(messages: list[ChatMessage]) -> list[tuple[str, re.Pattern]]:
    """(label, "asks for it" pattern) for each detail the customer has already given, anywhere in the
    messages sent, including those older than the model's window."""
    # ponytail: Roman-script phrase lists for four details; the prompt rule covers everything else.
    known = []
    for label, given, asks, bare_number in _DETAILS:
        previous = ""
        for message in messages:
            text = _normalise(message.content)
            if message.role == "user" and (
                    (given.search(text) and not (label == "activity" and _EITHER.search(text)))
                    or (bare_number and asks.search(previous) and _NUMBER.search(text))):
                known.append((label, asks))
                break
            previous = text if message.role == "assistant" else ""
    return known


def _guide(attempt: int, total: int) -> str:
    if attempt == 1:
        return _FIRST_GUIDE
    return _LAST_GUIDE if attempt == total else _MIDDLE_GUIDE


def _skip(attempt: int, total: int, reason: str, handoff_reason: str | None = None) -> FollowupResponse:
    return FollowupResponse(send=False, attempt=attempt, total=total, skip_reason=reason,
                            handoff_reason=handoff_reason)


@router.post("/api/v2/followup", response_model=FollowupResponse)
async def followup(request: FollowupRequest, http_request: Request) -> FollowupResponse:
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
        blocks.append({"type": "text", "text": FOLLOWUP_PROMPT.format(guide=_guide(attempt, total), known=told)})
        built.append({"role": "user", "content": "(The customer has not replied. Write the follow-up now.)"})
        for _ in range(2):   # one rewrite if the draft asks for something already answered
            response = await litellm.acompletion(
                model=settings.llm_model, messages=_enforce_cache_limits(built),
                max_tokens=MAX_OUTPUT_TOKENS,   # the model's hidden reasoning counts too: 200 cut replies off
                num_retries=2, timeout=30)
            if getattr(response.choices[0], "finish_reason", None) == "length":
                result.error = "followup_failed"   # never send half a sentence
                break
            draft = strip_emojis((response.choices[0].message.content or "").strip())
            repeated = [label for label, asks in known if asks.search(_normalise(draft))]
            if not repeated:
                result.reply = draft
                break
            built += [{"role": "assistant", "content": draft}, {"role": "user", "content": (
                f"(Rewrite it. The customer already told you: {', '.join(repeated)}. Do not ask for that.)")}]
        else:
            result.error = "repeated_question"
    except Exception:  # pylint: disable=broad-except
        logger.exception("Follow-up %d failed for session %s",
                         attempt, mask_session_id(request.session_id))
        result.error = "followup_failed"
    if not result.reply:
        result.send = False
        result.error = result.error or "empty_reply"
    return result

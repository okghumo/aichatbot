"""Human-handoff support for the CRM endpoint (POST /api/v2/chat).

The model signals a handoff by calling HANDOFF_TOOL; detect_handoff() is a
deterministic backstop on the customer's own words, so an obvious "get me a
human" still reaches the CRM if the model forgets to call the tool. Both are
only wired in when a caller passes handoff_state (see app/llm.py) — the web
chat at /api/chat never sees this tool.
"""
import re

HANDOFF_TOOL = "request_human_handoff"

# Customers are pointed here instead of being told a teammate will contact them.
BOOKING_DESK_PHONE = "+91 85118 38237"

# Given ONLY to a customer who asks for a discount because they are Gujarati. The code is in the prompt
# only for such a chat (see asks_gujarati_discount), so the model cannot offer it upfront.
GUJARATI_COUPON = "GUJARATI5"

HANDOFF_REASONS = [
    "customer_requested_human",
    "cannot_answer",
    "complaint",
    "payment_issue",
    "booking_change",
    "discount_request",
    "group_booking",
    "other",
]

HANDOFF_SCHEMA = {
    "type": "function",
    "function": {
        "name": HANDOFF_TOOL,
        "description": (
            "Pass this conversation to a human salesperson. Call it when the customer asks for a "
            "person, you cannot answer, they complain, report a payment problem, want to change "
            "or cancel an existing booking, or ask for an extra discount or a lower price (reason discount_request). After calling it, reply with ONE short, polite sentence "
            "asking them to please call the booking desk on +91 85118 38237 for more details. Never mention a ticket or reference number."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "enum": HANDOFF_REASONS},
            },
            "required": ["reason"],
        },
    },
}

HANDOFF_PROMPT = (
    "## Human handoff\n"
    "Earlier 'assistant' messages may have been written by human staff, not you; do not contradict "
    "or repeat them. When the customer needs a person (see the request_human_handoff tool), call "
    "that tool. There is no lead or ticket system in this chat: wherever the knowledge base says to use "
    "escalate_and_capture_lead or to give a LEAD-XXXXX ticket ID (groups of 5+, custom packages, a failed "
    "booking, a callback), call request_human_handoff instead and never mention or invent a ticket, "
    "reference or LEAD- number, even if earlier messages in the chat contain one.\n"
    "### Contacting the team (OVERRIDES every line that says a teammate or the team will message, contact or call them)\n"
    "Whenever a customer needs a person, never say a teammate, the team or a representative will contact, call or message "
    "them. Instead, in their language and in very polite words, ask them to please call the booking desk on "
    "+91 85118 38237 for more details, e.g. \"For this, could you please call our booking desk on +91 85118 38237? "
    "They will be happy to help you with all the details.\" Write the number exactly like that, once, in the same message. "
    "Still call request_human_handoff as instructed. This does not apply to the photos-and-videos rule below, "
    "nor to the 'Offers after <date>' rule in the Live offer section, which says what to tell the customer itself.\n"
    "### Discount requests\n"
    "When the customer asks or pushes for an extra discount, a special or lower price, a coupon or a "
    "better deal (including 'Gujarati/student/group discount' or 'last price'): never say no, never say "
    "you cannot or do not give discounts, and never invent, offer or promise one (the only exception is a "
    "coupon given to you in a separate Gujarati instruction). Reply in their language "
    "in at most two short sentences: the prices shown are already discounted, and for anything extra they can "
    "please call the booking desk on +91 85118 38237. Then call request_human_handoff with reason discount_request in the "
    "same turn. Only for a real request to pay less: a question about the listed or discounted price is "
    "answered normally, with no handoff.\n"
    "### Groups and custom requests\n"
    "A group of 5 or more people, a corporate or college outing, or a custom package or itinerary is "
    "handled by the team. Reply in their language in one or two short sentences: politely ask them to call "
    "the booking desk on +91 85118 38237 to check the date and the group rate (no ticket, no reference number). Then call "
    "request_human_handoff with reason group_booking in the same turn.\n"
    "### Photos and videos\n"
    "When the customer asks you to send or show photos, pictures, videos, clips or reels: never say you "
    "cannot send them. Reply in their language in one or two short sentences: they can see the pictures and "
    "clips on the activity page, with that page's link as a bare URL (build it only from the destination and "
    "activity slugs in a tool result as https://www.bucketlistt.com/<destination>/<activity>; never guess a "
    "slug, and if you do not have them use https://www.bucketlistt.com). Send only that link: never promise "
    "to send photos or videos later, here or after some time, and never say you, the team or a teammate will "
    "share, send or message them. Then call request_human_handoff with reason other in the same turn. "
    "Do not push slots or booking in that message. Only for a real request to see media: a question like "
    "'is the video included?' is answered normally, with no handoff."
)

GUJARATI_DISCOUNT_PROMPT = (
    "## Gujarati customer discount — this customer asked for a discount because they are Gujarati\n"
    f"Tell them warmly that there is a special discount for Gujarati customers: apply coupon {GUJARATI_COUPON} "
    "at checkout for 5% extra off, on top of the already-discounted prices. One or two short sentences, in "
    "their language. Then call request_human_handoff with reason discount_request in the same turn, so a "
    "teammate can help further. Offer no other discount and never change the 5%. Do not mention this to "
    "anyone who has not asked for it as a Gujarati."
)

_GUJARATI = re.compile(r"\bguj[a-z]*", re.I)
_DISCOUNT_WORD = re.compile(
    r"discount|offer|coupon|concession|rebate|sast[ai]|cheaper|kam\s*kar|special\s+(?:rate|price)", re.I)


def asks_gujarati_discount(user_texts: list[str]) -> bool:
    """True if any single customer message asks for a discount as a Gujarati
    ("Gujarati ke liye special discount"). Not just mentioning Gujarat, and not the (GJ) state tag."""
    return any(_GUJARATI.search(t) and _DISCOUNT_WORD.search(t) for t in user_texts)


# A customer asking WHAT the bot is ("are you a bot / real person?") is not asking for a human.
_IDENTITY_QUESTION = re.compile(
    r"\bare you (?:a |an |the )?(?:real|human|bot|robot|ai|person|machine)\b|"
    r"\b(?:kya )?aap (?:insaan|insan|bot|robot|human|real)\b|\b(?:insaan|bot|robot) (?:ho|hai|hain)\b",
    re.I,
)

_BACKSTOP = [
    ("payment_issue", re.compile(
        r"refund|charged twice|payment (failed|issue|problem)|"
        r"(?:money|amount) (?:(?:got|has been|is|was|been) )?(?:deducted|debited)|"
        r"paise? (kat|cut|deduct)|payment nahi|"
        # Devanagari: Whisper transcribes real Hindi speech in this script, not romanized
        # Hinglish — see HANDOFF_VOICE.md §4.4. Best-effort, same spirit as the Latin patterns
        # above: covers the common phrasing, not every valid spelling/matra variant.
        r"रिफंड|दोबारा\s*चार्ज|पेमेंट\s*(?:फेल|समस्या|इशू)|भुगतान\s*(?:फेल|समस्या)|"
        # कट/कत both show up for "cut" depending on the speaker/transcription — not one typo.
        r"(?:पैसे?|रकम|राशि)\s*(?:कट|कत|कटे|कते|कटा|कता|काट)", re.I)),
    # Narrow on purpose: a bare "terrible" / "worst" shows up in casual lines ("worst case if it rains?").
    ("complaint", re.compile(
        r"complain|shikayat|scam|fraud|dhokha|cheat(?:ed|ing)|disgust|unacceptable|"
        r"(?:worst|terrible|horrible|pathetic|bekar|bakwas) (?:service|experience|company|support|behaviou?r)|"
        r"bahut bura|"
        r"शिकायत|धोखा|स्कैम|ठगी|घटिया|बेकार\s*(?:सेवा|सर्विस|अनुभव)|बहुत\s*बुरा", re.I)),
    # A request to pay less. Not bare "discounted": a question about the listed price is no handoff.
    ("discount_request", re.compile(
        r"\b(?:extra|more|special|additional|further|better|any|koi|kuch|student|group|bulk|gujarati?|"
        r"couple|birthday|early\s*bird)\s+(?:discounts?|offers?|deals?|rates?|price)\b|"
        r"\bdiscounts?\b.{0,25}\b(?:milega|mil\s*sakta|mil\s*jayega|do|dedo|de\s*do|de\s*sakte|chahiye|"
        r"hoga|hai|possible|available|please|plz|pls|dijiye|kijiye|can|cant)\b|^\W*(?:any\s+)?discounts?\W*$|"
        r"\b(?:price|rate|rates|daam|bhav|kimat)\s+(?:thoda\s+|kuch\s+|bit\s+)?(?:kam|less|lower|reduce)\b|"
        r"\b(?:kam|reduce|lower|decrease)\s+(?:kar|karo|kardo|kar\s*do|karna|kijiye|the\s+(?:price|rate)|"
        r"(?:price|rate))\b|\b(?:last|final|best|lowest)\s+(?:price|rate)\b|"
        r"\bbargain|\bnegotiat|\bhaggl|\bcoupons?\b|\bpromo\s*codes?\b|"
        r"(?:कोई|और|ज़्यादा|ज्यादा|खास|एक्स्ट्रा)\s*(?:डिस्काउंट|डिसकाउंट|छूट|ऑफर)|"
        r"(?:डिस्काउंट|डिसकाउंट|छूट)\s*(?:मिल|मिलेगा|मिल\s*सकता|चाहिए|है|दे\s*दो|दीजिए)|"
        r"(?:दाम|कीमत|भाव|रेट)\s*(?:थोड़ा|कुछ|और)?\s*(?:कम|कम\s*करो|कम\s*कर\s*दो)", re.I)),
    # Asking to be SENT or SHOWN media ("share me the photos", "video bhej do"). Not "is the video included?".
    ("other", re.compile(
        r"\b(?:share|send|show|bhej\w*|dikha\w*|dekh\w*|see)\b.{0,25}\b(?:photos?|pics?|pictures?|images?|videos?|clips?|reels?)\b|"
        r"\b(?:photos?|pics?|pictures?|images?|videos?|clips?|reels?)\b.{0,25}\b(?:bhej\w*|dikha\w*|dekh\w*|send|share|show)\b|"
        r"^\W*(?:any |more )?(?:photos?|pics?|pictures?|images?|videos?)\W*$|"
        r"(?:भेज|दिखा|शेयर)\w*.{0,10}(?:फोटो|तस्वीर|फोटोज़|वीडियो|क्लिप)|"
        r"(?:फोटो|तस्वीर|फोटोज़|वीडियो|क्लिप).{0,10}(?:भेज|दिखा|शेयर)\w*", re.I)),
    # A group of 5 or more, or a custom package: the knowledge base sends these to the team (the web
    # bot used the lead tool for it). Needs the number next to a people word, so a bare "8" or "15 jan" never matches.
    ("group_booking", re.compile(
        r"\bgroup (?:of|size)\s*(?:[5-9]|[1-9]\d{1,2})\b|"
        r"\b(?:[5-9]|[1-9]\d{1,2})\s*(?:people|persons?|pax|members|log|loko|friends|adults|guests|travell?ers)\b|"
        r"\bcustom (?:package|itinerary|plan|trip)|\b(?:corporate|college|school|office) (?:trip|outing|group)\b|"
        r"ग्रुप\s*(?:में|का)?\s*(?:[5-9]|[1-9]\d{1,2})|"
        r"(?:[5-9]|[1-9]\d{1,2})\s*(?:लोग|लोगों|सदस्य|दोस्त|मेहमान)|"
        r"कस्टम\s*(?:पैकेज|प्लान)|(?:कॉर्पोरेट|कॉलेज|स्कूल|ऑफिस)\s*(?:ट्रिप|आउटिंग|ग्रुप)",
        re.I)),
    ("customer_requested_human", re.compile(
        r"\b(human|real person|live agent|representative|customer (care|support|service))\b|"
        r"\b(talk|speak|connect me|chat) (to|with) (an? |the |your )?(agent|person|human|someone|team|manager|owner)\b|"
        # Hindi / Hinglish: "team se baat karni hai", "insaan se baat", "manager se baat"
        r"\b(team|insaan|insan|human|manager|owner|agent|kisi|koi)\s+(se|ko)\s+(baat|bol|bat)|"
        r"\bbaat\s+(karni|karna|karwa|kara)\w*\s+(hai\s+)?(team|insaan|kisi|manager|agent)|"
        # a callback request is also a handoff: the bot cannot call
        r"\bcall\s*(me|back)\b|\bcallback\b|\bgive me a call\b|\bmujhe call\b|"
        r"\bcall\s*(kar|karo|karna|karein|dena|kijiye|kariye)\b|\bphone\s*(kar|karo|karna)\b|"
        # Devanagari equivalents — confirmed against real Whisper output, see HANDOFF_VOICE.md §4.4
        r"(?:टीम|इंसान|इन्सान|मैनेजर|एजेंट|किसी)\s*से\s*बात|"
        r"बात\s*(?:करनी|करना)\w*\s*(?:है\s*)?(?:टीम|इंसान|इन्सान|मैनेजर|एजेंट)|"
        r"(?:मुझे\s*)?कॉल\s*(?:करो|करें|कीजिए|कर\s*दो|बैक)|फोन\s*(?:करो|करें)",
        re.I,
    )),
]


# The v2 chat has no ticket system. If the model invents "ticket LEAD-12345" anyway (the web KB
# tells it to), remove the number and its lead-in word so the customer never sees it.
_TICKET_REF = re.compile(
    r"(?:\b(?:ticket|reference|ref)\b(?:[ \t]*(?:number|no\.?|id)\b)?[ \t]*(?:is\b|:|-)?[ \t]*)?"
    r"[*_`#]*\bLEAD-(?:\d+|X+)\b[*_`]*[ \t]*", re.I)


def strip_ticket_numbers(text: str) -> str:
    text = re.sub(r"\(\s*\)", "", _TICKET_REF.sub("", text))   # drop a leftover "()"
    return re.sub(r"[ \t]+([.,!?])", r"\1", text).strip().lstrip(",;:").lstrip()


def detect_handoff(text: str) -> str | None:
    """Reason code if the customer's message plainly calls for a human, else None."""
    if _IDENTITY_QUESTION.search(text or ""):
        return None
    for reason, pattern in _BACKSTOP:
        if pattern.search(text or ""):
            return reason
    return None

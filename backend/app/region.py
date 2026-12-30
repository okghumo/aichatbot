"""State tag on a WhatsApp chat's first message, e.g. "Hi! I want to book bungee. (GJ)".

The CRM/ad flow appends a two-letter state code in brackets. It picks the reply language for the whole
chat (Roman script only, no native script): GJ Gujarati, MH Marathi, DL Hinglish. The tag is removed
from what the model sees so it is never echoed. Add a state by adding a REGION_STYLES entry.

If the customer keeps replying in plain English with no trace of the tagged language, english_switch_signal()
flips the reply language to English (one marker word anywhere reverts it instantly) — see llm.py's use of
save_region_switch/get_region_switch for how that survives a trimmed history.
"""
import re

from app.schemas import ChatMessage

REGION_STYLES = {
    "GJ": (
        "Gujarati written in English letters (Roman script), the way Gujaratis text on WhatsApp",
        "Use respectful 'tame', 'chhe/chho', 'tamne', 'tamaru' (not 'tu'). Examples of the feel: "
        "'Namaste! Tame bungee ke rafting, shu try karva mango chho?', 'Tame ketla loko chho?', "
        "'Tame kyare jaava mango chho?', 'Hu check kari ne kahu chhu', 'Price 3,500 chhe, already discounted chhe'.",
    ),
    "MH": (
        "Marathi written in English letters (Roman script), the way Maharashtrians text on WhatsApp",
        "Use respectful 'tumhi', 'aahe/aahat', 'tumhala'. For yourself use feminine endings ('mi check karte', "
        "'mi sangte', 'mi pathavte'). Examples of the feel: 'Namaskar! Tumhi bungee ki rafting, kashacha plan aahe?', "
        "'Tumhi kiti jan aahat?', 'Tumhala konti date pahije?', 'Price 3,500 aahe, already discounted aahe'.",
    ),
    "DL": (
        "Hinglish (Hindi in English letters), the way people in Delhi text on WhatsApp",
        "Use respectful 'aap'. For yourself use feminine forms ('check karti hoon', 'bata deti hoon'). Examples of "
        "the feel: 'Hi! Bungee ke liye 85m ya 111m, kaunsa dekhna hai?', 'Kitne log honge?', "
        "'Main check karke batati hoon'.",
    ),
}

# No leading \s*: an unanchored search with it re-scans a long run of spaces from every start, which is
# quadratic (180 ms at the 8,000-char message limit). split_region_tag strips the leftover spaces instead.
_TAG_RE = re.compile(r"[(\[]\s*(" + "|".join(REGION_STYLES) + r")\s*[)\]]", re.IGNORECASE)


def split_region_tag(text: str) -> tuple[str, str | None]:
    """(text without the state tag, the code or None). The code is upper-case."""
    m = _TAG_RE.search(text)
    if not m:
        return text, None
    return _TAG_RE.sub("", text).strip(), m.group(1).upper()


def region_from_messages(messages: list[ChatMessage]) -> tuple[list[ChatMessage], str | None]:
    """Region from the FIRST user message, plus the messages with that tag removed (copies)."""
    first = next((i for i, m in enumerate(messages) if m.role == "user"), None)
    if first is None:
        return messages, None
    clean, code = split_region_tag(messages[first].content)
    if not code:
        return messages, None
    cleaned = list(messages)
    cleaned[first] = messages[first].model_copy(update={"content": clean or "Hi"})
    return cleaned, code


# Distinctive Roman-script grammar/pronoun words for each region's language. An English sentence
# won't contain these by accident, so even one is a reliable "still regional" signal. Their absence
# is weaker evidence (an all-English price/place-name message has none either), so the caller only
# treats that as a real "switched to English" signal after it repeats across messages.
_LANGUAGE_MARKERS = {
    "MH": {"tumhi", "tumhala", "tumche", "aahe", "aahat", "mala", "tyala", "kiti", "kuthe", "kay",
           "changla", "changle", "karte", "karto", "sangte", "sangto", "pathavte", "pathavto",
           "nahi", "ani", "mi", "kadhi", "konti", "konta", "zala", "zali", "dete", "deto"},
    "GJ": {"tame", "tamne", "tamaru", "chhe", "chho", "hu", "shu", "ketla", "ketlu", "kyare",
           "karish", "karso", "mane", "aapo", "joie", "nathi", "thi"},
    "DL": {"aap", "hoon", "hai", "karen", "bata", "kitna", "kitne", "kaise", "mujhe", "kripya",
           "haan", "nahin", "accha", "thik"},
}


def _language_signal(text: str, code: str) -> str:
    """'regional' if a marker word is present, 'english' if the message is long enough to judge
    and has none, else 'neutral' (too short/ambiguous — a bare "ok", a number, a name)."""
    words = re.findall(r"[a-z']+", text.lower())
    if any(w in _LANGUAGE_MARKERS.get(code, ()) for w in words):
        return "regional"
    return "english" if len(words) >= 4 else "neutral"


def english_switch_signal(messages: list[ChatMessage], code: str) -> bool | None:
    """Whether the customer's own messages show they've switched to plain English: True once two
    messages in a row carry no trace of the tagged language, False the moment one shows a marker
    word again, or None when there's no usable evidence yet — the caller should keep whatever was
    last decided."""
    signals = [s for s in (_language_signal(m.content, code) for m in messages if m.role == "user") if s != "neutral"]
    if not signals:
        return None
    if signals[-1] == "regional":
        return False
    return True if signals[-2:] == ["english", "english"] else None


def region_prompt(code: str) -> str:
    language, detail = REGION_STYLES[code]
    return (
        "## Reply language — set by the customer's region, OVERRIDES the 'mirror their language' rule\n"
        f"Reply in {language}, from your very first reply and for the whole chat, even if the customer writes "
        "in plain English. Switch only if they clearly ask for another language.\n"
        "- Roman script only. Never use Devanagari or Gujarati script.\n"
        f"- {detail}\n"
        "- Keep activity names, prices, numbers, dates, times and links exactly as the tools give them.\n"
        "- If you are not sure of a word, use the simple English word instead; mixing English in is natural. "
        "Never guess a Gujarati/Marathi word.\n"
        "- Never mention the customer's state, region or any tag, and do not claim to be from there.\n"
        "- Everything else (short messages, honesty rules, handoff, no discount promises) stays as above."
    )


def region_english_override_prompt(code: str) -> str:
    """Used instead of region_prompt() once english_switch_signal() detects a real switch."""
    language, _ = REGION_STYLES[code]
    return (
        "## Reply language — customer switched to English\n"
        f"This customer was tagged for {language}, but their last two messages were plain English "
        "with no trace of it, so reply in English now (the normal 'mirror the user' rule applies "
        "again). If they write back in that language, mirror them and go back to it."
    )

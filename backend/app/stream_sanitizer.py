"""Streaming-safe cleanup of assistant output before it reaches the client.

Three jobs, one buffer, because all three need the same fix for the same reason:
  1. Strip em/en dash glyphs the model may still emit despite the prompt rule (§1.1).
  2. Strip any raw Mongo ObjectId the model might mention (§2.1) — activities are
     referenced by name only now (no more `activity:<id>` links - that whole
     click-to-detail feature was removed), so there's no legitimate reason for a
     24-hex-char id to ever appear in a reply. Always strip it, no exceptions.

     The id is matched case-insensitively (`[a-fA-F0-9]`): a hex ObjectId is valid
     in either case, and the model has been observed emitting one in upper case -
     e.g. "(ACTIVITY:69B90FEFB32379387CBAAC66)" - which a lowercase-only pattern
     would miss entirely and leak straight through.

     The boundary check is spelled out as "not glued to more ASCII alnum" instead
     of `\\b`: Python's `\\b` is Unicode-aware, and a Devanagari (or other Indic-
     script) letter IS a word char to it. This app must reply in 26 Indian
     languages (knowledge_base.md's "Language: mirror the user" rule) and the
     model doesn't reliably put an ASCII space between an id and script text right
     next to it - "...66f1a2b3c4d5e6f7a8b9c0d1देखें" has NO `\\b` between the id
     and "देखें" at all, so `\\b[a-f0-9]{24}\\b` would silently fail to match. What
     actually matters is only that the id isn't glued to MORE Latin letters/digits
     (which would mean it's not really a clean 24-char token) - so anchor on that
     specifically, in either script.
  3. Insert a space right after a bucketlistt.com/maps.google.com link glued
     directly onto the next word with no separator at all, e.g. "...111m-with-
     videoPictures ani clips..." (§3.1) — live bug report, seen on WhatsApp.
     WhatsApp's own client-side link auto-detection has no boundary logic of its
     own beyond "is this a valid URL character" - a word glued straight onto a
     link with zero whitespace gets swallowed into what WhatsApp treats as the
     link, and the whole thing renders as one broken, merged blob. The prompt
     tells the model to always leave a space or line break after a link
     (knowledge_base.md), but exactly like the dash rule above, that alone wasn't
     reliable enough to trust without a backstop.

     Only a bucketlistt.com link's own character class excludes uppercase ASCII
     and non-ASCII script, even though both are technically legal in a URL:
     bucketlistt.com's own product/page paths are always lowercase-hyphenated
     (scrape_bucketlistt.py's own URL list), so a sudden uppercase letter or a
     script character glued directly onto one of THOSE links is, in practice,
     always the start of the next word, not more of the link - the exact signal
     that caught "...with-videoPictures" above (capital P). Every other domain
     (Maps, payment links) is matched with the normal, case-insensitive URL
     character class instead, because their content can legitimately be mixed
     case (a Maps query string embeds a capitalized place name, e.g.
     "?q=Jumpin+Heights+Rishikesh" - excluding uppercase there would have cut
     the link in half and corrupted it). This sidesteps the same ambiguity
     problem as job 2's boundary check: there is no way to tell "more of the
     link" from "the next word glued on" when both are the same case/script, so
     this can only catch the case where the glued-on text is distinguishable by
     script/case, and only on the one domain where that distinction is actually
     safe to make - same limitation class as job 2's ponytail note below, not
     fixed here either, and intentionally not generalized past bucketlistt.com.

ponytail: the boundary check still can't see an id glued to MORE Latin/digit
characters on either side with zero separator (e.g. two ids concatenated
back-to-back, or "id66f1a2b3c4d5e6f7a8b9c0d1x") - there's no boundary-based way
to isolate a 24-char run inside a longer unbroken alnum run without risking
false positives on real content. Not observed in practice (every leak seen so
far has the id isolated by at least punctuation/space/non-Latin-script), so not
chased further. Upgrade path if it ever is: match runs of >=24 hex chars and
warn loudly rather than silently mis-stripping a legitimate longer alnum token.
Job 3's link-glue fix has the identical limitation for a lowercase word glued
onto a lowercase link with zero separator (e.g. "...with-videoani clips..." if
the next word had been lowercase) - not observed in the wild so far (every case
seen has had either a capital letter or non-Latin script right after the link),
so not chased further either, for the same reason.

Jobs 2 and 3 need a tail buffer: `delta.content` arrives from the provider
stream in small, arbitrary-sized pieces, so a 24-char ObjectId - or an 80+
character URL - routinely lands split across two or more chunks. A per-chunk
regex would simply never see the whole thing to match against. Job 1 doesn't
strictly need buffering (a single Python str character can't itself be split
across chunks) but runs through the same buffer for one code path.

This only touches what's sent to the client over SSE — the raw, unmodified text
is still what's kept for the assistant's own conversation history (see call site
in llm.py::stream_chat_response) and for the Redis session transcript, since the
model needs its own tool-call ids to keep reasoning correctly turn to turn.
Sanitization is a presentation-layer concern; it must never alter what the model
itself "said" in the conversation it continues to reason over.
"""
import logging
import re

logger = logging.getLogger(__name__)

# Em dash -> comma (its usual job as a clause separator). En dash -> hyphen,
# NOT comma — an en dash is very often a numeric range in this KB's own
# content ("20-130 kg", "500-1,000 jumps", "October-June"); mapping it to a
# comma would turn "20-130 kg" into "20,130 kg", which reads as a different
# number entirely. Neither touches ASCII "-"/"--", which this app's own
# markdown tables rely on (see the comparison-table `|---|---|` syntax).
_DASH_MAP = str.maketrans({"—": ",", "–": "-"})

_NOT_ALNUM = r"[A-Za-z0-9]"
_RAW_OBJECTID_RE = re.compile(rf"(?<!{_NOT_ALNUM})[a-fA-F0-9]{{24}}(?!{_NOT_ALNUM})")

# Standard URL characters, case-insensitive - used for every OTHER domain (Maps
# links, payment links), where mixed case is normal and legitimate (Maps query
# strings embed capitalized place names, e.g. "?q=Jumpin+Heights+Rishikesh").
_URL_CHARS_LOOSE = r"[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]"
# The same characters, but lowercase-only - used ONLY for bucketlistt.com's own
# product/page paths, whose slugs are always lowercase-hyphenated (see
# scrape_bucketlistt.py's own URL list). Restricting case here, and ONLY here,
# is what lets the match stop at the first character that can only be the next
# word glued on with no separator (see docstring §3.1) - the exact bug reported
# - without also breaking legitimately-capitalized content on other domains,
# which get matched permissively instead and simply aren't fixed by this rule
# (a glue bug on a Maps/payment link would need a different signal; not seen so
# far - see the ponytail note below).
_URL_CHARS_STRICT = r"[a-z0-9._~:/?#\[\]@!$&'()*+,;=%-]"
# Each alternative's own `(?!{its own char class})` pins the match to the TRUE
# end of that run before the outer `(?=\S)` is even considered - without it, a
# partial URL mid-stream (e.g. buffer currently ends "...bucketli", more of the
# domain still to arrive) would satisfy `(?=\S)` by backtracking the `+`/`*` to
# leave any single trailing character dangling (that character is non-whitespace
# too, same class, still clearly more of the SAME word) - inserting a bogus
# space one character early, repeatedly, as the buffer grows. Only once a run
# can't be extended by its OWN class does "what comes next" mean anything.
# `(?=\S)` on the outside then requires that next character to exist and be
# non-whitespace - already-separated links, and a link at the very end of the
# buffer (which might still grow on the next chunk), are both correctly left
# untouched (there's nothing, or nothing non-whitespace, right after).
_URL_GLUE_RE = re.compile(
    rf"(?:https?://(?:www\.)?bucketlistt\.com{_URL_CHARS_STRICT}*(?!{_URL_CHARS_STRICT})"
    rf"|https?://{_URL_CHARS_LOOSE}+(?!{_URL_CHARS_LOOSE}))(?=\S)")


# "LEAD-12345" and its lead-in ("your ticket ID is **LEAD-12345**"). Exactly 5 digits, so a number
# split across chunks is only removed once it is whole.
_LEAD_REF_RE = re.compile(
    r"(?:\b(?:ticket|lead|reference|ref)\b(?:[ \t]*(?:number|no\.?|id)\b)?[ \t]*(?:is\b|:|-)?[ \t]*)?"
    r"[*_`#]*LEAD-\d{5}[*_`]*", re.I)


class StreamSanitizer:
    """Buffers streamed text so a pattern that spans multiple chunks isn't missed."""

    _TAIL = 160  # longer than the longest pattern matched (a full bucketlistt.com product URL)

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, text: str) -> str:
        """Add newly streamed text; return the portion now safe to send to the client.

        The ObjectId regex runs against the WHOLE buffer before any slicing —
        not just the portion about to be released. Running it only on the
        release slice (an earlier version of this method did that) misses an
        ID that straddles the release/retain boundary: half of it goes out
        in this call's release, the other half sits in the retained tail,
        and neither half alone is 24 hex chars, so neither ever matches.
        Substituting first, then slicing, guarantees any complete match is
        caught while it's still whole in one buffer.
        """
        self._buf += text.translate(_DASH_MAP)
        self._buf, hits = _RAW_OBJECTID_RE.subn("", self._buf)
        self._buf = _LEAD_REF_RE.sub("", self._buf)
        self._buf = _URL_GLUE_RE.sub(lambda m: m.group() + " ", self._buf)
        if hits:
            # This firing at all means the model mentioned a raw database id -
            # not secret, just noise the KB tells it never to show.
            logger.warning("StreamSanitizer stripped %d raw activity id(s) from output", hits)
        if len(self._buf) <= self._TAIL:
            return ""
        safe, self._buf = self._buf[: -self._TAIL], self._buf[-self._TAIL :]
        return safe

    def flush(self) -> str:
        """Call once when the stream ends to release the held-back tail."""
        rest, hits = _RAW_OBJECTID_RE.subn("", self._buf)
        rest = _URL_GLUE_RE.sub(lambda m: m.group() + " ", rest)
        if hits:
            logger.warning("StreamSanitizer stripped %d raw activity id(s) from output", hits)
        self._buf = ""
        return rest

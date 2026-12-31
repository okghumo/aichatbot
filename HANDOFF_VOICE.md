# Human handoff for voice notes — same reasons, same triggers as text chat

**Status: implemented.** This doc specifies, and the code now matches, one rule: a customer
who triggers a human handoff by voice must be caught exactly as reliably as a customer who
triggers it by typing the same words. Nothing voice-specific is added to the handoff system —
voice notes are wired into the two trigger paths that already exist for text.

This doc assumes you've read [`VOICE_NOTES_CRM.md`](VOICE_NOTES_CRM.md) (how a voice note
becomes a transcript Bucky can read) and knows what `handoff` / `handoff_reason` already mean
in the `/api/v2/chat` response (see `CHAT_API.md`).

---

## 1. The two trigger paths (unchanged in number — this is the whole point)

Every handoff, voice or text, goes through exactly one of these two paths. There is no third,
voice-only path.

### 1.1 Model-driven (the model calls the `request_human_handoff` tool)

[`backend/app/handoff.py:31-43`](backend/app/handoff.py) defines the tool and tells the model
when to call it: the customer asks for a person, the model cannot answer, they complain, report
a payment problem, want to change/cancel a booking, or ask for an extra discount — plus the
groups/photos/Gujarati-discount rules layered on in [`HANDOFF_PROMPT`](backend/app/handoff.py).

**This path was already voice-aware from day one**, because of how voice notes reach the model
at all: [`backend/app/llm.py`](backend/app/llm.py) (`_apply_voice_transcripts`) folds the
transcript into the message's `content` *before* the model ever sees it — e.g.
`"[Voice message]\n[Voice message transcript: I want to talk to a human please]"`. The model
reasons over this exactly as it would over typed text, so it calls the tool for a spoken
request exactly as it would for a typed one. Nothing changed here.

### 1.2 Deterministic backstop (`detect_handoff`) — the safety net, now fixed for voice

[`backend/app/handoff.py`](backend/app/handoff.py) (`detect_handoff()` / `_BACKSTOP`) is a
regex scan over the customer's own words, run as a backstop in case the model *forgets* to call
the tool. [`backend/app/crm_chat.py`](backend/app/crm_chat.py) (`_make_result`) runs it on
`_last_user_text(request)` — which reads the raw `content` field straight off the incoming
request, **before** any transcription happens.

**This was the gap.** A voice note's words only exist in the transcript, not in `content`
(the CRM sends something like `"[Voice message]"` as the placeholder text — see
`VOICE_NOTES_CRM.md §3.1`). So the backstop, as originally wired, was structurally blind to
everything a customer said by voice. If the model also missed it in the same turn, nothing
caught it — while the identical words typed would have been caught by the backstop even if the
model missed them too. That asymmetry is now closed:

- [`backend/app/llm.py`](backend/app/llm.py) (`_apply_voice_transcripts`) now accepts an
  optional `handoff_state: dict | None`. When given (i.e. on the CRM channel, never on the plain
  `/api/chat` web widget), it stashes the **last message's own transcript** — and only the last
  message's — into `handoff_state["voice_transcript"]`.
- [`backend/app/crm_chat.py`](backend/app/crm_chat.py) (`_make_result`) now runs the backstop
  on `_last_user_text(request) + " " + handoff_state.get("voice_transcript", "")` — typed text
  and spoken text, concatenated, scanned by the exact same `detect_handoff()` regex. Same
  function, same reason codes, same precedence rules. No separate voice logic was written.

---

## 2. Reason codes — identical list, no new value

| Reason | Text-chat trigger | Voice-note trigger |
|---|---|---|
| `customer_requested_human` | "talk to a human", "call me", etc. (backstop or model) | Same words, spoken — now caught by backstop too (§1.2), always caught by the model (§1.1). |
| `payment_issue` | "refund", "charged twice", etc. | Same, spoken. |
| `complaint` | "scam", "worst service", etc. | Same, spoken. |
| `discount_request` | "any discount?", "last price?", etc. | Same, spoken. |
| `group_booking` | "group of 8", "corporate outing", etc. | Same, spoken. |
| `other` (photos/videos ask, or the session-message cap) | model or deterministic cap check | Same, spoken; the session-cap case is unrelated to voice either way. |
| `cannot_answer` | model decides it genuinely can't answer the question | **The voice-specific instance of this exact code**: a voice note that could not be transcribed becomes `"[Voice message — could not be transcribed]"` in the model's own context (see `VOICE_NOTES_CRM.md §5`), which the model reads as "I cannot answer this" under its own existing instructions, and calls the tool with this same reason. No new reason code, no new logic — this is the pre-existing `cannot_answer` path, reached by a voice-specific route into it. |

**`cannot_answer` has no backstop equivalent for voice, by design — and this matches text.**
The backstop only ever works on words; there's nothing to regex-scan in an untranscribable
note. Text chat has the identical limitation: `detect_handoff()` can't catch "the model
genuinely doesn't know the answer" either — only the model itself can judge that, for a voice
note or a type one. This is not a gap; it's the one reason code that was always model-only.

---

## 3. What is explicitly unchanged

- **`maybe_react()`** (WhatsApp emoji reactions, [`backend/app/reactions.py`](backend/app/reactions.py))
  still reads only the raw typed `content` via `_last_user_text()`. It is cosmetic (an emoji on
  the customer's own WhatsApp message) and out of scope here — reacting to a voice note with an
  emoji based on its transcript is a separate feature request, not a handoff concern.
- **The fixed price-overview shortcut** in `stream_chat_response()`
  ([`backend/app/llm.py`](backend/app/llm.py), the `detect_handoff(user_text)` check before the
  model is even called) still runs on raw text only — transcription happens later, inside
  `build_messages`, so a voice note can't short-circuit this path either way. In the rare case a
  customer's *only* message is a voice note asking for the full price list, this just means the
  model answers normally via a tool call instead of the instant fixed-text shortcut — same
  correct answer, marginally slower. Listed as a known, low-priority limitation in §4.
- **The web chat (`/api/chat`)** never has `handoff_state` at all (it's `None`), so none of this
  applies there — unchanged, matches today's behavior exactly.

---

## 4. Known edge cases / limitations

1. **Only the last *user* message's voice transcript feeds the backstop**, matching exactly how
   `_last_user_text()` already walks backward to the last user message for text (not the last
   array element). An earlier voice note in the history that said something handoff-worthy, now
   superseded by a later user message, does not re-trigger a handoff — same as an earlier
   *typed* message wouldn't either. Covered by
   `test_apply_voice_transcripts_ignores_handoff_state_when_not_the_last_message`.
   **Found and fixed during review**: the first version of this matched on "last array
   element" instead of "last user message," so a request whose trailing element was an
   assistant turn (handoff.py documents that assistant messages can be human-staff-written,
   i.e. the CRM can replay history with staff replies in it) silently lost the customer's own
   most recent voice note — a real, different bug from the superseded-note case above, not
   just the same limitation restated. Fixed by finding the last user-role index explicitly,
   same as `_last_user_text()` already does. Covered by
   `test_apply_voice_transcripts_finds_the_last_user_message_even_with_a_trailing_assistant_turn`.
2. **Multiple audio attachments on one message** are joined with a space into one transcript
   block before either path sees them (per `VOICE_NOTES_CRM.md §4.2`) — the backstop scans the
   joined text, same as it would scan one long typed message.
3. **Transcript caching (24h, keyed on attachment `id`)** means a stale or wrong transcript from
   a bad first transcription is reused on retry — this is pre-existing caching behavior, not
   introduced by the handoff fix, but it means a backstop decision can be "frozen" to whatever
   Whisper produced the first time for that `id`.
4. **Language/script mismatch — confirmed real with actual Whisper calls, and now fixed.**
   The backstop regex (`_BACKSTOP` in `handoff.py`) had Hindi/Hinglish phrasing written only in
   **Latin script** (e.g. `baat karni hai`, `paise kat`). We generated real Hindi speech audio
   (macOS `say -v Lekha`, a genuine Hindi voice, not typed romanization) for three sentences and
   ran them through the actual `litellm.atranscription()` call voice.py uses — same model, same
   code path as production:

   | Spoken (meaning) | Real Whisper transcript | Backstop before this fix | Backstop after |
   |---|---|---|---|
   | "I need to talk to a person" | `मुझे इन्सान से बात करनी है` | ❌ missed | ✅ `customer_requested_human` |
   | "My money got deducted, refund please" | `मेरे पैसे कत गय रिखन चाहिए` | ❌ missed | ✅ `payment_issue` |
   | "Can I get any discount?" | `क्या कोई डिसकाउंट मिल सकता है?` | ❌ missed | ✅ `discount_request` |

   This confirms Whisper really does write Hindi speech in Devanagari — including transliterating
   English loanwords like "discount" into Devanagari too (`डिसकाउंट`), not keeping them in Latin
   script as typed Hinglish would. **Fixed** by adding Devanagari-script patterns alongside the
   existing Latin-script ones for every `_BACKSTOP` category (payment, complaint, discount,
   media requests, group booking, human request) — same best-effort spirit as the existing
   Hinglish patterns, covering common phrasing, not every valid spelling/matra variant. Verified
   against the exact three real transcripts above, plus new parametrized tests in
   `test_whatsapp_hardening.py` using those same real transcripts as fixtures.

   **Still a known limitation, not eliminated:** Devanagari has multiple valid spellings for the
   same sound (e.g. "कट" vs "कत" for "cut," both covered, but not every possible variant of every
   word). This is the same kind of best-effort coverage the pre-existing Hinglish patterns always
   had — not exhaustive, reduced to "most common real phrasing," same as before.
5. **A voice note that fails to transcribe can never trip the deterministic backstop**, by
   definition (§2) — only the model-driven `cannot_answer` path applies there. If the model
   fails to call the tool on a genuinely bad note (e.g. a model hiccup, not a transcription
   failure), there's no second line of defense for voice the way there is for text. This mirrors
   text chat's own lack of a backstop for `cannot_answer`, so it's consistent, not a regression —
   but it is the one case where voice has strictly the same (not better) coverage as text, never
   more.

---

## 5. Tests added

- `backend/tests/test_voice.py`:
  - `test_apply_voice_transcripts_stashes_last_message_transcript_for_handoff_backstop`
  - `test_apply_voice_transcripts_sets_no_transcript_in_handoff_state_when_unreadable`
  - `test_apply_voice_transcripts_ignores_handoff_state_when_not_the_last_message`
  - `test_apply_voice_transcripts_finds_the_last_user_message_even_with_a_trailing_assistant_turn`
- `backend/tests/test_crm_chat.py`:
  - `test_handoff_backstop_catches_a_voice_note_the_model_missed`
  - `test_no_false_handoff_from_an_ordinary_voice_note`
- `backend/tests/test_whatsapp_hardening.py` (Devanagari backstop, §4.4):
  - `test_handoff_catches_devanagari_human_and_call_requests`
  - `test_handoff_catches_devanagari_other_reasons`
  - `test_handoff_does_not_fire_on_casual_devanagari_questions`

Verified separately (functional parity pass, every `_BACKSTOP`-covered reason code tested both
typed and spoken, all six matched 1:1; `cannot_answer`/`booking_change` confirmed model-only in
both channels by design) and independently audited (concurrency, idempotency-replay, streaming
vs JSON timing, multiple-attachment joining, degenerate/empty input — no further issues found
beyond the trailing-assistant-turn bug already fixed above and the §4.4 script question already
open).

Still open for a dedicated test pass (not yet covered by unit tests, called out in §4.4):
real Hinglish voice-note transcripts against the backstop regex, to settle the script-mismatch
question empirically rather than by reading the regex.

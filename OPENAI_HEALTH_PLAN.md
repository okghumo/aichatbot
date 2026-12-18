# OpenAI key health-check & alerting — current state and implementation plan

**Status: implemented**, exactly as planned in §3.1–3.2 below (§3.3 and §3.4 were left out — see "What we
actually built" at the end). This file is kept as the design record: what the gap was, why this shape
was chosen, and what was deliberately left out.

---

## 1. What we already have (Claude/Anthropic only)

Two mechanisms work together today, both in `backend/app/`:

### 1.1 Proactive hourly ping — [`llm_health.py`](backend/app/llm_health.py)

```python
async def check_llm() -> bool:
    try:
        await litellm.acompletion(model=settings.llm_model, max_tokens=1, timeout=30,
                                  messages=[{"role": "user", "content": "ping"}])
        return True
    except Exception as exc:
        await send_critical_alert("llm_outage", str(exc)[:500], f"hourly health check, model={settings.llm_model}")
        return False
```

A background loop (`llm_health_loop`, started in `main.py` at app startup) calls this every
`LLM_HEALTH_INTERVAL_SECONDS` (default 3600s = 1 hour), gated by `LLM_HEALTH_ENABLED` (default `true`).
It sends a real 1-token request to **whatever `LLM_MODEL` is configured** — today that's
`anthropic/claude-sonnet-5-5`, so this only ever exercises the Claude/Anthropic key.

### 1.2 Reactive, inline alerting on real traffic — [`llm.py`](backend/app/llm.py) (around line 1009)

Every real chat request that fails inside `stream_chat_response`'s main model call is also inspected:

```python
if "404" in err_msg_lower or "402" in err_msg_lower or "credit" in err_msg_lower:
    send_critical_alert("llm_credits", ...)
elif "429" in err_msg_lower or "rate limit" in err_msg_lower:
    send_critical_alert("llm_rate_limit", ...)
elif "500" in err_msg_lower or "502" in ... or "529" in ... or "overloaded" in err_msg_lower:
    send_critical_alert("llm_outage", ...)
```

This fires on real customer traffic, not just the synthetic hourly ping — so a Claude outage is caught
either way (whichever happens first).

### 1.3 Delivery — [`notifier.py`](backend/app/notifier.py)

Both paths above call `send_critical_alert(category, error, context)`, which:
- Looks up a human-readable subject/cause list for the category (`ALERT_INFO`).
- Debounces per category (`ALERT_DEBOUNCE_CONFIG`: 15–60 min depending on category) so a sustained
  outage sends one email, then stays quiet for a while, not one email per failed request.
- Emails everyone in `SMTP_TO` (currently 2 recipients configured — Darsh and Divyam) via the SMTP
  credentials in `.env`.

This is documented in full in [`backend/SMTP_ALERTS.md`](backend/SMTP_ALERTS.md).

---

## 2. What exists for the OpenAI key today — **confirmed: nothing equivalent**

We checked both places the `OPENAI_API_KEY` is actually used:

| Where it's used | What happens on failure today |
|---|---|
| **RAG embeddings** — [`retriever.py`](backend/app/retriever.py), called on every chat message when `WEAVIATE_URL` is set | The OpenAI embedding call and the Weaviate query share **one** `try/except` block. Any failure — whether the OpenAI key is dead or Weaviate itself is down — gets logged and emailed as `weaviate_down`. **So a dead OpenAI key today does trigger *an* alert email, but a misleading one** that says "Weaviate Database Unreachable" when the real problem is the OpenAI key. Nobody reading that email would think to check the OpenAI key first. |
| **Voice-note transcription** — [`voice.py`](backend/app/voice.py), the feature we just shipped | A failed download or a failed Whisper call is caught, logged as a `logger.warning`, and the note is treated as "could not be transcribed" (the customer gets asked to type it / gets handed off — see `VOICE_NOTES_CRM.md` §5). **No email is sent. No hourly proactive check exists for this at all.** If the OpenAI key died at 3am, the first anyone would know is a slow trickle of customers being told to type instead of talk — easy to miss, no alert in your inbox. |

**Bottom line:** there is no hourly proactive check of the OpenAI key (unlike Claude's §1.1), and the one
reactive path that touches it (RAG) mislabels the failure. The new voice feature has no alerting path of
its own. This is a real gap, not just a documentation gap.

---

## 3. Proposed plan

Reuse everything that already exists — the hourly loop, the debounce/email plumbing in `notifier.py`,
the `SMTP_TO` recipients — and add one new thing: an hourly OpenAI ping, parallel to the existing Claude
ping. No new infrastructure, no new recipients, no new email credentials.

### 3.1 Add an OpenAI check, folded into the existing hourly loop

Extend `llm_health.py` (not a new file, not a new background task/loop — the one hourly loop already
running does both checks):

```python
async def check_openai() -> bool:
    """True if OpenAI answered. Skipped entirely if OPENAI_API_KEY is unset (RAG/voice-notes
    are already optional features — no key configured is not a failure state)."""
    if not settings.openai_api_key:
        return True
    try:
        import openai
        client = openai.AsyncOpenAI(api_key=settings.openai_api_key, timeout=30, max_retries=0)
        await client.embeddings.create(model="text-embedding-3-small", input="ping")
        return True
    except Exception as exc:
        await send_critical_alert("openai_outage", str(exc)[:500], "hourly health check, OpenAI key")
        return False


async def llm_health_loop() -> None:
    while True:
        await check_llm()
        await check_openai()
        await asyncio.sleep(settings.llm_health_interval_seconds)
```

**Why a cheap embeddings call, not a Whisper call:** embeddings is the cheapest possible real request
that proves the key itself is valid and OpenAI's API is reachable (a few fractions of a cent, run once an
hour). It doesn't need an audio file lying around, and a dead key fails identically on either endpoint —
if the key is bad, every OpenAI endpoint rejects it the same way. No need to burn a Whisper call just to
test authentication.

**Why skip the check entirely when `OPENAI_API_KEY` is unset:** this app is explicitly designed to run
with RAG/attachments-by-OpenAI as optional (see `config.py`'s own comments — `openai_api_key: str = ""`,
blank is a valid, supported configuration). A deployment that never set this key shouldn't get paged
about it being "down" — it was never configured as a feature in the first place.

### 3.2 Add one new alert category to `notifier.py`

One line each in the two existing dictionaries — no new code paths, no new delivery mechanism:

```python
ALERT_DEBOUNCE_CONFIG = {
    ...
    "openai_outage": 1800,   # 30 minutes — same tier as llm_outage
}

ALERT_INFO = {
    ...
    "openai_outage": {
        "subject": "CRITICAL: OpenAI API Unreachable or Key Invalid",
        "issue": "The OpenAI key or API is failing — breaks RAG knowledge-base retrieval and WhatsApp voice-note transcription.",
        "causes": [
            "OPENAI_API_KEY was revoked, expired, or belongs to a suspended account",
            "OpenAI account ran out of prepaid credits or hit a spend cap",
            "OpenAI-side outage or degraded service (check their status page)",
        ],
    },
}
```

### 3.3 Fix the RAG mislabeling (optional, separate, ask first)

Not required for the main ask, but worth doing at the same time since it's the same code area: split
`retriever.py`'s one `try/except` into two — one around the OpenAI embedding call (→ `openai_outage` on
failure) and one around the Weaviate query (→ stays `weaviate_down`). This means a dead OpenAI key
finally produces an email that correctly says "OpenAI," not "Weaviate." **We're flagging this as a
separate, optional fix — not bundling it into the main change — since it touches existing, working RAG
error-handling and you may want it reviewed on its own.**

### 3.4 What does NOT change

- No new environment variable is strictly required — the existing `LLM_HEALTH_ENABLED` /
  `LLM_HEALTH_INTERVAL_SECONDS` already gate and schedule the one loop both checks share. (If you'd
  rather be able to turn the OpenAI check off independently of the Claude one, we can add a single
  `OPENAI_HEALTH_ENABLED` flag — your call, not required for this to work.)
- No new SMTP credentials, no new recipients — same `SMTP_TO` (Darsh + Divyam) via the same `notifier.py`
  plumbing.
- No change to `voice.py`'s per-request behavior — a voice note that fails to transcribe still degrades
  the same way it does today (ask the customer to type / hand off, per `VOICE_NOTES_CRM.md` §5). This
  plan adds *proactive* detection on top, it doesn't change what happens to an individual customer's
  message.
- No change to `retriever.py`'s request-time behavior unless §3.3 is explicitly approved — RAG still
  fails open (empty context, chat continues) on any error, exactly as today.
- No change to any other alert category's debounce timing or recipients.

### 3.5 How we'd verify it doesn't disturb anything else

Same method `SMTP_ALERTS.md` §"How to Test" already documents for Claude: temporarily point
`OPENAI_API_KEY` at an invalid value in a local `.env`, trigger the hourly check (or call `check_openai()`
directly in a REPL/test), and confirm:
1. An `openai_outage` email arrives, addressed to both configured recipients.
2. The existing Claude check (`check_llm`) still runs and still passes/fails independently — the two
   checks must never short-circuit each other (the plan's loop runs `check_llm()` then `check_openai()`
   sequentially and unconditionally, so a Claude failure can't suppress the OpenAI check or vice versa).
3. RAG retrieval and voice-note transcription on a real test message still work exactly as before,
   confirming the health-check addition touched nothing in the live request path (it's a separate
   background loop, not a change to `retriever.py` or `voice.py` — unless §3.3 is also approved).
4. Run the full `pytest` suite — this is pure addition (new function, two dict entries, one extra
   `await` in the existing loop), so nothing existing should need updating.

### 3.6 Estimated footprint

~15 lines in `llm_health.py`, ~10 lines in `notifier.py` (two dict entries), zero changes to `main.py`
(the existing `llm_health_loop` task already covers it), zero new files, zero new dependencies — `openai`
is already a direct dependency (`pyproject.toml`) and already imported in `retriever.py`.

---

## 4. What we actually built

Implemented exactly as §3.1–3.2 described, after approval:

- `app/llm_health.py` now has `check_openai()`, called every tick of the same hourly loop as
  `check_llm()` — sequentially, unconditionally, so a Claude failure can never suppress the OpenAI check
  or vice versa (covered by a regression test, `test_health_loop_tick_checks_both_llm_and_openai_independently`).
  Returns `True` (no check performed, no alert) when `OPENAI_API_KEY` is unset.
- `app/notifier.py` gained the `openai_outage` category (30-minute debounce, same tier as `llm_outage`),
  with its own subject/cause text — see `backend/SMTP_ALERTS.md`, now documenting 7 categories.
- Tests added in `tests/test_llm_health.py`: skip-when-unset, success sends no alert, failure sends
  exactly one `openai_outage` alert, and the independence regression test above. Full suite (500 tests)
  passes; pylint clean on both touched files.

**Left out, as flagged as optional in §3.3/§3.4 — neither was part of the approved ask:**

- **§3.3, the `retriever.py` mislabeling fix (dead OpenAI key → wrongly emailed as `weaviate_down`)
  was *not* done.** It's still a real, separate bug — RAG failures still misreport OpenAI problems as
  Weaviate problems — but it touches different, already-working error-handling code than this change, so
  it was left alone pending an explicit decision. Say the word and we'll do it as its own change.
- **§3.4, a standalone `OPENAI_HEALTH_ENABLED` flag, was *not* added.** The OpenAI check shares
  `LLM_HEALTH_ENABLED` / `LLM_HEALTH_INTERVAL_SECONDS` with the Claude check, per the plan's default —
  no new environment variable needed. If you want to be able to silence the OpenAI check independently
  of the Claude one later, that's a small follow-up.

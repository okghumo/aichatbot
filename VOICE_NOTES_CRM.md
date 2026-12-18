# WhatsApp voice notes → Bucky: full integration guide for the CRM developer

**Status: implemented and LIVE in production** as of commit `589fd57` on `feat/ai-suggested-prompt-changes`,
deployed to `https://chatbot.bucketlistt.com` on 2026-12-17. Verified on the running server: the backend
container has the code, `/api/health` reports this commit, and a live chat request returns a normal reply.

This is the full reply to the `VOICE_NOTES.md` spec you sent us. It replaces the short version of this
file. **Nothing is gated on our side** — send `attachments` whenever you're ready; a message without it
behaves exactly as it does today. You do not need to wait for us to flip anything.

---

## 1. One-paragraph summary

Add an optional `attachments` array to any message in your existing `POST /api/v2/chat` /
`/api/v2/chat/stream` request. For each `attachments[].type == "audio"` entry, we download the file from
your pre-signed URL, transcribe it, and feed the transcript to the model as that message's text — for
every message in the history you send, not only the newest one. Everything else about the API (auth,
`session_id`, `handoff`, bubbles, idempotency) is unchanged.

---

## 2. What we use for transcription — **OpenAI's Whisper API**

We call OpenAI's hosted Whisper transcription endpoint (model `whisper-1`), via the `litellm` library,
using the `OPENAI_API_KEY` we already hold (it was already in production use for RAG embeddings — this
is not a new credential). We are **not** using AWS Bedrock or AWS Transcribe for this. This was a
deliberate choice after comparing options:

| Option | ~Cost per minute of audio | Verdict |
|---|---|---|
| **OpenAI Whisper API (chosen)** | ~$0.006 | Cheapest, and it's a single stateless HTTP call — fits the "download file, get text back" shape of this feature exactly. |
| Amazon Transcribe | ~$0.024 (~4x Whisper) | Rejected on cost; would also need new AWS credentials/IAM wiring we don't currently have for this app. |
| AWS Bedrock | n/a | Bedrock has no simple batch file-transcription model. Its only audio-capable model (Nova Sonic) is a real-time bidirectional streaming speech API, built for live voice conversations — not a fit for "here's a recorded file, transcribe it." |

**What this means for your compliance review:** the customer's voice audio leaves our server and goes to
OpenAI's API for the few seconds it takes to transcribe. We don't persist the audio file anywhere, only
the resulting text (see §6, Privacy). If your data-processing agreement, residency rules, or retention
policy need to account for "customer voice audio is sent to OpenAI," please confirm that's acceptable —
we're ready to go either way, but wanted this explicit rather than silent.

---

## 3. Request contract

### 3.1 Where `attachments` goes

It's a new, optional field on each item in the `messages` array you already send to `POST /api/v2/chat`
or `/api/v2/chat/stream`. Nothing about `session_id`, `request_id`, `channel`, or any other top-level
field changes.

```json
{
  "session_id": "wa-919811100000-lq2x8k",
  "request_id": "6b1c2f0e9a7d4c0012ab34cd",
  "channel": "whatsapp",
  "messages": [
    { "role": "user", "content": "rafting price?" },
    { "role": "assistant", "content": "Rafting is ₹580 a person." },
    {
      "role": "user",
      "content": "[Voice message]",
      "attachments": [
        {
          "type": "audio",
          "id": "6b1c2f0e9a7d4c0012ab34cd",
          "url": "https://<bucket>.s3.ap-south-1.amazonaws.com/uploads/conversations/…/attachment.ogg?X-Amz-Algorithm=…&X-Amz-Expires=3600&X-Amz-Signature=…",
          "mime_type": "audio/ogg; codecs=opus"
        }
      ]
    }
  ]
}
```

### 3.2 `ChatAttachment` field reference (exactly as implemented)

| Field | Type | Required | Our validation | Notes |
|---|---|---|---|---|
| `type` | string | yes | none — any string is accepted | Only `"audio"` is acted on. Any other value (e.g. a future `"image"` or `"video"`) is silently ignored, never causes a 422. |
| `id` | string | yes | max 256 characters | **Must stay the same across requests/retries for the same note.** This is our cache key — see §4. |
| `url` | string | yes | max 4096 characters | Must be a working `GET` URL at request time — no auth header is sent. We never store it. |
| `mime_type` | string or `null` | no | none | If `null`, we fall back to the HTTP response's `Content-Type` header, then to `audio/ogg` if that's also missing. |

**Message-level limit:** at most 5 attachments per message (same cap as our existing `attachment_ids`
field, unrelated to this feature).

**No 422 on an unknown or empty `attachments`:** omit it entirely, send `[]`, or send entries with a
`type` we don't recognize — all are accepted silently, matching requirement §4.1 of your original spec.

### 3.3 What doesn't change

- `messages[].content` is still required, 1–8000 characters, and must be non-empty even on a voice note
  (send the literal text `"[Voice message]"` as you proposed — we never require more than that).
- The last-40-messages window, `request_id` idempotency, `session_id` rules, and `channel` behavior are
  all exactly as documented in `CHAT_CONNECT.md` / `FOLLOWUP_CRM.md`. This feature adds a field; it
  doesn't change any existing contract.

---

## 4. What happens on our side, step by step

For **every** message in the `messages` array you send (not only the last one — see §4.4):

1. **Skip** if the message has no `attachments`, or none with `type == "audio"`. No behavior change.
2. **Cache check.** We look up a cached transcript keyed on `attachments[].id` (never on `url`, since you
   re-sign it on every call — see your own §2's note that the URL changes per request even for the same
   note). Cache TTL: **24 hours**. A hit skips straight to step 5.
3. **Download.** We `GET` the `url` with a 20-second timeout, no auth header, following your spec exactly.
   - If this fails (timeout, network error, non-2xx status, expired URL) → treated as unreadable, see §5.
   - If the downloaded file is empty, or larger than **20 MB** → also treated as unreadable (WhatsApp
     voice notes are a few hundred KB to a couple of MB at most, so this ceiling is generous headroom
     against a bad/wrong URL, not a real-world limit you need to engineer around).
4. **Transcribe.** The downloaded bytes go to OpenAI Whisper (`whisper-1`) with a 30-second timeout, using
   `mime_type` (or the response's own `Content-Type`, or `audio/ogg` as a last resort) to tell Whisper
   the format.
   - If this fails (API error, timeout, Whisper returns nothing useful) → treated as unreadable, see §5.
5. **Cache the result** (success or "unreadable") under the attachment's `id`, 24h TTL, so a retry with
   the same `request_id`, or the same note reappearing later in the history window, never re-downloads or
   re-transcribes it.
6. **Fold into the message.** The message's `content` that the model actually sees becomes your original
   text plus the transcript, e.g.:
   ```
   [Voice message]
   [Voice message transcript: rafting ka price kya hai, sunday ko jaana hai]
   ```
   The model answers based on this combined text, exactly as if the customer had typed it.

### 4.1 Combined timeout budget

Download (≤20s) + transcription (≤30s) = **≤50s worst case**, before the model even starts generating a
reply. This is designed to fit inside your `BUCKY_TIMEOUT_MS` (60s), but it's tight if a note is slow to
download **and** Whisper is slow **and** the model's own reply takes a few seconds. In practice this is
the worst case, not the typical case — a normal voice note transcribes in low single-digit seconds. If
you see real-world timeouts at your 60s ceiling, tell us; we can look at raising `BUCKY_TIMEOUT_MS` on
your side or we can tighten our internal timeouts further on ours.

### 4.2 Multiple audio attachments on one message

If a single message carries more than one `type: "audio"` entry (up to the 5-attachment cap), we
transcribe each independently (with its own cache entry) and join the successful transcripts with a
space into one combined transcript block. We don't expect this to come up for a normal WhatsApp voice
note (one per message), but it's handled if it does.

### 4.3 Caching is per-attachment `id`, not per-session or per-request

This matters for your retry semantics: if your gateway retries the **same** `request_id` (e.g. because
your own 60s timeout fired while we were still working), the `id` is identical, so the retry hits the
cache and skips straight to answering — it does **not** pay the download+transcribe cost twice, and it
does **not** risk a different transcript from a re-signed URL pointing at a (theoretically) different
byte range.

### 4.4 Why we resolve audio on every message, not just the latest

Your own test case 3 ("text, then a voice note, then text: each turn makes sense") requires the model to
still understand a voice note that is no longer the newest message by the time the customer's next text
arrives. So unlike our pre-existing image/PDF attachment feature (which only resolves the latest message,
to control token cost on binary data), voice-note transcripts — being plain text — are folded into
**every** message in the 40-message window you send that carries one. This is cheap: a transcript is a
few dozen words, nothing like the token cost of re-sending an image on every turn.

---

## 5. Failure behavior — exactly what you asked for in §4.4

> If you can't download or understand it: reply asking the customer to type it, or return `handoff: true`.
> Never answer as if the note said something.

This is implemented literally: an unreadable note is never silently dropped and never hallucinated into
an answer. The message's content becomes something like:
```
[Voice message]
[Voice message — could not be transcribed]
```
The model sees this marker and — per its existing instructions — either asks the customer to type their
message, or (if the situation otherwise calls for it) triggers the same `handoff: true` /
`handoff_reason` flow you already handle today from `/api/v2/chat`'s response. **There is no new response
field for this** — you read `handoff` / `handoff_reason` exactly as you do now; a failed voice note is
just one more reason that flag might come back `true`.

### 5.1 Causes that fall into "unreadable" (any of these → the marker above, never a guess)

| Cause | Example |
|---|---|
| URL expired or wrong | Your 1-hour pre-signed URL lapsed before we fetched it (shouldn't happen given your ≤60s call window, but handled). |
| Network/download failure | S3 unreachable, connection reset, non-2xx response. |
| File too large or empty | >20MB downloaded, or a zero-byte file. |
| Whisper API failure | Timeout, rate limit, service error. |
| Genuinely unintelligible audio | Silence, pure noise, corrupt encoding — Whisper returns empty/garbage text, which we treat the same as a failure rather than trust it. |

We never raise an exception or crash the turn over a bad attachment — in the worst case, the customer
gets the "please type that" / handoff behavior, never a 500 or a dropped message.

---

## 6. Privacy — matches your §4.6 requirement

> Don't log the full URL... Keep the audio and transcript only as long as Bucky needs them.

- **We never log the `url`.** Only the opaque attachment `id` appears in our logs (e.g. "Voice note
  download failed for attachment id=6b1c2f0e9a7d4c0012ab34cd").
- **We never write the audio file to disk.** It's downloaded into memory, sent to Whisper, and discarded.
- **Only the transcript is cached**, in the same Redis store used for the rest of a session's state, for
  24 hours — roughly matching the 24-hour WhatsApp customer-service messaging window your CRM already
  operates on, and well inside the 40-message history window you re-send each call.
- See §2 above for what leaves our infrastructure: the raw audio bytes, sent to OpenAI's Whisper API for
  transcription only.

---

## 7. Mime types — matches your §2 table exactly

We pass your `mime_type` straight through to Whisper (stripping any `; codecs=...` suffix, since Whisper
only needs the base type). If you send `null`, we use the HTTP response's own `Content-Type` header; if
that's also missing, we default to `audio/ogg`. Whisper natively accepts every format you listed:

| Your `mime_type` | Source | Handled |
|---|---|---|
| `audio/ogg; codecs=opus` | Native WhatsApp voice note | ✅ |
| `audio/mpeg` | Forwarded MP3 | ✅ |
| `audio/mp4` | Forwarded M4A/MP4 audio | ✅ |
| `audio/aac` | Forwarded AAC | ✅ |
| `audio/amr` | Forwarded AMR | ✅ |
| `null` | Unknown | ✅ (falls back as above) |

No transcoding needed on either side.

---

## 8. Testing — your §5 plan, ready now

Your staging test plan maps directly onto what's deployed:

| # | Your test case | What to expect from Bucky |
|---|---|---|
| 1 | Voice note partway through a chat | Answers what was said, using the transcript folded into that turn. |
| 2 | Chat that **opens** with a voice note | Answers normally — there's no special-casing for "first message," it works the same as mid-chat. |
| 3 | Unclear or silent note | Asks the customer to type it, or returns `handoff: true` — never a hallucinated answer (§5). |
| 4 | Text → voice note → text | Each turn makes sense; the voice note's transcript is still part of the context when the later text arrives (§4.4). |

**Nothing on our side is gated by `BUCKY_ACCEPTS_AUDIO`.** That flag, per your own doc, only controls
whether *you* send `attachments` at all — until you set it, you simply never send the field, and Bucky
never sees it. There's no config on our side to coordinate before you start your staging test.

### 8.1 A manual curl you can run yourself against staging/prod right now

Swap in a real `CHAT_API_KEY` and a real, currently-valid pre-signed S3 URL to a short test voice note:

```bash
curl -s -X POST https://chatbot.bucketlistt.com/api/v2/chat \
  -H "Authorization: Bearer $CHAT_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "wa-voice-note-manual-test",
    "messages": [
      {
        "role": "user",
        "content": "[Voice message]",
        "attachments": [
          { "type": "audio", "id": "manual-test-1", "url": "<your pre-signed URL>", "mime_type": "audio/ogg; codecs=opus" }
        ]
      }
    ]
  }'
```

A working response looks exactly like any other `/api/v2/chat` reply — `reply`, `messages`, `handoff`,
etc. — just answering whatever was actually said in the note. If the note can't be reached or
transcribed, you'll get a reply asking the customer to type it, or `handoff: true`, per §5.

---

## 9. FAQ

**Q: Do we need to send `attachments` on every message, even ones without audio?**
No — only on messages that actually carry a voice note. A plain `{"role": "user", "content": "hi"}` is
unaffected.

**Q: What if we send an `id` that we've used before, but it's now a *different* note (reused id)?**
Don't do this — the cache is keyed purely on `id`, so a reused `id` would return the old transcript for
the new file. Always generate a fresh, unique `id` per voice note (your doc already says it's "our id for
that message," so this should already hold).

**Q: Can we send a voice note as an `assistant` message (e.g. a staff member's voice reply)?**
The field is accepted on any message role, but we haven't tested or designed for that case — your spec
only describes customer (`user`) voice notes. Ask us first if you need this.

**Q: What happens if Whisper is down entirely (outage)?**
Every note in that window fails to transcribe → every one gets the "could not be transcribed" marker →
the model asks the customer to type, or hands off, same as any individual bad note. There's no cascading
failure or crashed request.

**Q: Is there a way to see if a specific note was transcribed, for debugging a bad reply?**
Not via the API response today — the transcript is internal to how we build the prompt. If you need to
debug a specific case, send us the attachment `id`, `session_id`, and approximate time, and we can check
server logs (which show success/failure by `id`, never the URL or the raw audio/transcript content).

---

## 10. Open items / what we need back from you

1. **Confirm the OpenAI point in §2** is acceptable for your compliance posture before high-volume
   production traffic, if that review hasn't already happened.
2. **Run your §5 staging test plan** (section 8 above) whenever convenient — we're ready whenever you
   flip `BUCKY_ACCEPTS_AUDIO` on staging.
3. Let us know if real-world `BUCKY_TIMEOUT_MS` hits come up (§4.1) so we can tune timeouts.

Everything else in your original `VOICE_NOTES.md` — the S3 copy timing, the 1-hour URL expiry, the
40-message window, the `[Voice message]` content convention — lines up with what's built. No changes
needed from you beyond flipping the flag and testing.

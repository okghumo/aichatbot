# Voice notes: Bucky's side, for the CRM developer

Status: **implemented**, same branch as the draft you sent us (`feat/ai-suggested-prompt-changes`,
commit `0ce94ed`). Not yet deployed to production — see "Rollout" below for what we still need from you.

This is the reply to your `VOICE_NOTES.md`. Short version: we implemented it exactly as you specced it.
Send `attachments` whenever you're ready; nothing else changes.

## What we built

- `POST /api/v2/chat` and `/api/v2/chat/stream` now accept the optional `attachments` field on a
  message, exactly as you described it. Sending it never causes a 422; a message with no `attachments`
  behaves exactly as it does today.
- For each `attachments[].type == "audio"` entry: we `GET` the `url`, send the audio to OpenAI's Whisper
  API for transcription, and give the model the transcribed text as that message's content. Any other
  `type` is ignored, as you asked.
- **We resolve audio on every message in the history you send, not only the newest one** — so "text,
  then a voice note, then text" (your test case 3) reads correctly, including a voice note from earlier
  in the chat if it's still inside the 40-message window you send.
- **Caching by `id`:** we cache the transcript keyed on `attachments[].id` (never the URL, since you
  re-sign it every call). A retry with the same `request_id`, or the same note reappearing later in the
  history window, is never re-downloaded or re-transcribed.
- **Can't read it → never guesses.** A download failure, a timeout, or a note Whisper can't transcribe
  (silence, corrupt file) is marked internally as unreadable; Bucky never answers as if it heard
  something it didn't. In practice this plays out as the model asking the customer to type it, or
  returning `handoff: true` — same `handoff`/`handoff_reason` fields you already read today, no new
  field to handle.
- **Timeout budget:** download capped at 20s, transcription capped at 30s — both inside your 60s
  `BUCKY_TIMEOUT_MS`, leaving the rest of the budget for the model's own reply.
- **Privacy:** we never log the attachment `url` (only the opaque `id`), and we don't persist the audio
  file itself — only the transcript, cached under the same TTL as the rest of a session's data.

## One thing to confirm with you: Whisper is OpenAI's API

Transcription goes through **OpenAI's Whisper API** (we already hold an `OPENAI_API_KEY` for RAG
embeddings; this reuses it). That means the audio bytes — the customer's actual voice — leave our
server and go to OpenAI for the few seconds it takes to transcribe. If that needs sign-off from your
side (data-processing agreement, residency, retention policy) for customer voice data, flag it before
we flip this on in production. We do not currently send audio anywhere else, and OpenAI's API does not
train on API inputs under their standard terms, but you should verify that against your own compliance
requirements rather than take our word for it.

## Mime types

We pass whatever `mime_type` you send straight to Whisper (falling back to the response's
`Content-Type` header if you send `null`, same as your doc). Whisper accepts the formats you listed —
`audio/ogg` (opus), `audio/mpeg`, `audio/mp4`, `audio/aac`, `audio/amr` — so no format translation is
needed on either side.

## Rollout — your §5 test plan

We're ready for your staging test whenever you set `BUCKY_ACCEPTS_AUDIO=true` there:

1. Voice note mid-chat → Bucky answers what was said.
2. Chat opening with a voice note → Bucky answers.
3. Unclear/silent note → Bucky asks the customer to type, or hands off.
4. Text → voice note → text → each turn makes sense.

Nothing on our side is gated by `BUCKY_ACCEPTS_AUDIO` — that flag only controls whether *you* send
`attachments`, so there's no config to coordinate before your staging test beyond your own flag.

## Open question for you

Your doc's size/timing numbers (1–2s S3 copy, 1hr URL expiry, 40-message window) all line up with what
we built. The only thing we need from you before a production flip: confirmation on the OpenAI point
above.

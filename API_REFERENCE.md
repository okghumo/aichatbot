# API Reference — Bucky Backend

Generated: 2026-12-31. Source of truth is the code; this file documents every HTTP route the
FastAPI app serves as of this date. For deep contracts on individual endpoints see
[CHAT_API.md](CHAT_API.md), [CHAT_CONNECT.md](CHAT_CONNECT.md), [FOLLOWUP_CRM.md](FOLLOWUP_CRM.md),
[FOLLOWUP_V2_CRM.md](FOLLOWUP_V2_CRM.md) and [VOICE_NOTES_CRM.md](VOICE_NOTES_CRM.md) — this doc is
the index across all of them plus the routes those files don't cover (admin prompts/offers).

All routes are plain HTTP (JSON or SSE). There are no WebSocket endpoints. The app is defined in
[backend/app/main.py](backend/app/main.py), which mounts five sub-routers:
[crm_chat.py](backend/app/crm_chat.py), [followup.py](backend/app/followup.py),
[followup_v2.py](backend/app/followup_v2.py), [feedback.py](backend/app/feedback.py),
[admin_prompts.py](backend/app/admin_prompts.py) and [admin_offers.py](backend/app/admin_offers.py).

## Auth summary

There are **three independent keys**, each guarding a different slice of the API — never assume one
key works for another's routes:

| Key (env var) | Guards | Header accepted | Unconfigured behavior |
|---|---|---|---|
| `CHAT_API_KEY` | `/api/v2/*` (chat, followup, followup/v2, feedback) | `Authorization: Bearer <key>` | key is optional; on the public `/api/chat` it only unlocks the WhatsApp persona/channel, it isn't required |
| `ADMIN_API_KEY` | `/api/admin/prompts/*`, `/api/admin/feedback/*`, `/api/admin/offers/*` | `Authorization: Bearer <key>` **or** `x-crm-bucky-api-key: <key>` (raw, no "Bearer") | `503 Admin API not configured` |
| `DASHBOARD_API_KEY` | `/api/admin/session-summaries*` | `Authorization: Bearer <key>` | `503 Dashboard API not configured` |

`/api/chat`, `/api/chat/attachments`, `/api/session/user-info` and `/api/health` are unauthenticated
(public website surface) — the backend's `RateLimitMiddleware` (per-IP sliding window) is the only
protection there.

If `CHAT_API_KEY` is set and `DOCS_ENABLED` isn't explicitly on, `/docs`, `/redoc` and
`/openapi.json` are disabled — the assumption is a trusted gateway in front, not a publicly browsable
schema.

---

## Public website chat (`backend/app/main.py`)

### `GET /api/health`
Liveness/readiness probe. No auth.
**Returns:** `{"status": "ok", "model": <LLM_MODEL>, "commit": <GIT_SHA>, "branch": <GIT_BRANCH>}` —
commit/branch come from build-time env vars baked into the image.

### `POST /api/chat`
The core endpoint: streams a chat completion as **Server-Sent Events**. Open to the public
website — no key required. Body: `ChatRequest` (messages, optional `session_id`, optional
`channel`). `session_id` resolves as: body value → `session_id` cookie → a freshly generated UUID,
and is always set back as an `httponly`, `samesite=lax` cookie (Secure flag follows the request's
own scheme, so it needs `--proxy-headers` behind a TLS-terminating proxy).
A valid `CHAT_API_KEY` on this route doesn't gate access — it only unlocks the WhatsApp
persona/format via `channel`, since an anonymous web caller can't opt into that on its own.
Business logic lives in `app.llm.stream_chat_response` (system-prompt injection, tool-calling
loop, RAG retrieval, then the streamed final answer).

### `POST /api/session/user-info`
Stores captured contact info (name/phone/email) against a session in Redis, so a lead captured
mid-chat survives a reload. Body: `UserInfoRequest`. No auth beyond requiring a `session_id`.

### `POST /api/chat/attachments`
Upload pipeline for images/files referenced from a later `/api/chat` call. **Multipart**, not
JSON (base64 would inflate size ~33% and break the text-length cap on `ChatMessage.content`).
Validates content-type, runs a ClamAV scan via `clamd` (fails *closed* if clamd is unreachable),
then extracts content (`.docx` via `python-docx` + `defusedxml`, hardened against XXE). Returns
`AttachmentUploadResponse` with an `attachment_id` to pass into `ChatMessage.attachment_ids`.

### `GET /api/admin/session-summaries`
Pull endpoint for the employee dashboard. Lists LLM-generated structured summaries of **idle**
sessions (produced by the idle-scan loop in `app/dashboard.py`). Optional `?since=<ISO8601>`
filter. **Guarded by `DASHBOARD_API_KEY`**, not `ADMIN_API_KEY` — don't conflate the two despite
both living under `/api/admin/`.

### `GET /api/admin/session-summaries/{session_id}`
One session's summary. `404` if that session hasn't been idle-summarized yet or is unknown.
Same `DASHBOARD_API_KEY` guard.

---

## CRM-facing chat v2 (`backend/app/crm_chat.py`)

Same brain as `/api/chat` (`stream_chat_response`), different contract: always requires
`CHAT_API_KEY`, machine-readable handoff/session-cap flags, WhatsApp strikethrough-price
formatting, emoji limiting, and `request_id`-based idempotency so a CRM retry never re-runs tools
or re-reacts to a message. Contract doc: `CHAT_API.md`.

### `POST /api/v2/chat`
Non-streaming JSON version. Body: `ChatRequest` (now with `request_id` for idempotency). Replays
of the same `(session_id, request_id)` return the cached `ChatV2Response` with an
`Idempotency-Replayed: true` header instead of re-running the model; a concurrent in-flight retry
gets `409`. Response fields include `reply`, `messages` (reply split into WhatsApp-sized bubbles),
`handoff` / `handoff_reason`, `session_capped`, `error`, `response_id`.

### `POST /api/v2/chat/stream`
Same answer, streamed as SSE so a gateway can show progress sooner. Frames: `{"status": ...}`
while tools run, `{"delta": ...}` raw text chunks, and one final `{"done": true, ...}` carrying
the same fields as the JSON endpoint's `ChatV2Response`. No idempotency here — use the JSON
endpoint when replay protection matters.

---

## Follow-up nudges (`backend/app/followup.py`, `backend/app/followup_v2.py`)

The CRM owns the clock (WhatsApp's 24h free-text window, handoff state, opt-outs); it calls these
when a timer fires to get the *text* of a nudge for a chat where the customer went quiet.
Schedule is `FOLLOWUP_SCHEDULE_MINUTES` (default 15 and 360 minutes after the bot's last message).
Both require `CHAT_API_KEY`. Contracts: `CHAT_API.md` §12.9a (v1) and §12.9c (v2).

### `POST /api/v2/followup`
Body: `FollowupRequest` (chat so far, `attempt` number, `session_id`). Returns `FollowupResponse`:
`send` (false if opted out, sequence finished, customer already replied, etc. — with
`skip_reason`), the drafted `text`, `template_required` (true once the gap would exceed WhatsApp's
24h window, meaning the CRM must send an approved template instead of free text), and
`next_in_minutes`.

### `POST /api/v2/followup/v2`
Same business rules (reused from `followup.py`, not duplicated), shorter/more personal copy:
max two sentences, opens with the customer's first name if known (`customer_name` param or
something they gave earlier — never guessed), introduces the WhatsApp persona once if no name is
known at all, references the specific activity already discussed when clear. Same
`FollowupResponse` shape.

---

## Feedback intake (`backend/app/feedback.py`)

### `POST /api/v2/feedback`
Receives **already-approved** CRM feedback on a past Bucky reply (a super admin approves on the
CRM side before this is ever called — no LLM work happens on receipt). Requires `CHAT_API_KEY`.
Body: `FeedbackIn` — `feedback_id` (idempotency key), `flagged` (which message), `feedback`
(`category`, `expected_reply`, optional `note`), `bucky` (session/request ids), full `transcript`.
On receipt: validates (422 with field-level errors on failure), enforces size caps
(`FEEDBACK_MAX_BYTES`, `FEEDBACK_MAX_MESSAGES`), scrubs customer PII (drops `name`, masks `phone`
e.g. `91886xxxxxx03`), and stores durably in SQLite. **Idempotent on `feedback_id`** — a retry
gets the same `ref` back with `duplicate: true`. Storage failures return `503` so the CRM retries.
This is the intake half of the feedback loop; `app/feedback_proposer.py` turns stored feedback
into *draft* prompt edits separately (never auto-applied).

---

## Admin — prompt review (`backend/app/admin_prompts.py`, prefix `/api/admin`)

Internal review surface for the feedback-driven prompt-editing loop: see drafts proposed from
customer feedback, approve/reject them, or roll a live prompt back to an older version. **Guarded
by `ADMIN_API_KEY`** (its own key — distinct from `CHAT_API_KEY` and `DASHBOARD_API_KEY`).

### `GET /api/admin/prompts`
Lists each editable prompt (knowledge base, WhatsApp persona/style) with its live version
(who/when) and up to `PROMPT_HISTORY_KEEP` old versions with days left before they age out.

### `GET /api/admin/prompts/drafts`
Lists pending (or `?status=`-filtered) draft edits, each with a unified diff against the current
live version and a `stale` flag if the live prompt has moved since the draft was based on it.

### `POST /api/admin/prompts/drafts/{draft_id}/approve`
Body: `Decision` (`by`, who's deciding — kept in the audit trail). Promotes a draft to live;
returns the new `version` number.

### `POST /api/admin/prompts/drafts/{draft_id}/reject`
Body: `Decision`. Marks a draft rejected; it never goes live.

### `POST /api/admin/prompts/{name}/rollback/{history_id}`
Body: `Decision`. Restores an older version of a named prompt as live.

### `POST /api/admin/feedback/propose`
Runs the feedback→draft proposer once, on-demand, over newly received feedback (it also runs on a
timer when `PROPOSER_ENABLED`). Returns how many items were `processed`.

### `GET /api/admin/feedback/stats`
Returns feedback counts grouped by status and the count of currently pending drafts.

---

## Admin — offers (`backend/app/admin_offers.py`, prefix `/api/admin/offers`)

CRM-facing API to create/edit/switch off the dynamic promotional offers the chatbot can mention in
conversation. Same `ADMIN_API_KEY` guard as the prompt-review routes above (imports `_auth`
directly from `admin_prompts.py` — one check, not a duplicate).

### `GET /api/admin/offers`
Lists offers. Optional `?status=` filter: `running | starts_later | ended | switched_off`
(422 if any other value is passed); omit for all.

### `POST /api/admin/offers`
Body: `OfferIn` (`name`, `body`, `price_text`, `destination`, `tags`, `starts_at`/`ends_at`,
`terms`, `booking_info`, `by`). Creates a new offer; `422` on validation failure from the store.

### `GET /api/admin/offers/{offer_id}`
Fetches one offer. `404` if it doesn't exist.

### `PUT /api/admin/offers/{offer_id}`
Body: `OfferIn`. Full update of an existing offer's content.

### `POST /api/admin/offers/{offer_id}/active`
Body: `ActiveIn` (`active: bool`, `by`). Switches an offer on/off **without touching its
content** — reversible, nothing is deleted.

### `GET /api/admin/offers/{offer_id}/history`
Returns the offer's change history (for diffing / rollback candidates).

### `POST /api/admin/offers/{offer_id}/rollback/{history_id}`
Body: `RollbackIn` (`by`). Restores an older version of the offer from its history.

---

## Full endpoint index

| Method | Path | Auth | File |
|---|---|---|---|
| GET | `/api/health` | none | `main.py` |
| POST | `/api/chat` | none (key optional, unlocks WhatsApp channel) | `main.py` |
| POST | `/api/session/user-info` | none | `main.py` |
| POST | `/api/chat/attachments` | none | `main.py` |
| GET | `/api/admin/session-summaries` | `DASHBOARD_API_KEY` | `main.py` |
| GET | `/api/admin/session-summaries/{session_id}` | `DASHBOARD_API_KEY` | `main.py` |
| POST | `/api/v2/chat` | `CHAT_API_KEY` | `crm_chat.py` |
| POST | `/api/v2/chat/stream` | `CHAT_API_KEY` | `crm_chat.py` |
| POST | `/api/v2/followup` | `CHAT_API_KEY` | `followup.py` |
| POST | `/api/v2/followup/v2` | `CHAT_API_KEY` | `followup_v2.py` |
| POST | `/api/v2/feedback` | `CHAT_API_KEY` | `feedback.py` |
| GET | `/api/admin/prompts` | `ADMIN_API_KEY` | `admin_prompts.py` |
| GET | `/api/admin/prompts/drafts` | `ADMIN_API_KEY` | `admin_prompts.py` |
| POST | `/api/admin/prompts/drafts/{draft_id}/approve` | `ADMIN_API_KEY` | `admin_prompts.py` |
| POST | `/api/admin/prompts/drafts/{draft_id}/reject` | `ADMIN_API_KEY` | `admin_prompts.py` |
| POST | `/api/admin/prompts/{name}/rollback/{history_id}` | `ADMIN_API_KEY` | `admin_prompts.py` |
| POST | `/api/admin/feedback/propose` | `ADMIN_API_KEY` | `admin_prompts.py` |
| GET | `/api/admin/feedback/stats` | `ADMIN_API_KEY` | `admin_prompts.py` |
| GET | `/api/admin/offers` | `ADMIN_API_KEY` | `admin_offers.py` |
| POST | `/api/admin/offers` | `ADMIN_API_KEY` | `admin_offers.py` |
| GET | `/api/admin/offers/{offer_id}` | `ADMIN_API_KEY` | `admin_offers.py` |
| PUT | `/api/admin/offers/{offer_id}` | `ADMIN_API_KEY` | `admin_offers.py` |
| POST | `/api/admin/offers/{offer_id}/active` | `ADMIN_API_KEY` | `admin_offers.py` |
| GET | `/api/admin/offers/{offer_id}/history` | `ADMIN_API_KEY` | `admin_offers.py` |
| POST | `/api/admin/offers/{offer_id}/rollback/{history_id}` | `ADMIN_API_KEY` | `admin_offers.py` |

22 endpoints total. No WebSocket routes.

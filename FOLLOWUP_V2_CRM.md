# WhatsApp follow-ups v2: guide for the CRM developer

> **Note on the URL:** the two "v2"s in `/api/v2/followup/v2` mean different things. The first
> (`/api/v2/...`) is the chat API generation — shared with every other endpoint in this system,
> including the still-live `/api/v2/followup`. The second (`.../v2`) is this specific
> follow-up endpoint's own variant. They are unrelated; don't confuse the plain
> `/api/v2/followup` (still live, documented in `FOLLOWUP_CRM.md`) with this one.

`POST /api/v2/followup/v2` is a **separate, additional** endpoint — it does not replace
`POST /api/v2/followup`. Both exist and both work; you choose which one to call. Everything
about timers, customer state, opt-out tracking, the 24-hour WhatsApp window and schedule
rules is **identical** to v1 and documented in [`FOLLOWUP_CRM.md`](FOLLOWUP_CRM.md) — read
that first (Parts 1 and the "What can go wrong" table apply unchanged). This doc covers only
what is different: the message itself, the one new request field, and the exact contract.

**Two rules from `FOLLOWUP_CRM.md` matter even more here, so we restate them:**
- **No rate limiting beyond a shared per-key cap** — same as v1, this endpoint has no
  per-customer or per-call throttle of its own; cap your own call volume (see
  `FOLLOWUP_CRM.md` §6 "Recommended limits" and §2 rule 6 on locking per (chat, attempt)).
- **If you run v1 and v2 side by side** (e.g. during a gradual switch-over), make sure your
  per-(chat, attempt) send-lock key does **not** include which endpoint you called. Lock by
  `session_id` + `attempt` only — v1 and v2 are not mutually exclusive for the same attempt,
  so an endpoint-specific lock key could let both fire for the same customer.
- **Rule 7 from `FOLLOWUP_CRM.md` ("store the follow-up in the history as an assistant
  message and include it next time") is how v2 knows not to introduce itself twice.** There is
  no separate server-side memory of who it already greeted — it only avoids repeating its
  "I'm {persona} from the bucketlistt team" intro because it can see its own earlier reply in
  the `messages` you send back on the next call. Skip that rule and it will reintroduce itself
  every attempt.

## What's different from v1

| | v1 (`/api/v2/followup`) | v2 (`/api/v2/followup/v2`) |
|---|---|---|
| Message length | ~1 line, under 150 characters | **At most 2 short sentences** |
| Greeting | No name used | **Uses the customer's first name** if known |
| No name known | Just asks the question | **Introduces itself** once as "{persona} from the bucketlistt team" (varies the wording, never repeats the intro twice in one chat) |
| Last attempt | Gracious close, no question (same as v1 always does) | Same: no question on the final attempt |
| New request field | — | `customer_name` (optional) |
| New error value | — | `too_long` |
| Everything else (auth, schedule, opt-out/booked/handoff checks, 24h window, skip reasons) | same | same |

## Authentication — no new key needed

**Reuses your existing `CHAT_API_KEY`.** This is the same key you already send to
`/api/v2/chat`, `/api/v2/followup` and `/api/v2/feedback` — there is no separate key for v2,
and you do not need to request or configure a new one.

```
Authorization: Bearer <CHAT_API_KEY>
Content-Type: application/json
```

- Missing or wrong key → `401 Unauthorized`.
- `CHAT_API_KEY` not configured on the server at all → `503` (tells you the feature is off,
  not that your key is wrong).
- Same key works on every `/api/v2/*` endpoint — nothing endpoint-specific to rotate or manage.

*(Why reuse it rather than issue a new one: v2 is called by the same system, with the same
trust level, for the same purpose as v1 — a second key would add an operational burden with
no security benefit.)*

## Endpoint

```
POST /api/v2/followup/v2
```

Same base URL as `/api/v2/chat`.

## Request

Identical to v1's request body, **plus one new optional field**: `customer_name`.

```json
{
  "session_id": "wa-test-1",
  "attempt": 1,
  "opted_out": false,
  "booked": false,
  "human_handoff": false,
  "customer_name": "Rohit",
  "messages": [
    {"role": "user", "content": "Hi! I want to do bungee (DL)"},
    {"role": "assistant", "content": "Nice! 85m ya 111m, kaunsa dekhna hai?"},
    {"role": "user", "content": "111m, Sunday ko"},
    {"role": "assistant", "content": "Perfect, kitne log honge?"},
    {"role": "user", "content": "3 log"},
    {"role": "assistant", "content": "Done, 3 log Sunday ko."}
  ]
}
```

If you don't have a name for this customer, just omit the field (or send `null`):

```json
{
  "session_id": "wa-test-2",
  "attempt": 1,
  "opted_out": false,
  "booked": false,
  "human_handoff": false,
  "messages": [
    {"role": "user", "content": "bungee price?"},
    {"role": "assistant", "content": "Splash 85m is ₹2,200. Which date?"}
  ]
}
```

| Field | Required | Rules |
|---|---|---|
| `messages` | yes | Same as v1 — 1 to 200, oldest first, send the last 30. |
| `attempt` | yes | Same as v1 — 1 = first follow-up, 1 to 20. |
| `session_id` | recommended | Same as v1, at most 128 characters. |
| `opted_out`, `booked`, `human_handoff` | send them | Same as v1 — see [`FOLLOWUP_CRM.md`](FOLLOWUP_CRM.md) §1 for what sets each one. |
| `customer_name` | **new, optional** | The customer's name **if you already have it** (e.g. their saved WhatsApp contact name in your CRM). Max 60 characters. Send the full name or just the first name — only the first word is used either way. Garbage, a placeholder ("Unknown", "N/A", "Customer"), or anything that isn't a plausible name is silently ignored; it never causes an error. |

**You don't have to supply `customer_name` for personalization to work at all.** If you omit
it, the model will still use the customer's own first name if they introduced themselves
earlier in the chat (e.g. "Hi I'm Priya, I want to..."). `customer_name` is only for the case
where *you* know the name but the customer never typed it — it's a quality improvement, not a
requirement.

## Response (HTTP 200)

Identical shape to v1's response. Every field is always present.

**Name known, send it:**

```json
{
  "send": true,
  "reply": "Hi Rohit, how are you? Have you decided on the 111m jump for Sunday?",
  "attempt": 1,
  "total": 2,
  "template_required": false,
  "next_in_minutes": 345,
  "skip_reason": null,
  "handoff_reason": null,
  "error": null
}
```

**No name known, send it:**

```json
{
  "send": true,
  "reply": "Hi, I'm Prachi from the bucketlistt team. Have you decided on the bungee jump yet?",
  "attempt": 1,
  "total": 2,
  "template_required": false,
  "next_in_minutes": 345,
  "skip_reason": null,
  "handoff_reason": null,
  "error": null
}
```

(Both `reply` values above are illustrations — the exact wording is written fresh every time,
and the no-name intro's phrasing varies call to call, and is skipped entirely on a later
attempt in the same chat if it already introduced itself once.)

**Do not send** (same `skip_reason` values as v1 — see [`FOLLOWUP_CRM.md`](FOLLOWUP_CRM.md) §12.9a):

```json
{
  "send": false,
  "reply": "",
  "attempt": 2,
  "total": 2,
  "template_required": false,
  "next_in_minutes": null,
  "skip_reason": "needs_human",
  "handoff_reason": "payment_issue",
  "error": null
}
```

**Model failure or draft too long after one rewrite attempt:**

```json
{
  "send": false,
  "reply": "",
  "attempt": 1,
  "total": 2,
  "template_required": false,
  "next_in_minutes": 345,
  "skip_reason": null,
  "handoff_reason": null,
  "error": "too_long"
}
```

| Field | Meaning |
|---|---|
| `send` | The only field that decides whether to send — same rule as v1. |
| `reply` | The message text — at most 2 short sentences. |
| `attempt` / `total` | Same as v1. |
| `next_in_minutes` | Same as v1. |
| `template_required` | Same as v1 — due 23h+ after Bucky's last message. |
| `skip_reason` | Same values and order as v1 (`opted_out`, `booked`, `needs_human`, `sequence_finished`, `no_customer_message`, `customer_replied`). |
| `handoff_reason` | Same as v1. |
| `error` | `followup_failed`, `empty_reply`, `repeated_question` (same as v1), **or `too_long`** (new — the draft ran over 2 sentences even after one rewrite). Any `error` means: send nothing, retry the same attempt once, a few minutes later. |

## Other statuses

Same as v1: `401` (missing/wrong key), `422` (invalid body — e.g. `customer_name` over 60
characters, or the same message/attempt validation as v1), `503` (`CHAT_API_KEY` not configured).

## Quick checklist for switching a CRM flow from v1 to v2

1. Change the URL from `/api/v2/followup` to `/api/v2/followup/v2`. Same header, same key.
2. Optionally start sending `customer_name` when you have it — pass the WhatsApp contact's
   saved display name as-is; the backend extracts and validates the first name itself.
3. Handle the new `error: "too_long"` value the same way you already handle `followup_failed` /
   `repeated_question` (send nothing, retry once later).
4. Everything else — timers, state tracking, opt-out handling, quiet hours, the 24-hour window,
   feedback reporting — is unchanged. No other code on your side needs to change.

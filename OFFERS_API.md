# Bucky offers API: how the CRM pushes live offers to the chatbot

**For:** the bucketlistt CRM team (the developer building the Offers dashboard screen)
**Status:** built and running in the backend, not yet merged to `main` (branch `feat/ai-suggested-prompt-changes`). Not yet pushed live to the server — this document describes what exists in code, ready for you to build against once it is deployed.

**Base URL:** the same host as `/api/v2/chat` and `/api/v2/feedback` (`{BUCKY_API_URL}`).

---

## 1. What this is, in plain terms

Today, Bucky's one "festive offer" lives in a file that is baked into the server's Docker image. Every time the server is rebuilt, that file resets — nothing the CRM could push would survive a redeploy or a restart.

This API replaces that file with a database table that **does** survive restarts and redeploys (it's the same database file the chatbot's editable prompts already live in, on a permanent disk volume). When your dashboard's "Add offer" / "Save" button calls this API, the offer is written straight into that table and is live for Bucky **immediately** — no deploy, no restart, no one on our side has to do anything.

Every write also keeps the previous version of that offer, so a mistake (wrong price, typo) can be undone with the rollback endpoint instead of needing to re-type the whole thing.

**What this version does NOT do yet:** it does not yet change how Bucky decides *when* to mention an offer in a conversation — that wiring (matching an offer's `tags` to the activity a customer is asking about) is the next piece of work, described briefly in section 8. This document only covers the API your dashboard talks to.

---

## 2. Authentication

- `Authorization: Bearer <key>` — **a different key from the one `/api/v2/chat` and `/api/v2/feedback` use.** Ask us for this one specifically; it is the same key that already guards our internal prompt-editing endpoints (`/api/admin/prompts/*`). On your side, store it under whatever variable name your own system already uses (e.g. `ADMIN_API_KEY`) — the name is yours to pick, only the value has to match ours exactly.
- Also accepted, as an alias: `x-crm-bucky-api-key: <key>` — the same key, raw, no `Bearer ` prefix. Use whichever your integration already sends; both are checked on every request and either one is enough.
- `Content-Type: application/json`, UTF-8, on every `POST`/`PUT`.
- If the key is missing or wrong: `401 {"detail": "Unauthorized"}`.
- If our server has no admin key configured at all (should never happen in production): `503`.

---

## 3. The shape of one offer

This is the object every endpoint below sends and receives. Field-by-field:

| Field | Type | Required? | Meaning | Example / allowed values |
|---|---|---|---|---|
| `id` | string | *(server-generated — never send this on create)* | A short permanent slug Bucky assigns when the offer is created. You use it afterwards to edit/switch off/roll back this exact offer. | `"bungee-rafting-combo-a1b2c3"` |
| `name` | string, 1–200 chars | **yes** | What your team calls it — matches the "Name" field in your dashboard screenshot. Shown nowhere to the customer by itself; it's for your own reference and ours. | `"₹2,500 Bungee Combo"` |
| `body` | string, 1–4,000 chars | **yes** | "What the customer gets" — the actual offer text, exactly as Bucky should be able to quote it. Matches your rich-text box. Markdown/WhatsApp formatting (`*bold*`, line breaks) is fine, it's passed through as-is. | `"*54M or 85M Bungee* + *12 km River Rafting FREE*\n- Bungee video included\n- Transport from Rishikesh"` |
| `price_text` | string, ≤200 chars | no (default `""`) | The headline price, matches your "Price" field. Shown alongside `body`. | `"₹2,500 per person"` |
| `destination` | string, ≤200 chars | no (default `""`) | Matches your "Destination" dropdown. Leave blank/omit for "Any". Free text for now (not validated against a fixed list). | `"Rishikesh"` or `""` for Any |
| `tags` | array of strings, ≤20 items | no (default `[]`) | **The trigger.** Which activity or activities this offer is about — these are matched against the activity the customer is asking about. Lowercased and de-duplicated automatically, so casing doesn't matter. **Leave empty for a blanket/global offer** (the "show this no matter what activity is asked about" kind, like today's single festive offer). | `["bungee", "rafting"]`. Use the same words used elsewhere for that activity, e.g. `"bungee"`, `"rafting"`, `"paragliding"`, `"zipline"`, `"camping"`. |
| `starts_at` | string, `YYYY-MM-DD`, or omit/`null` | no | First day the offer is live (inclusive). Omit for "already running, no start date." | `"2026-12-20"` |
| `ends_at` | string, `YYYY-MM-DD`, or omit/`null` | no | Last day the offer is live (inclusive). Omit for "runs indefinitely until someone switches it off." | `"2027-01-05"` |
| `terms` | string, ≤2,000 chars | no (default `""`) | Matches your "Terms" box. Not shown to the customer directly today, kept for your records / future use. | `"Weekdays only\nBook 24 hours ahead\nNot valid with other offers"` |
| `booking_info` | string, ≤2,000 chars | no (default `""`) | Matches your "How it's booked" section. Same as `terms` — stored, not yet surfaced to the customer automatically. | `"Reply BOOK or call 9286136741"` |
| `by` | string, 1–100 chars | no (default `"crm"`) | Who made this change — for the audit trail / history view. Pass the agent's name if you have it. | `"Annu"` |
| `status` | string | *(server-computed, read-only, never send this)* | Only appears in responses. One of `running`, `starts_later`, `ended`, `switched_off` — see section 4. | — |
| `active` | boolean | *(server-managed, see section 6 — not part of create/update)* | Whether the offer is manually switched on. | `true` / `false` |
| `created_at`, `updated_at`, `updated_by` | string / string | *(server-set, read-only)* | Timestamps (UTC, ISO 8601) and who last touched it. | — |

Any field you don't recognize in a response (there are none planned, but if we add one later) should simply be ignored by your dashboard, same convention as `/api/v2/feedback`.

---

## 4. How `status` is decided (you never set this directly)

`status` is never stored — it's worked out fresh every time you ask, from today's date and the `active` flag. This is exactly what lets a Christmas offer turn itself off automatically on the day after Christmas, with nothing for anyone to remember:

| `status` | Means | How it's computed |
|---|---|---|
| `switched_off` | Someone (a person, via the API in section 6) turned it off. Always wins over the dates. | `active == false` |
| `starts_later` | It's before `starts_at`. | `active == true` and today `< starts_at` |
| `ended` | It's after `ends_at`. | `active == true` and today `> ends_at` |
| `running` | None of the above — it's live right now. | `active == true` and today is inside the window (or there is no window) |

This maps directly onto the tabs in your screenshot (`All / Running / Starts later / Ended / Switched off`) — `GET /api/admin/offers?status=running` gives you exactly the "Running" tab's contents, for example.

---

## 5. Endpoints

### 5.1 `POST /api/admin/offers` — create a new offer

What it does: inserts a new offer, generates its `id`, returns the full object. This is your dashboard's "Add offer" button.

**Request:**
```bash
curl -s -X POST "$BUCKY_API_URL/api/admin/offers" \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{
    "name": "₹2,500 Bungee Combo",
    "body": "*54M or 85M Bungee* + *12 km River Rafting FREE*\n- Bungee video included\n- Transport from Rishikesh",
    "price_text": "₹2,500 per person",
    "destination": "Rishikesh",
    "tags": ["bungee", "rafting"],
    "starts_at": "2026-12-20",
    "ends_at": "2027-01-05",
    "terms": "Weekdays only\nBook 24 hours ahead\nNot valid with other offers",
    "booking_info": "Reply BOOK or call 9286136741",
    "by": "Annu"
  }'
```

**Response — `200`:**
```json
{
  "id": "2-500-bungee-combo-f3a9c1",
  "name": "₹2,500 Bungee Combo",
  "body": "*54M or 85M Bungee* + *12 km River Rafting FREE*\n- Bungee video included\n- Transport from Rishikesh",
  "price_text": "₹2,500 per person",
  "destination": "Rishikesh",
  "tags": ["bungee", "rafting"],
  "starts_at": "2026-12-20",
  "ends_at": "2027-01-05",
  "terms": "Weekdays only\nBook 24 hours ahead\nNot valid with other offers",
  "booking_info": "Reply BOOK or call 9286136741",
  "active": true,
  "status": "starts_later",
  "created_at": "2026-11-28T10:15:00+00:00",
  "updated_at": "2026-11-28T10:15:00+00:00",
  "updated_by": "Annu"
}
```

**Errors:**
| Status | When |
|---|---|
| `422 {"detail": "name is required"}` | `name` missing/blank |
| `422 {"detail": "body is required"}` | `body` missing/blank |
| `422 {"detail": "starts_at must be a YYYY-MM-DD date"}` | a date field isn't a valid date |
| `422 {"detail": "starts_at must not be after ends_at"}` | the window is backwards |
| `422` (FastAPI validation) | a field is the wrong type, or over its length limit (section 3) |

### 5.2 `PUT /api/admin/offers/{id}` — edit an existing offer

What it does: replaces the offer's content (every field in section 3 except `id`/`active`/timestamps) and **moves the old version into its history** so it can be rolled back later. Same body shape and validation as create. This is your "Save" button on an existing offer.

```bash
curl -s -X PUT "$BUCKY_API_URL/api/admin/offers/2-500-bungee-combo-f3a9c1" \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{"name": "₹2,500 Bungee Combo", "body": "Updated text...", "tags": ["bungee", "rafting"], "by": "Annu"}'
```

Returns the updated offer, same shape as 5.1. `404 {"detail": "no such offer"}` if `{id}` doesn't exist.

**Note:** `PUT` is a full replace, not a patch — send every field you want kept, not just the one you changed (same convention as most REST update endpoints; leaving a field out resets it to its default, e.g. blank `price_text`).

### 5.3 `GET /api/admin/offers` — list offers (for your dashboard's table/tabs)

Optional query param `?status=running` (or `starts_later` / `ended` / `switched_off`) filters to one tab; omit it to get everything, newest-updated first.

```bash
curl -s "$BUCKY_API_URL/api/admin/offers?status=running" \
  -H "Authorization: Bearer $ADMIN_API_KEY"
```
```json
{ "offers": [ { "id": "...", "name": "...", "status": "running", "...": "..." } ] }
```
`422` if `status` is anything other than the four values above.

### 5.4 `GET /api/admin/offers/{id}` — one offer

```bash
curl -s "$BUCKY_API_URL/api/admin/offers/2-500-bungee-combo-f3a9c1" \
  -H "Authorization: Bearer $ADMIN_API_KEY"
```
Same object shape as 5.1. `404 {"detail": "no such offer"}` if unknown.

### 5.5 `POST /api/admin/offers/{id}/active` — switch on/off

What it does: the "Switched off" toggle in your dashboard. **Never deletes anything** — content stays exactly as it was, only `active` (and therefore `status`) changes. Reversible any time by calling it again with the opposite value.

**Request body:**
```json
{ "active": false, "by": "Annu" }
```
`active` (boolean, required), `by` (string, optional, default `"crm"`).

```bash
curl -s -X POST "$BUCKY_API_URL/api/admin/offers/2-500-bungee-combo-f3a9c1/active" \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{"active": false, "by": "Annu"}'
```
Returns the offer with `"status": "switched_off"`. `404` if unknown.

**There is no `DELETE` endpoint on purpose** — switching off is the one-way-door-free way to retire an offer; nothing is ever permanently erased through this API.

### 5.6 `GET /api/admin/offers/{id}/history` — past versions of one offer

What it does: every version `PUT`/`rollback` has retired, most recent first — enough to show a "previous versions" panel and pick one to restore.

```bash
curl -s "$BUCKY_API_URL/api/admin/offers/2-500-bungee-combo-f3a9c1/history" \
  -H "Authorization: Bearer $ADMIN_API_KEY"
```
```json
{ "history": [
  { "id": 7, "retired_at": "2026-11-20T09:00:00+00:00", "days_left": 178,
    "name": "₹2,500 Bungee Combo", "updated_at": "2026-11-15T08:00:00+00:00" }
] }
```
- `id` here is the **history entry's** id (pass it to 5.7, not the offer's own `id`).
- `days_left` — how many days before this old version is purged for good (we keep the last 20 versions per offer, or 180 days, whichever comes first — plenty of room for an "undo").
- Only a summary (`name`, `updated_at`) is shown per entry, not the full old text — fetch-then-compare isn't built yet; rollback (5.7) restores the whole thing in one call without you needing to see it first.

### 5.7 `POST /api/admin/offers/{id}/rollback/{history_id}` — undo to a previous version

What it does: that history entry becomes live again (restoring its full content, including whatever `active`/on-off state it had at that time); the current live version is itself saved into history, so a rollback is itself undoable.

```bash
curl -s -X POST "$BUCKY_API_URL/api/admin/offers/2-500-bungee-combo-f3a9c1/rollback/7" \
  -H "Authorization: Bearer $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '{"by": "Annu"}'
```
Body: just `{"by": "..."}`, optional. Returns the restored offer (shape as 5.1). `404 {"detail": "no such offer or history entry"}` if either id is wrong.

---

## 6. Everything together: status codes

| Status | Meaning |
|---|---|
| `200` | Success — body is the offer (or `{"offers": [...]}` / `{"history": [...]}` for the list endpoints). |
| `401` | Wrong/missing `Authorization` header. Show your own "not authenticated" error; don't retry. |
| `404` | `{id}` or `{history_id}` doesn't exist. |
| `422` | The body failed validation — the `detail` says which field and why. Show it to the agent; don't retry without fixing the input. |
| `503` | Our server has no admin key configured — tell us, this shouldn't happen in production. |
| other `5xx` / timeout | Our side had a problem storing it. Safe to retry (nothing partial is written — each call is one all-or-nothing database transaction). |

There is no idempotency key on these endpoints (unlike `/api/v2/feedback`) — a `POST /api/admin/offers` retried after a timeout could create a duplicate offer. If you need retry-safety here too, tell us and we'll add a client-supplied id, same pattern as `feedback_id`.

---

## 7. Suggested order to build and test this

1. Get the admin key from us (not the chat key you already have) — store it under whatever name your own system uses.
2. Build "Add offer" against 5.1, show the returned `id` and `status` in your table.
3. Build the tab filters against 5.3 (`?status=...`).
4. Build "Edit" (5.2) and "Switch off" (5.5) on an existing row.
5. Build the history/"restore previous version" panel against 5.6 + 5.7.
6. Test the date-window behavior once: create an offer with `starts_at` next week, confirm it comes back `starts_later`; create one with `ends_at` yesterday, confirm `ended`.
7. Tell us when you're ready to go live — we'll confirm this is deployed on the production server (it currently is not) before you point the dashboard at it for real.

## 8. What's next (not part of this API, for context)

This API stores the offer; it doesn't yet decide *when* Bucky mentions it mid-conversation. The next piece of work on our side: whenever a customer asks about an activity (say, "bungee options"), we'll check this table for any `running` offer whose `tags` include that activity, and hand it to the chatbot as an optional, clearly-labeled add-on — never as a replacement for the plain price list. That part needs no changes from you; it's internal to how Bucky reads what you've already saved here.

# LLM provider switch (Bedrock / Sarvam) — status, as of 2026-12-26

Working notes for the `feature/bedrock-sarvam` branch, so this can be picked back up
without re-deriving context. Not user-facing docs — delete once the branch merges.

## Goal

Make the chatbot able to run on AWS Bedrock or Sarvam AI instead of Anthropic direct,
switchable purely via `.env` (`LLM_PROVIDER` + `LLM_MODEL`), with zero code changes per
switch. `app/llm.py` already never hardcodes a provider — this work is about making
Bedrock/Sarvam actually reachable and safe to flip to.

## What's done and verified

- **Bedrock wiring bug fixed**: `AWS_BEARER_TOKEN_BEDROCK` / `AWS_REGION_NAME` weren't
  reaching the real process environment (pydantic-settings' `env_file` only populates
  declared `Settings` fields, not arbitrary env vars) — litellm/boto3 read these two
  straight from `os.environ` by AWS convention, so they were silently never seen. Fixed
  in `app/config.py` by declaring them as fields and mirroring into `os.environ`.
- **Working Bedrock config found**: `bedrock/global.anthropic.claude-sonnet-4-6`,
  region `us-east-1` (cross-region "global." prefix). AWS also requires a one-time
  **"Model use case details" form** per account before Anthropic models on Bedrock work
  at all — separate from IAM/key validity, and separate from the (now-retired) console
  "Model access" page. This account's form is submitted and working as of 2026-12-26.
  `claude-sonnet-5-6` / `claude-haiku-5-5` on Bedrock are still blocked for this account
  with a *different* error ("not available for this account") — not pursued, sonnet-4-6
  meets the need.
- **Multilingual (GJ/MH/DL) replies pinned to Claude** regardless of `LLM_PROVIDER` —
  new `settings.multilingual_model` (default `anthropic/claude-sonnet-5-5`), same
  carve-out pattern as the existing Claude-only `web_search` tool. Wired into both
  `app/llm.py` (`_run_tool_loop`'s `model_override`) and `app/followup.py` (the
  proactive WhatsApp nudge generator). It's independently switchable too — can point
  `MULTILINGUAL_MODEL` at Bedrock/Sarvam separately from the main provider; verified
  live both ways.
- **Rate-limit research**: both Anthropic direct and Bedrock allow roughly comparable
  volume for this account — confirmed via AWS Service Quotas and live Anthropic
  response headers:
  - Anthropic direct: 13,000 req/min, 12,000,000 tokens/min (org-wide, not per key)
  - Bedrock (`claude-sonnet-4-6`, global cross-region): 10,000 req/min, 6,000,000
    tokens/min (AWS-account-wide, not per app)
  Both are **shared account/org-wide** — any other app on the same AWS account or
  Anthropic org draws from the same pool. 300-request live burst test: 0 throttling on
  either provider. Full report + raw results were sent to the user as files (not in
  the repo) — see chat history if needed again, they weren't committed.
- **Opt-in cross-provider fallback added** (`LLM_FALLBACK_MODEL` in `app/config.py`):
  if set, chat completions route through a `litellm.Router` so a rate-limited/erroring
  primary model automatically retries against the fallback model instead of failing the
  request. Off by default (blank = no behavior change). Verified live against the real
  APIs using litellm's `mock_testing_fallbacks` hook: forced the primary to fail,
  confirmed the Router genuinely completed the request on the fallback provider.
- Full end-to-end Claude-vs-Bedrock comparison (11 real test cases, varying complexity,
  3 regional languages, safety-critical/boundary cases) — parity confirmed, no behavior
  differences found. Config-only provider switching re-verified live through Docker +
  real `/api/chat` traffic in both directions.
- 572/572 backend tests pass throughout; pylint score unaffected (7.78/10, pre-existing
  warnings only, unrelated to this work).

## Current `.env` state (local dev)

`LLM_PROVIDER=anthropic`, `LLM_MODEL=anthropic/claude-sonnet-5-5` — deliberately left on
Anthropic per explicit instruction, not yet switched to Bedrock for real use.

## What's NOT done / open questions

- **Not merged anywhere.** `feature/bedrock-sarvam` has not been merged into `dev` or
  `main`. The live production server deploys only from `main` (confirmed via GitHub's
  deploy history, last successful run at commit `738fa30`); there's no dev/staging
  server provisioned at all (`deploy-dev` CI job fails cleanly — missing `DEV_EC2_*`
  secrets), so nothing from this branch has reached any real server.
- **Sarvam provider**: wired per the existing `.env.example` section, but not retested
  end-to-end in this round of work (focus was Bedrock + the multilingual/fallback
  features). Verify before relying on it.
- **Decision not yet made**: whether to actually flip production to Bedrock, keep
  Anthropic as primary with Bedrock only as the opt-in fallback, or something else.
  `LLM_FALLBACK_MODEL` is currently unset everywhere (feature exists, not turned on).
- **Other concurrent work**: another Claude Code session was found actively working on
  this same branch/repo during this work (see commit history around 2026-12-26 — a
  bundled commit got split into `83bdf3e` + `90ecb0b`, then `90ecb0b`'s transportation/
  pickup-times content was cherry-picked onto `fix/transportation-kb` off `dev`
  separately, specifically so it could reach `dev` without dragging any of this
  unmerged provider-switching code along with it). Check whether that session is still
  active and what it's done before doing anything branch-wide here again.

## To resume

1. Decide: Bedrock as primary, or Anthropic-primary-with-Bedrock-fallback
   (`LLM_FALLBACK_MODEL=bedrock/global.anthropic.claude-sonnet-4-6`)?
2. Re-run the 572 tests + a quick live sanity check (this branch may have drifted from
   `dev`/`main` since).
3. Decide whether to `merge dev into this branch` first (pick up anything merged to
   `dev` since, like the transportation KB fix) before eventually merging this branch
   forward.

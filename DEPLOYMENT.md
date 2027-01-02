# Deploy to the live server

> **Status as of this rewrite:** the reactions feature (`738fa30`) is already merged into `main`
> and already running in production (`/api/health` reports commit `c5f40fd`). `CRM_REACTIONS_URL`
> and `CRM_REACTIONS_API_KEY` are already populated in `backend/.env` on the server, and
> `REACTIONS_ENABLED` is unset — which defaults to `true` in `app/config.py`. **Reactions are live
> now**, not pending a CRM key. The old `feat/ai-suggested-prompt-changes` branch is now behind
> `main` (missing ~2000 lines/files `main` already has) — don't pull it; deploy from `main`.

## 1. SSH into the server

```bash
ssh -i ~/Downloads/bucketlistt-mumbai.pem ubuntu@13.200.58.138
```

## 2. Check what's checked out vs. what's actually running

```bash
cd ~/aichatbot && git status -sb && git log --oneline -1
curl -s https://chatbot.bucketlistt.com/api/health
```

The git checkout and the running container can disagree (the checkout is just a working copy;
the container runs whatever image was last built). Compare `commit`/`branch` from `/api/health`
against `git log` above before assuming they match.

## 3. Save the running version for rollback

```bash
docker tag ghcr.io/okghumo/aichatbot-backend:latest ghcr.io/okghumo/aichatbot-backend:before-deploy
```

## 4. Sync the checkout and pull the branch you actually mean to deploy

```bash
git checkout main
git pull --ff-only origin main
```

(Swap `main` for a feature branch only if that's genuinely what you intend to ship — check it's
*ahead* of `main`, not behind, with `git log origin/main..<branch> --oneline`.)

## 5. Check the reactions feature's live config before deploying

```bash
grep -E '^(CRM_REACTIONS_URL|CRM_REACTIONS_API_KEY|REACTIONS_ENABLED)=' backend/.env
```

If `CRM_REACTIONS_URL`/`CRM_REACTIONS_API_KEY` are populated, reactions are live (the code treats
a missing/blank URL or key as the only way it stays inert; `REACTIONS_ENABLED` defaults to `true`
in `app/config.py` when unset). Don't assume it's off — check the actual values every time.

## 6. Build and restart the backend

```bash
docker build --build-arg GIT_SHA=$(git rev-parse HEAD) --build-arg GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD) -t ghcr.io/okghumo/aichatbot-backend:latest ./backend && docker compose -f docker-compose.prod.yml up -d --no-deps backend
```

## 7. Health check: `commit` and `branch` must match step 4 (wait a few seconds if it prints nothing)

```bash
curl -s https://chatbot.bucketlistt.com/api/health
```

## 8. Confirm the new code is running (expected: above 0)

```bash
docker compose -f docker-compose.prod.yml exec backend grep -c reactions_enabled app/config.py
```

## 9. Test a follow-up

```bash
curl -s -X POST https://chatbot.bucketlistt.com/api/v2/followup -H "Authorization: Bearer $(grep '^CHAT_API_KEY=' backend/.env | cut -d= -f2-)" -H "Content-Type: application/json" -d '{"session_id":"wa-test-followup","attempt":1,"messages":[{"role":"user","content":"111m bungee, hum 3 log hain"},{"role":"assistant","content":"Perfect, kis date ka plan hai?"}]}'
```

## Rollback (only if something breaks)

```bash
docker tag ghcr.io/okghumo/aichatbot-backend:before-deploy ghcr.io/okghumo/aichatbot-backend:latest && docker compose -f docker-compose.prod.yml up -d --no-deps backend
```

## Reactions kill switch (no rebuild needed)

Reactions are already live in production. If they misbehave (wrong/weird emoji, too frequent, CRM
complaints — anything), turn the feature off without touching code or the CRM key:

```bash
ssh -i ~/Downloads/bucketlistt-mumbai.pem ubuntu@13.200.58.138
cd ~/aichatbot
sed -i 's/^REACTIONS_ENABLED=.*/REACTIONS_ENABLED=false/' backend/.env
grep -q '^REACTIONS_ENABLED=' backend/.env || echo 'REACTIONS_ENABLED=false' >> backend/.env
docker compose -f docker-compose.prod.yml up -d --no-deps backend   # restart only — no rebuild, picks up the new .env
```

(The `grep -q || echo` line matters: `REACTIONS_ENABLED` is currently **absent** from `.env` on
the server, so a plain `sed` with no match silently does nothing. Add the line if it's missing.)

To turn it back on, set `REACTIONS_ENABLED=true` and restart the same way. This is faster than a
rollback and doesn't touch the CRM key, since it's a separate switch from
`CRM_REACTIONS_URL`/`CRM_REACTIONS_API_KEY` (see `backend/.env.example`).

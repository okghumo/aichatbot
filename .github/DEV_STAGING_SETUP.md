# Dev/staging server — setup plan (not provisioned yet)

Right now there's one EC2 box, and it's production, deployed from `main` (see
[DEPLOYMENT.md](DEPLOYMENT.md)). `ci-cd.yml` now also builds and deploys the
`dev` branch, to a **second, separate** box — once that box exists. Until then
the `deploy-dev` job will run and fail cleanly at its "secrets exist" check,
same way `deploy` always has for missing prod secrets.

## Why a separate box

So a `dev` push can never touch production and a `main` push can never touch
the dev box — each deploy job is gated on its own branch ref
(`refs/heads/main` vs `refs/heads/dev`) and its own set of secrets, and
`docker-compose.prod.yml` / `docker-compose.dev.yml` pull different image
tags (`:latest` vs `:dev`). There's no shared state between them.

## When the box is ready, one-time setup

### 1. Provision it

A small EC2 instance (or any box reachable over SSH), same shape as prod:
Docker + Docker Compose installed, this repo cloned to `~/aichatbot`, and
`backend/.env` configured there (point `SYSTEM_PROMPT_FILE` / any other
per-environment value at whatever this dev box should actually serve).

### 2. Switch it to pull pre-built images, once

```bash
cd ~/aichatbot
git checkout dev
docker compose down
echo "<GITHUB_PAT>" | docker login ghcr.io -u <your-username> --password-stdin
docker compose -f docker-compose.dev.yml up -d
```

### 3. Add GitHub secrets (Settings → Secrets and variables → Actions → **Secrets**)

| Secret | Value |
|---|---|
| `DEV_EC2_HOST` | Public IP of the dev/staging box |
| `DEV_EC2_USER` | `ubuntu` |
| `DEV_EC2_SSH_KEY` | Full contents of that box's private key |

Mirrors `EC2_HOST` / `EC2_USER` / `EC2_SSH_KEY` for prod — nothing shared.

### 4. (Optional) Variable for the frontend build

| Variable | Value |
|---|---|
| `DEV_VITE_API_BASE_URL` | The dev box's backend URL, e.g. `http://<dev-ip>:8000` |

If unset, the dev frontend image builds with an empty API base URL — set this
before relying on it.

## From then on

Push to `dev` → tests run → images build as `:dev` / `:dev-<sha>` → pushed to
GHCR → `deploy-dev` SSHes into the dev box, pulls, restarts. Push to `main`
is unaffected and keeps deploying to prod exactly as before.

# Deploy webhook: their plan vs our setup

**Update 2026-12-08:** dashboard URL is `https://aidashboard.bucketlistt.com`. Our server reaches it; the webhook
answers `503` because `DEPLOY_WEBHOOK_SECRET` is not set on the dashboard yet.

Compares the dashboard team's "Deploy webhook" document with how Bucky is actually built and deployed.
Implemented, committed (`57f449d`) and deployed on 2026-12-04: Bucky skips summaries for `golden-` test
sessions, and `/api/health` reports the running `commit` and `branch`. The server scripts, the CI guard and the
webhook itself are still proposals.

**Update 2026-12-04:** the dashboard developer answered many of our questions (section 11). The dashboard's
production URL does not exist yet, because the dashboard is not deployed. The partner key and `golden-` prefix
conflict is fixed and deployed (`cb744ba`); the dashboard must send `partner-golden-` ids (section 11.1).

Checked on 2026-12-04 against Bucky's code (commit `5afb012`) and the live server. The server was running
branch `feat/ai-suggested-prompt-changes`, not `main`. The dashboard's own code
and server were **not** checked, so anything about the dashboard comes from their document.

## 1. Summary

The idea works with Bucky. The one request they describe needs no change to Bucky's chat API. Five things
need to change or be agreed first:

1. **Their trigger does not fit our deploys.** They assume CI/CD. We currently deploy a branch by hand.
2. **Test chats will look like real chats** in our session summaries.
3. **Their example script has bugs**, including a security one.
4. **A deploy is not the only thing that changes Bucky's answers.** Knowledge base, persona and offers change
   without any deploy.
5. **The server can be running any branch**, and today a push to `main` would silently replace it (section 6).

## 2. Their plan

1. Deploy finishes and the new code is serving traffic.
2. Our pipeline sends `POST https://<dashboard-host>/api/webhooks/deploy/bucky` with header
   `X-Webhook-Secret` and body `version` (required), `commit_sha`, `notes` (optional).
3. The dashboard records the version (Versions tab).
4. The dashboard re-asks its saved "golden" questions on our live chat API and shows the new answers to staff.
5. It replies `202` with `deployment` and `golden_tests` (`null` if there is no live API or no test case).

## 3. What works as they describe

| Their statement | Our side | Verdict |
|---|---|---|
| Agent id `bucky` | One backend serves WhatsApp, website chat and the partner website | Works |
| Version is any string, 1 to 100 characters | We can send the short git commit id, e.g. `5afb012` | Works |
| `commit_sha` up to 100 characters | A full git id is 40 | Works |
| Sender needs no Bucky key | Our deploy step needs only the webhook secret and the dashboard URL | Works |
| Secret is separate from other keys | It is new; it is not `CHAT_API_KEY`, `ADMIN_API_KEY`, `PARTNER_API_KEY` or `DASHBOARD_API_KEY` | Works |
| Dashboard tests our live chat API | `POST /api/v2/chat` is live and keyed with `CHAT_API_KEY` | Works, if the dashboard holds the current key |
| Call it after the new version is serving | We have `GET /api/health` and the server has `curl` and `jq` | Works, with the caveats in section 4 |
| Webhook never fails the deploy because of a bad answer | Compatible with us | Works |

## 4. Where our setup is different

### 4.1 How we deploy

| | Their assumption | Our reality |
|---|---|---|
| Trigger | CI/CD pipeline (GitHub Actions example) | Our GitHub Actions deploys **only on a push to `main`** |
| Current releases | Automatic | Branch `feat/ai-suggested-prompt-changes`, **deployed by hand** on the server; we are not merging it into `main` yet |
| Manual calls | "Don't call this from a developer's laptop or a manual curl" | Our deploy itself is manual |
| Build | Pipeline | Backend image is built on the server |

If their example is added to our GitHub Actions file today, it will **never run** for our branch releases.

**Proposed:** scripts on the server, with the webhook as the last step of the manual deploy (section 6). They run on
the server, not a laptop, and only after a real deploy. If we later release through `main`, move the call into
CI (section 7). Never have both active for the same release, or every deploy is recorded twice.

Warning: any push to `main` runs the CI deploy, which can overwrite a hand-built branch release.

### 4.2 "Live and serving" is harder to prove

- `GET /api/health` returns only `status` and the model name. It does **not** return a version or commit, so
  neither side can confirm which code is running from outside.
- Health only shows that the process is up; it does not check Redis or the live catalogue service. (Knowledge
  search has been switched off since 2026-12-04.)
- Right after a restart, health can return nothing for a few seconds. The script must retry.
- The server's git checkout does **not** prove what is running: a failed build, a rollback or a CI deploy
  leaves git and the running container different. Section 6 fixes this by writing the commit and branch into
  the image and reading them back from the running service.

### 4.3 What a golden test actually does inside Bucky

| Behaviour | Effect on testing | What is needed |
|---|---|---|
| Every chat is saved as a session, even if no `session_id` is sent (we generate one) | Test chats are stored like customer chats | Dashboard sends a recognisable id such as `golden-<random>` |
| After 15 minutes idle, each session is summarised by the AI model | Without a fix: extra cost, and test chats appear as fake conversations in `GET /api/admin/session-summaries` | **Fixed and deployed:** ids starting `golden-` (lower case) are not summarised or pushed. The dashboard must use the prefix |
| Summary push to an outside URL | `SUMMARY_WEBHOOK_URL` is **blank on the live server today**, so nothing is pushed | If it is ever set, test summaries would be pushed too |
| Same `session_id` + `request_id` within 10 minutes returns the **stored reply** | A test could show the **old, pre-deploy answer** | New `request_id` and new `session_id` on every run (or no `request_id`) |
| A session allows 25 customer messages, then returns a fixed "start a fresh chat" message without calling the model | A reused session id eventually makes tests meaningless | New `session_id` per test case per run |
| A request can succeed with HTTP `200` and still carry `error` | A failed answer could be shown as fine | Dashboard treats non-null `error` as a failed test |
| `handoff: true` with a reason | Bucky wants a person to take over; the text may be a fixed "call our booking desk" message | Show `handoff` and `handoff_reason` beside the answer |
| `session_capped: true` | Not a real answer | Show it as a failed test |
| `channel` defaults to `whatsapp` | WhatsApp persona and short style, active offers included, login/booking/payment tools blocked | Use `whatsapp`. Do not test with `web`, which has more tools, including login |
| Some questions (e.g. full price list) return a fixed text with no model call | That answer will not change with model or persona changes | Expected |
| Live prices and availability come from the catalogue at request time; the model also words replies differently each time | Answers differ between runs even with no code change | Staff compare facts and tone, not exact text |
| Up to 40 messages per request, 1 to 8000 characters each | Multi-turn tests must send the whole history | Confirm whether they support multi-turn |
| 120 requests per minute for `CHAT_API_KEY`, **shared with live CRM traffic** | A large parallel test run could take capacity from customers | Run tests one at a time |
| Failed model calls (credits, rate limit, outage) send us alert emails | A broken deploy may produce alerts from test traffic as well | Expected |

Test chats on `/api/v2/chat` do **not** create lead tickets: that tool is not offered on this endpoint.

### 4.4 Not every change to answers is a deploy

| Change | Needs deploy? | Would their golden tests run? |
|---|---|---|
| Code change | Yes | Yes, with this webhook |
| Knowledge base, WhatsApp persona or style | **No.** The live text is stored in Bucky's database. It goes live through an approved draft or `scripts/publish_prompt.py` | **No** |
| Offers added or changed | No | No |
| Prompt rollback | No | No |
| Server `.env` change (e.g. model) | Restart only | Only if someone sends the webhook |

Important: their example note, "Add bungee office location to knowledge base", would be misleading for us.
**Deploying an edited knowledge-base file does not change the live bot** if a live version already exists in
the database. It must also be published.

### 4.5 Other differences

- Bucky has no release numbers (the package version is a fixed `0.1.0`). Use the commit id as `version`.
- One backend deploy affects WhatsApp, website chat and the partner website, but the tests cover only what the
  saved questions cover.
- A frontend-only change does not change chat answers; sending the webhook for it is optional.

## 5. Problems in their document and example

| # | Problem | Why it matters | Suggested change |
|---|---|---|---|
| 1 | Example puts `${{ github.event.head_commit.message }}` directly inside the shell command | **Security risk:** a crafted commit message can run commands on the CI runner. Quotes or new lines also break the request | Pass it through an environment variable and build the body with `jq` |
| 2 | Full commit message used as `notes` | Over 500 characters gives `422`; may expose internal detail to dashboard staff | One short line, cut to 500 characters |
| 3 | `--max-time 120` | One test can take 60 seconds, so three tests can exceed it | Dashboard replies immediately and tests run in the background; until then use a longer timeout |
| 4 | `curl -sf` as a pipeline step | A dashboard problem would mark a good deploy as failed | Make the step non-blocking, but print the status |
| 5 | `202` is returned only after all tests finish | `202` normally means "accepted, still working"; long calls may be cut by a proxy | Same as #3 |
| 6 | `404` for an unknown agent is mentioned but missing from the response table | Incomplete contract | Add it |
| 7 | Retry rules do not cover timeouts, network errors or `5xx` other than `503` | A retry after a timeout adds a duplicate row and repeats all test chats | Define it; ideally ignore a repeat of the same version and commit |
| 8 | "Don't retry blindly" but no duplicate protection | Same as #7 | Same as #7 |
| 9 | "Never call manually" with no option for manual deploys | Does not fit us today | Allow a server-side deploy script |
| 10 | "No ... Bucky API key" | True for the sender only. The dashboard itself needs a working Bucky chat key | Say so |
| 11 | Example host `dashboard.internal.example` | A GitHub-hosted runner or our server cannot reach a private/internal address | Provide a reachable HTTPS URL |
| 12 | No failure detail for tests beyond "shows up as an error" | See `200` with `error` in 4.3 | Check the response body |

## 6. The server can be running any branch

### 6.1 What we found

- The server runs `feat/ai-suggested-prompt-changes` at `5afb012`. `main` is **23 commits behind** it and has
  no database-backed prompts and no partner key.
- Before `57f449d`, the running image had **no label or field saying which commit or branch built it**.
- Manual builds and CI builds both use the tag `...aichatbot-backend:latest`, so one overwrites the other.
- The server had 2.8 GB of free disk (86% used), and each saved image takes space.

### 6.2 The biggest risk, which exists today

The CI deploy job (on a push to `main`) runs `git pull --ff-only`, then `docker compose pull` and `up -d` on
the server. If the server is on another branch:

1. `git pull` updates **that branch**, not `main`.
2. `docker compose pull` downloads the image built from **`main`** and replaces the hand-built one.
3. Result: `main` code is running while git on the server still shows the feature branch. The partner website
   key and the database-backed prompt, offer and feedback features would disappear.
4. `docker image prune -f` can then delete the replaced image if no other tag points to it.

A webhook that reads git would report the wrong version in exactly this case.

**Stop it now (choose one, in GitHub settings, no code change):**

| Option | Effect |
|---|---|
| Rename or remove the repository secret `EC2_HOST` (recommended) | The deploy job stops at its "Verify deploy secrets" step and shows as failed; tests and image builds still run |
| Disable the CI/CD workflow | Nothing runs, including tests |

**Permanent guard (needs a small commit on `main`):** make the deploy job's server script refuse unless the
server is on `main`, as the first command after `cd ~/aichatbot`:

```bash
[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || { echo "Server is not on main; not deploying"; exit 1; }
```

GitHub can also hold a deploy job behind an environment with required reviewers, and a `concurrency` group
limits it to one deploy at a time.

### 6.3 Solution: the running service says what it is

1. **Stamp the image at build time** with commit and branch.
2. **Return both from `/api/health`.**
3. **Deploy any branch with one script** that refuses unsafe switches.
4. **Build the webhook from `/api/health`**, never from git.

`backend/Dockerfile` (done):

```dockerfile
ARG GIT_SHA=unknown
ARG GIT_BRANCH=unknown
ENV GIT_SHA=$GIT_SHA GIT_BRANCH=$GIT_BRANCH
LABEL org.opencontainers.image.revision=$GIT_SHA com.bucketlistt.branch=$GIT_BRANCH
```

`org.opencontainers.image.revision` is the standard label for the source commit. The standard has no branch
label, so that one is our own.

`/api/health` in `backend/app/main.py` (done):

```python
    return {"status": "ok", "model": settings.llm_model,
            "commit": os.getenv("GIT_SHA", "unknown"), "branch": os.getenv("GIT_BRANCH", "unknown")}
```

This makes the commit id and branch name publicly visible. If that is unwanted, put them on a keyed endpoint.

### 6.4 Webhook script (installed 2026-12-08)

Keep both scripts in the server's home folder, **outside the repository**, so switching branches cannot remove
or change them.

Secret file `~/.deploy-webhook.env`, permissions `600`, not inside `backend/.env`:

```bash
DASHBOARD_URL=https://<dashboard-host>
DEPLOY_WEBHOOK_SECRET=<value from dashboard owner>
```

`~/notify-dashboard.sh`:

```bash
#!/usr/bin/env bash
# Usage: ~/notify-dashboard.sh "one line note"
set -euo pipefail
. "${WEBHOOK_ENV:-$HOME/.deploy-webhook.env}"
[ -n "${DEPLOY_WEBHOOK_SECRET:-}" ] || { echo "DEPLOY_WEBHOOK_SECRET is not set; webhook not sent" >&2; exit 1; }

info=""
for _ in $(seq 1 30); do
  info=$(curl -sf --max-time 5 "${HEALTH_URL:-https://chatbot.bucketlistt.com/api/health}") && break
  sleep 2
done
[ -n "$info" ] || { echo "Bucky is not healthy; webhook not sent" >&2; exit 1; }

# What is RUNNING, as reported by the service itself.
body=$(jq -n --argjson h "$info" --arg n "${1:-}" '
  ($h.commit // "unknown") as $sha | ($h.branch // "unknown") as $br
  | if $sha == "unknown"
    then {version: "unstamped", notes: ("Build without commit info. " + $n)[0:500]}
    else {version: ($br[0:90] + "@" + $sha[0:7]), commit_sha: $sha, branch: $br, notes: ("[" + $br + "] " + $n)[0:500]}
    end')

# The secret goes in through stdin so it does not show in the process list.
printf 'X-Webhook-Secret: %s\n' "$DEPLOY_WEBHOOK_SECRET" |
  curl -sS --max-time 60 -H @- -H 'Content-Type: application/json' -d "$body" \
    -w '\nHTTP %{http_code}\n' "$DASHBOARD_URL/api/webhooks/deploy/bucky"
```

The dashboard now accepts a `branch` field (section 11), so the script sends it. The branch also stays in
`version` and `notes`, for example `feat/ai-suggested-prompt-changes@5afb012`.

### 6.5 Deploy script for any branch (installed 2026-12-08, not yet used)

`~/deploy-bucky.sh`:

```bash
#!/usr/bin/env bash
# Usage: ~/deploy-bucky.sh <branch> ["one line note"]
# ALLOW_REMOVAL=1 permits a branch that lacks commits which are live now.
set -euo pipefail
branch=${1:?usage: deploy-bucky.sh <branch> [note]}
cd "${REPO_DIR:-$HOME/aichatbot}"
image=ghcr.io/okghumo/aichatbot-backend
health=${HEALTH_URL:-https://chatbot.bucketlistt.com/api/health}
compose() { docker compose -f docker-compose.prod.yml "$@"; }
fail() { echo "STOP: $*" >&2; exit 1; }
live() { curl -sf --max-time 5 "$health" | jq -r '.commit // empty | select(. != "unknown")'; }

exec 9>"${LOCK_FILE:-$HOME/.bucky-deploy.lock}"
flock -n 9 || fail "another deploy is running"
[ -z "$(git status --porcelain --untracked-files=no)" ] || fail "uncommitted changes on the server"
git fetch -q --prune origin
new=$(git rev-parse --verify -q "origin/$branch^{commit}") || fail "no branch origin/$branch"
git show "$new:backend/Dockerfile" | grep -q GIT_SHA || fail "$branch has no build stamp (section 6.3)"

old=$(live || true)
[ -n "$old" ] || old=$(git rev-parse HEAD)
if [ "${ALLOW_REMOVAL:-}" != 1 ] && ! git merge-base --is-ancestor "$old" "$new"; then
  git log --oneline "$new..$old" >&2 || true
  fail "$branch lacks commits that are live now (listed above); ALLOW_REMOVAL=1 to continue"
fi

git switch -q "$branch" 2>/dev/null || git switch -q -c "$branch" --track "origin/$branch"
git merge -q --ff-only "origin/$branch"
[ "$(git rev-parse HEAD)" = "$new" ] || fail "server branch has commits that are not on origin"

if curl -sf --max-time 5 "$health" >/dev/null; then   # only a healthy build becomes the rollback target
  docker tag "$(docker inspect --format '{{.Image}}' "$(compose ps -q backend)")" "$image:previous"
fi
docker build --build-arg GIT_SHA="$new" --build-arg GIT_BRANCH="$branch" -t "$image:${new:0:7}" ./backend
docker tag "$image:${new:0:7}" "$image:latest"
compose up -d --no-deps backend

for _ in $(seq 1 30); do
  [ "$(live || true)" = "$new" ] && break
  sleep 2
done
[ "$(live || true)" = "$new" ] || fail "new commit is not live; roll back (section 6.6)"
echo "Live: $branch@${new:0:7}"
"${NOTIFY:-$HOME/notify-dashboard.sh}" "${2:-}" || echo "WARNING: deployed, but the dashboard was not notified" >&2
```

This covers the backend only. A branch with website (frontend) changes needs its own build step.

### 6.6 Rollback

```bash
cd ~/aichatbot && docker tag ghcr.io/okghumo/aichatbot-backend:previous ghcr.io/okghumo/aichatbot-backend:latest && docker compose -f docker-compose.prod.yml up -d --no-deps backend && ~/notify-dashboard.sh "Rollback"
```

Because the webhook reads the running service, it reports the old commit and branch without being told. Git on
the server still shows the newer branch, which is expected. The first rollback to an image built before this
change reports `unstamped`.

### 6.7 What else changes when the branch changes

| Item | Behaviour across branches | Rule |
|---|---|---|
| Features | A branch only has its own commits. Switching can remove features | The script's "lacks commits" stop. Prefer merging the live branch into the new one first |
| `golden-` skip and build stamp | Only exist in branches that contain them | Commit them once, then merge or cherry-pick into every branch we may deploy |
| Database (prompts, offers, feedback) | Stored in a volume and kept across switches. A branch without the database code ignores it and uses the files, so **answers change** | Back up before deploying an older branch |
| `docker-compose.prod.yml` | Comes from the checked-out branch. `main`'s version differs from the live one | Review its diff before switching |
| `backend/.env` | One file for all branches | Check new or removed settings before deploying |
| Prompt publishing script | Commits and pushes on whichever branch is checked out | Publish after confirming the branch |
| Golden tests | A test for a feature the branch lacks will answer differently | Dashboard shows branch beside results |
| Disk | A new tagged image per commit | Keep `latest`, `previous` and a few recent ones; delete older tags |

### 6.8 If two branches must run at the same time

Today there is one backend. Running a second (for example staging) is a separate setup: its own address,
ports, database, Redis, secrets, and its own agent id or environment label in the dashboard. It must not share
the live database. Not designed here; confirm whether it is needed.

### 6.9 Rollout order

1. Block the CI overwrite (6.2).
2. ~~Commit the build stamp and `golden-` skip on the live branch, and deploy them.~~ Done.
3. Install both scripts and the secret file.
4. Use `~/deploy-bucky.sh <branch> "note"` for every later deploy.

Later, GitHub Actions could run this same script from a manual "run workflow" button for any branch, so manual
and CI deploys follow one path.

Knowledge base or persona changes: the deploy script notifies before anything is published. After publishing,
run `~/notify-dashboard.sh "published knowledge base"` again so the golden tests see the new text.

### 6.10 References

- [OCI image annotations](https://github.com/opencontainers/image-spec/blob/main/annotations.md): standard image labels
- [GitHub: control deployments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/control-deployments): environments, reviewers, concurrency
- [GitHub: deployments API](https://docs.github.com/en/rest/deployments/deployments): deployments are recorded by `ref` (branch, tag or commit) and `sha`
- [Microsoft: tagging container images](https://learn.microsoft.com/en-us/azure/container-registry/container-registry-image-tag-version): unique tags for deployments

## 7. Later, if we release through `main`

This applies only while the server is on `main` (see the guard in 6.2). With the build stamp in place, the job
should take branch and commit from `/api/health` as in 6.4. The simpler form below uses CI's own values.

Add after the deploy step in CI, with `DEPLOY_WEBHOOK_SECRET` as a repository secret and the dashboard URL as a
variable. It must wait for health first, because the current CI deploy does not.

```yaml
  notify-dashboard:
    needs: deploy
    runs-on: ubuntu-latest
    continue-on-error: true
    steps:
      - name: Wait for Bucky, then notify
        env:
          SECRET: ${{ secrets.DEPLOY_WEBHOOK_SECRET }}
          DASHBOARD_URL: ${{ vars.DASHBOARD_URL }}
          MESSAGE: ${{ github.event.head_commit.message }}
        run: |
          curl -sf --retry 30 --retry-delay 2 --retry-all-errors https://chatbot.bucketlistt.com/api/health
          body=$(jq -n --arg s "$GITHUB_SHA" --arg m "$MESSAGE" '{version:$s[0:7], commit_sha:$s, notes:($m|split("\n")[0][0:500])}')
          curl -sS --fail-with-body --max-time 600 -X POST "$DASHBOARD_URL/api/webhooks/deploy/bucky" \
            -H "X-Webhook-Secret: $SECRET" -H "Content-Type: application/json" -d "$body"
```

## 8. Changes needed

### Dashboard team: changes to their plan

Must have:

- [ ] Accept a server-side deploy script as a valid caller, not only CI.
- [ ] Fix the example (section 5, items 1 and 2).
- [ ] For every test run, send a new `session_id` starting `partner-golden-` (partner key) and a new `request_id`.
- [ ] Send `channel: "whatsapp"`.
- [ ] Mark a test as failed on non-null `error`, `session_capped: true`, any non-200 status or timeout.
- [ ] Show `handoff` and `handoff_reason` with each answer.
- [ ] Allow at least 60 seconds per test and run tests one at a time.
- [ ] Show the branch with each version, ideally as its own `branch` field.
- [ ] Keep real customer names, numbers and chat text out of golden questions.

Should have:

- [ ] Reply to the webhook immediately and run tests in the background.
- [ ] Ignore or merge a repeated call for the same version and commit.
- [ ] Add `404`, timeout and `5xx` rules to the document.
- [ ] A "run golden tests now" button, or run them after a prompt or offer is published.
- [ ] Show the previous answer beside the new one.

### Our side

- [ ] Get the dashboard URL (waiting: dashboard not deployed yet) and secret; store them on the server as in section 6.
- [x] Skip summaries for `partner-golden-` ids (section 11.1).
- [x] Deploy that change (`cb744ba`, 2026-12-04).
- [ ] Ask the dashboard to use the prefix.
- [ ] Block the CI deploy from overwriting a non-`main` server (6.2).
- [x] Skip session summaries for ids starting `golden-` (deployed).
- [x] Add the build stamp to the Dockerfile and `/api/health` (deployed).
- [x] Install both scripts (6.4, 6.5) on the server (2026-12-08).
- [ ] Set the secret, send one test webhook, then use `deploy-bucky.sh` for every deploy.
- [ ] Agree who adds golden questions and who reads the results after each deploy.

## 9. Questions for the dashboard developer

### Access and security

1. What is the exact production dashboard URL? Is it HTTPS with a valid certificate?
2. Can our Bucky server (AWS) reach it? Is there an IP allowlist, VPN or firewall? Do you need our server's address?
3. Is there a staging dashboard and a test secret we can use first?
4. How will you share `DEPLOY_WEBHOOK_SECRET` privately? Who can rotate it, and how do we avoid downtime when it changes?
5. Is `DEPLOY_WEBHOOK_SECRET` already configured, or will we get `503`?

### Fit with our deploys

6. We deploy a branch by hand on the server. Is a script run as the last step acceptable?
7. How should we report a rollback? Will it show correctly on the Versions tab?
8. Is `branch-name@commit` fine as `version`? See B1 to B3.
9. If the same version is sent twice, what happens to the rows and the tests?
10. Do you want the webhook for restarts and `.env` changes (such as a model change) too?

### Branches and environments

Our server can run any branch, not only `main`.

B1. Can you add an optional `branch` field? Until then, is `branch-name@commit` acceptable in `version`?
B2. Would an unknown extra field be ignored or rejected with `422`?
B3. Will the Versions tab show a long value such as `vfeat/ai-suggested-prompt-changes@5afb012` properly?
B4. Do you assume versions only move forward? A branch switch or rollback shows an "older" one.
B5. Can golden questions be limited to certain branches or features?
B6. If we add a staging server later, can you handle a second environment with its own chat URL and key?

### Golden tests

11. Are any golden questions saved for `bucky` today? How many, and what are they?
12. Who adds, edits and reviews them?
13. Exactly what do you send: URL, `channel`, `session_id`, `request_id`, message history?
14. Is every run using a new `session_id` and `request_id`? Can the ids start with `golden-`?
15. Are tests single messages or multi-turn conversations?
16. Do tests include a region tag or other languages (Hinglish, Gujarati, Marathi)?
17. Do you run them in parallel or one at a time? What is your timeout per test?
18. What counts as an error: only HTTP failures, or also `error`, `session_capped` and `handoff` in the body?
19. Is there any automatic pass or fail, or only manual reading? Are staff alerted when a test errors?
20. Is the previous answer kept for comparison? How long are results stored?
21. What happens if the webhook caller times out: is the version still recorded and do tests finish?
22. Can staff run tests without a deploy, for example after a knowledge-base, persona or offer change?

### Keys and data

23. Which Bucky key does the dashboard use for chat, and is it the current one? (The admin key was recently found not to match.)
24. Does the dashboard read `GET /api/admin/session-summaries`? If so, can it hide `golden-` sessions?
25. Does any other system consume those summaries, such as lead follow-up, that test chats could trigger?
26. Who can see the Versions tab and the `notes` text?

## 10. Suggested message to send them

> We can support the deploy webhook. Our releases are currently deployed by hand on the server, so we would
> call it from a server-side script as the last deploy step instead of GitHub Actions. Note that our server may run any branch, so we will report `branch-name@commit` as the
> version; a separate `branch` field would be better. Before we wire it up,
> please send the dashboard URL and share the secret privately, and make sure golden tests use a new
> `partner-golden-` session id and request id on every run and treat a non-null `error` as a failure. Also, please
> change the GitHub Actions example so the commit message is not placed directly in the shell command.
> Our full list of questions is in section 9.

## 11. Answers from the dashboard developer (received 2026-12-04)

Recorded from the reply as passed to us. The part we received starts at question 6. The dashboard's code was
not checked. Numbers refer to section 9.

### 11.1 Partner key and `golden-` prefix

The dashboard chats with Bucky using our **partner** key (answer 23). Bucky's code then:

- **rejects** a `session_id` that does not start with `partner-` (HTTP `422`), so a `golden-...` id fails;
- before commit `cb744ba`, skipped summaries only for ids that **start** with `golden-`, so a
  `partner-golden-...` id works for chat but is summarised like a real customer conversation.

| Fix | What changes | Trade-off |
|---|---|---|
| A (**chosen**) | Bucky also skips ids starting `partner-golden-`; the dashboard sends that prefix | Small code change and a deploy on our side; the dashboard keeps the limited key |
| B | Give the dashboard `CHAT_API_KEY`; it sends `golden-...` | No code change; the dashboard gets the wider key, shared with live CRM traffic |

Fix A is deployed (`cb744ba`). The dashboard must send `partner-golden-<random>`.

### 11.2 Answers

| # | Topic | Their answer |
|---|---|---|
| 1 | Production URL | Not available: the dashboard is yet to be deployed (told to us separately) |
| 6 | Manual deploy script | Accepted and documented on their side. The endpoint checks only the secret header, not who calls |
| 9 | Same version sent twice | They referred to an "idempotency" note that was **not in the part we received**. Ask again |
| B1 | `branch` field | Done |
| B2 | Unknown extra fields | Ignored |
| B3 | Long version values | They wrap; nothing breaks |
| B4 | Forward-only versions | No ordering check. A rollback or branch switch simply becomes the current one |
| B5 | Golden questions per branch or feature | Not built; tell them if we need it |
| B6 | Second (staging) environment | Not built; tell them if we need it |
| 11-22 | Golden tests | Single message only, no multi-turn. One question with a fresh `session_id` and `request_id` per case per run. `channel: "whatsapp"`. Run one at a time, never in parallel. No language or region tags. Results kept with no expiry. Admin role (`tests.manage`) adds and edits questions; `tests.view` reads results. Staff judge pass or fail by reading; nothing is automatic |
| 23 | Which Bucky key | `BUCKY_CHAT_API_KEY`, which they describe as our partner `/api/v2/chat` key, separate from `DASHBOARD_API_KEY` and `ADMIN_API_KEY` |

They say our "must have" list is mostly met, except for the `golden-` prefix conflict (see 11.1).

### 11.3 Still open

- Questions 1 to 5: URL, network access, staging and test secret, how the secret is shared and rotated, whether it is configured.
- Questions 7, 8 and 10: rollback display, version format, restarts and `.env` changes.
- Question 9: repeated calls (see above).
- Parts of 11-22 not covered in the reply: whether any golden questions are saved today, timeout per test, what
  counts as an error (`error`, `session_capped`, `handoff`), and what happens if the webhook caller times out.
- Questions 24 to 26: session summaries, other consumers of them, and who can see versions and notes.

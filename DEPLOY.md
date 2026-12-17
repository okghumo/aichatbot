# Deploy to the live server

## 1. SSH into the server

```bash
ssh -i ~/Downloads/bucketlistt-mumbai.pem ubuntu@13.200.58.138
```

## 2. Go to the project and check the current code and uncommitted changes

```bash
cd ~/aichatbot && git status -sb && git log --oneline -1
```

## 3. Save the running version for rollback

```bash
docker tag ghcr.io/okghumo/aichatbot-backend:latest ghcr.io/okghumo/aichatbot-backend:before-followup
```

## 4. Pull the new code

```bash
git pull --ff-only origin feat/ai-suggested-prompt-changes
```

## 5. Check the follow-up schedule (expected: 15,360)

```bash
grep FOLLOWUP_SCHEDULE_MINUTES backend/.env
```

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
docker compose -f docker-compose.prod.yml exec backend grep -c repeated_question app/followup.py
```

## 9. Test a follow-up

```bash
curl -s -X POST https://chatbot.bucketlistt.com/api/v2/followup -H "Authorization: Bearer $(grep '^CHAT_API_KEY=' backend/.env | cut -d= -f2-)" -H "Content-Type: application/json" -d '{"session_id":"wa-test-followup","attempt":1,"messages":[{"role":"user","content":"111m bungee, hum 3 log hain"},{"role":"assistant","content":"Perfect, kis date ka plan hai?"}]}'
```

## Rollback (only if something breaks)

```bash
docker tag ghcr.io/okghumo/aichatbot-backend:before-followup ghcr.io/okghumo/aichatbot-backend:latest && docker compose -f docker-compose.prod.yml up -d --no-deps backend
```

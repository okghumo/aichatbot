FROM python:3.12-slim

# git: only for scripts/publish_prompt.py's commit step (see docker-compose.prod.yml's /repo mount).
# Nothing else in the app uses it. The two config lines are so a commit works out of the box: the
# mounted repo is owned by the host user, not this container's root, which git otherwise refuses to
# touch ("dubious ownership"); and a commit needs an author identity, which no one set in here.
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /repo \
    && git config --system user.email "bucky-bot@bucketlistt.com" \
    && git config --system user.name "Bucky Prompt Publisher"

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir .

COPY app ./app
COPY data ./data
COPY scripts ./scripts

ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]

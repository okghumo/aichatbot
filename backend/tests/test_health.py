"""Tests for GET /api/health."""
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app

client = TestClient(app)


def test_health_returns_ok_and_configured_model(monkeypatch):
    monkeypatch.delenv("GIT_SHA", raising=False)
    monkeypatch.delenv("GIT_BRANCH", raising=False)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "model": settings.llm_model, "commit": "unknown", "branch": "unknown"}


def test_health_reports_the_build_stamp(monkeypatch):
    monkeypatch.setenv("GIT_SHA", "abc123")
    monkeypatch.setenv("GIT_BRANCH", "feat/x")
    body = client.get("/api/health").json()
    assert (body["commit"], body["branch"]) == ("abc123", "feat/x")

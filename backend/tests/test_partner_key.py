"""PARTNER_API_KEY: a second website may chat, and nothing else."""
import pytest
from fastapi.testclient import TestClient

from app import crm_chat, session_store
from app.config import settings
from app.main import app
from app.rate_limit import _hits

client = TestClient(app)
PARTNER = {"Authorization": "Bearer p"}
CRM = {"Authorization": "Bearer k"}
BODY = {"messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    _hits.clear()
    monkeypatch.setattr(settings, "chat_api_key", "k")
    monkeypatch.setattr(settings, "partner_api_key", "p")
    monkeypatch.setattr(session_store, "redis_client", None)

    async def fake(*_a, **_k):
        yield 'data: {"delta": "Hello", "done": false}\n\n'
        yield 'data: {"delta": "", "done": true}\n\n'
    monkeypatch.setattr(crm_chat, "stream_chat_response", fake)
    yield
    _hits.clear()


def _chat(headers, **extra):
    return client.post("/api/v2/chat", headers=headers, json={**BODY, **extra})


def test_partner_can_chat_in_its_own_namespace():
    assert _chat(PARTNER, session_id="partner-1").json()["reply"] == "Hello"
    assert _chat(PARTNER).json()["session_id"].startswith("partner-")


@pytest.mark.parametrize("path", ["/api/v2/chat", "/api/v2/chat/stream"])
def test_partner_cannot_use_another_clients_session(path):
    r = client.post(path, headers=PARTNER, json={**BODY, "session_id": "wa-919999999999-1"})
    assert r.status_code == 422


@pytest.mark.parametrize("path", ["/api/v2/followup", "/api/v2/feedback"])
def test_partner_key_is_chat_only(path):
    body = {"attempt": 1, "booked": True, **BODY} if path.endswith("followup") else {}
    assert client.post(path, headers=PARTNER, json=body).status_code == 401


def test_crm_key_is_unchanged_and_blank_partner_key_is_off(monkeypatch):
    assert _chat(CRM, session_id="wa-1").status_code == 200
    monkeypatch.setattr(settings, "partner_api_key", "")
    assert _chat(PARTNER).status_code == 401
    assert _chat({"Authorization": "Bearer "}).status_code == 401

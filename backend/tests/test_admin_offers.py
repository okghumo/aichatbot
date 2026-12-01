"""POST/PUT/GET /api/admin/offers/* — the CRM-facing dynamic offers API."""
from fastapi.testclient import TestClient

from app.main import app, settings

client = TestClient(app)
AUTH = {"Authorization": "Bearer secret"}


def _set_key(monkeypatch, key="secret"):
    monkeypatch.setattr(settings, "admin_api_key", key)


def test_returns_503_when_admin_api_key_unset(monkeypatch):
    monkeypatch.setattr(settings, "admin_api_key", "")
    assert client.post("/api/admin/offers", json={"name": "x", "body": "y"}).status_code == 503


def test_returns_401_with_wrong_or_missing_key(monkeypatch):
    _set_key(monkeypatch)
    assert client.get("/api/admin/offers").status_code == 401
    assert client.get("/api/admin/offers", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/admin/offers", headers={"x-crm-bucky-api-key": "wrong"}).status_code == 401


def test_accepts_the_crm_header_alias_instead_of_bearer(monkeypatch):
    # Some CRM integrations send the raw key under this header name instead of
    # Authorization: Bearer — both must work identically.
    _set_key(monkeypatch)
    assert client.get("/api/admin/offers", headers={"x-crm-bucky-api-key": "secret"}).status_code == 200


def test_create_then_fetch_then_list(monkeypatch):
    _set_key(monkeypatch)
    created = client.post("/api/admin/offers", headers=AUTH, json={
        "name": "Bungee + Rafting Combo", "body": "54M/85M Bungee + 12km rafting free",
        "price_text": "Rs. 2,500", "tags": ["Bungee", "Rafting"], "ends_at": "2027-12-31",
    }).json()
    assert created["status"] == "running" and created["tags"] == ["bungee", "rafting"]
    offer_id = created["id"]

    fetched = client.get(f"/api/admin/offers/{offer_id}", headers=AUTH).json()
    assert fetched == created

    listing = client.get("/api/admin/offers", headers=AUTH).json()["offers"]
    assert any(o["id"] == offer_id for o in listing)


def test_create_rejects_missing_name(monkeypatch):
    _set_key(monkeypatch)
    r = client.post("/api/admin/offers", headers=AUTH, json={"name": "", "body": "y"})
    assert r.status_code == 422


def test_get_unknown_offer_is_404(monkeypatch):
    _set_key(monkeypatch)
    assert client.get("/api/admin/offers/no-such-id", headers=AUTH).status_code == 404


def test_update_switch_off_and_rollback_flow(monkeypatch):
    _set_key(monkeypatch)
    created = client.post("/api/admin/offers", headers=AUTH, json={"name": "Xmas", "body": "v1"}).json()
    offer_id = created["id"]

    updated = client.put(f"/api/admin/offers/{offer_id}", headers=AUTH, json={"name": "Xmas", "body": "v2"}).json()
    assert updated["body"] == "v2"

    off = client.post(f"/api/admin/offers/{offer_id}/active", headers=AUTH, json={"active": False}).json()
    assert off["status"] == "switched_off"

    history = client.get(f"/api/admin/offers/{offer_id}/history", headers=AUTH).json()["history"]
    assert len(history) == 1
    restored = client.post(f"/api/admin/offers/{offer_id}/rollback/{history[0]['id']}", headers=AUTH, json={}).json()
    # the history entry was captured before the switch-off, so rollback restores that whole snapshot (active again)
    assert restored["body"] == "v1" and restored["status"] == "running"


def test_list_filters_by_status(monkeypatch):
    _set_key(monkeypatch)
    client.post("/api/admin/offers", headers=AUTH, json={"name": "Later", "body": "b", "starts_at": "2099-01-01"})
    later = client.get("/api/admin/offers", headers=AUTH, params={"status": "starts_later"}).json()["offers"]
    assert later and all(o["status"] == "starts_later" for o in later)
    assert client.get("/api/admin/offers", headers=AUTH, params={"status": "bogus"}).status_code == 422

"""Dynamic offers in SQLite: create/update/switch-off, tag matching, history + rollback."""
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db, offer_store
from app.config import settings


def _make(**over):
    data = {"name": "Bungee + Rafting Combo", "body": "Save big", "tags": ["Bungee", "Rafting"]}
    data.update(over)
    return offer_store.create(data, "tester")


def test_create_requires_name_and_body():
    with pytest.raises(offer_store.OfferError):
        offer_store.create({"name": "", "body": "x"}, "tester")
    with pytest.raises(offer_store.OfferError):
        offer_store.create({"name": "x", "body": " "}, "tester")


def test_tags_are_lowercased_deduped_and_sorted():
    offer = _make(tags=["Bungee", "bungee", "Rafting"])
    assert offer["tags"] == ["bungee", "rafting"]


def test_bad_dates_are_refused():
    with pytest.raises(offer_store.OfferError):
        _make(starts_at="not-a-date")
    with pytest.raises(offer_store.OfferError):
        _make(starts_at="2026-02-01", ends_at="2026-01-01")


def test_status_follows_the_date_window():
    today = date(2026, 6, 15)
    assert offer_store.status_of(_make(), today) == "running"
    assert offer_store.status_of(_make(starts_at="2026-07-01"), today) == "starts_later"
    assert offer_store.status_of(_make(ends_at="2026-01-01"), today) == "ended"


def test_switching_off_is_reversible_and_never_deletes():
    offer = _make()
    off = offer_store.set_active(offer["id"], False, "tester")
    assert off["status"] == "switched_off"
    on = offer_store.set_active(offer["id"], True, "tester")
    assert on["status"] == "running"
    assert offer_store.get(offer["id"]) is not None


def test_active_for_tags_matches_only_running_offers_sharing_a_tag():
    bungee_only = _make(name="Bungee only", tags=["bungee"])
    _make(name="Paragliding", tags=["paragliding"])
    switched_off = _make(name="Off combo", tags=["bungee"])
    offer_store.set_active(switched_off["id"], False, "tester")
    found = offer_store.active_for_tags(["bungee"])
    ids = {o["id"] for o in found}
    assert bungee_only["id"] in ids
    assert switched_off["id"] not in ids
    assert all("paragliding" not in o["tags"] for o in found)


def test_update_moves_old_version_to_history():
    offer = _make()
    updated = offer_store.update(offer["id"], {"name": offer["name"], "body": "New body", "tags": offer["tags"]}, "tester")
    assert updated["body"] == "New body"
    [h] = offer_store.history(offer["id"])
    assert h["days_left"] == settings.offer_history_days


def test_rollback_swaps_and_is_itself_undoable():
    offer = _make()
    original_body = offer["body"]
    offer_store.update(offer["id"], {"name": offer["name"], "body": "Bad edit", "tags": offer["tags"]}, "tester")
    [h] = offer_store.history(offer["id"])
    restored = offer_store.rollback(offer["id"], h["id"], "tester")
    assert restored["body"] == original_body
    [h2] = offer_store.history(offer["id"])   # the bad edit is now in history instead
    with pytest.raises(offer_store.OfferError):
        offer_store.rollback(offer["id"], 999999, "tester")


def test_history_keeps_only_the_n_most_recent_old_versions(monkeypatch):
    monkeypatch.setattr(settings, "offer_history_keep", 2)
    offer = _make()
    for i in range(3):
        offer_store.update(offer["id"], {"name": offer["name"], "body": f"v{i}", "tags": offer["tags"]}, "tester")
    assert len(offer_store.history(offer["id"])) == 2


def test_history_older_than_the_window_is_purged():
    offer = _make()
    offer_store.update(offer["id"], {"name": offer["name"], "body": "v2", "tags": offer["tags"]}, "tester")
    old = (datetime.now(timezone.utc) - timedelta(days=settings.offer_history_days + 1)).isoformat(timespec="seconds")
    with db.tx() as conn:
        conn.execute("UPDATE offer_history SET retired_at = ?", (old,))
    assert offer_store.purge_expired() == 1
    assert offer_store.history(offer["id"]) == []


def test_update_and_rollback_refuse_an_unknown_offer():
    with pytest.raises(offer_store.OfferError):
        offer_store.update("no-such-offer", {"name": "x", "body": "y"}, "tester")
    with pytest.raises(offer_store.OfferError):
        offer_store.set_active("no-such-offer", False, "tester")

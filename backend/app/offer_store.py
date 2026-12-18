"""Dynamic offers, pushed by the CRM dashboard and stored in the same durable SQLite file as the
editable prompts (survives a container restart/redeploy; see app/db.py).

Each offer carries `tags` (lowercase activity names, e.g. ["bungee", "rafting"]) and an optional
`starts_at`/`ends_at` date window. Whether an offer is currently "running" is never stored — it is
always computed from `active` + today's date vs the window, same idea as app/price_overview.py's
`_active_offers`, so flipping a date never needs a code change or a restart.

Versioning: like prompt_store, a change moves the old row into `offer_history` (capped by
OFFER_HISTORY_KEEP / OFFER_HISTORY_DAYS) so a bad edit is a rollback, never a git/SSH exercise.
Contract for the CRM team: see app/admin_offers.py's routes and request/response models.
"""
import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone

from app import db
from app.config import settings

logger = logging.getLogger(__name__)

FIELDS = ("name", "body", "price_text", "destination", "tags", "starts_at", "ends_at", "terms",
          "booking_info")


class OfferError(ValueError):
    """A proposed offer create/update/rollback was refused (reason in the message)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _cutoff() -> str:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.offer_history_days)
    return cutoff.isoformat(timespec="seconds")


def _slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-") or "offer"
    return f"{base}-{uuid.uuid4().hex[:6]}"


def _parse_date(value: str | None, field: str) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise OfferError(f"{field} must be a YYYY-MM-DD date") from exc


def validate(data: dict) -> dict:
    """Normalize + check a create/update payload. Raises OfferError. Returns the cleaned fields."""
    name = str(data.get("name", "")).strip()
    body = str(data.get("body", "")).strip()
    if not name:
        raise OfferError("name is required")
    if not body:
        raise OfferError("body is required")
    tags = data.get("tags") or []
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise OfferError("tags must be a list of strings")
    tags = sorted({t.strip().lower() for t in tags if t.strip()})
    starts_at = _parse_date(data.get("starts_at"), "starts_at")
    ends_at = _parse_date(data.get("ends_at"), "ends_at")
    if starts_at and ends_at and starts_at > ends_at:
        raise OfferError("starts_at must not be after ends_at")
    return {
        "name": name, "body": body, "tags": tags, "starts_at": starts_at, "ends_at": ends_at,
        "price_text": str(data.get("price_text", "")).strip(),
        "destination": str(data.get("destination", "")).strip(),
        "terms": str(data.get("terms", "")).strip(),
        "booking_info": str(data.get("booking_info", "")).strip(),
    }


def _row_to_dict(row) -> dict:
    out = dict(row)
    out["tags"] = json.loads(out.pop("tags_json"))
    out["active"] = bool(out["active"])
    out["status"] = status_of(out)
    return out


def status_of(offer: dict, today: date | None = None) -> str:
    """running / starts_later / ended / switched_off — computed, never stored."""
    if not offer["active"]:
        return "switched_off"
    today = today or datetime.now(timezone.utc).date()
    if offer["starts_at"] and today < date.fromisoformat(offer["starts_at"]):
        return "starts_later"
    if offer["ends_at"] and today > date.fromisoformat(offer["ends_at"]):
        return "ended"
    return "running"


def list_offers(status: str | None = None) -> list[dict]:
    rows = [_row_to_dict(r) for r in db.query("SELECT * FROM offers ORDER BY updated_at DESC")]
    return [r for r in rows if status is None or r["status"] == status]


def get(offer_id: str) -> dict | None:
    rows = db.query("SELECT * FROM offers WHERE id = ?", (offer_id,))
    return _row_to_dict(rows[0]) if rows else None


def active_for_tags(tags: list[str], today: date | None = None) -> list[dict]:
    """Live (status == running) offers that share at least one tag with `tags`. Empty `tags` list on
    an offer never matches here (that's a blanket offer, handled by price_overview's own path)."""
    wanted = {t.lower() for t in tags}
    out = []
    for offer in list_offers():
        if offer["tags"] and (wanted & set(offer["tags"])) and status_of(offer, today) == "running":
            out.append(offer)
    return out


def _history(conn, live_row, now: str) -> None:
    conn.execute("DELETE FROM offer_history WHERE offer_id = ? AND retired_at < ?",
                 (live_row["id"], _cutoff()))
    rows = conn.execute("SELECT id FROM offer_history WHERE offer_id = ? ORDER BY retired_at, id",
                         (live_row["id"],)).fetchall()
    for row in rows[: max(0, len(rows) - settings.offer_history_keep + 1)]:
        conn.execute("DELETE FROM offer_history WHERE id = ?", (row["id"],))
    conn.execute("INSERT INTO offer_history (offer_id, content_json, retired_at) VALUES (?, ?, ?)",
                 (live_row["id"], json.dumps(dict(live_row)), now))


def create(data: dict, by: str) -> dict:
    clean = validate(data)
    offer_id = _slug(clean["name"])
    now = _now()
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO offers (id, name, body, price_text, destination, tags_json, "
            "starts_at, ends_at, terms, booking_info, active, created_at, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
            (offer_id, clean["name"], clean["body"], clean["price_text"], clean["destination"],
             json.dumps(clean["tags"]), clean["starts_at"], clean["ends_at"], clean["terms"],
             clean["booking_info"], now, now, by))
    logger.info("Offer %s created by %s", offer_id, by)
    return get(offer_id)


def update(offer_id: str, data: dict, by: str) -> dict:
    clean = validate(data)
    now = _now()
    with db.tx() as conn:
        live = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
        if live is None:
            raise OfferError("no such offer")
        _history(conn, live, now)
        conn.execute(
            "UPDATE offers SET name=?, body=?, price_text=?, destination=?, tags_json=?, "
            "starts_at=?, ends_at=?, terms=?, booking_info=?, updated_at=?, updated_by=? "
            "WHERE id=?",
            (clean["name"], clean["body"], clean["price_text"], clean["destination"],
             json.dumps(clean["tags"]), clean["starts_at"], clean["ends_at"], clean["terms"],
             clean["booking_info"], now, by, offer_id))
    logger.info("Offer %s updated by %s", offer_id, by)
    return get(offer_id)


def set_active(offer_id: str, active: bool, by: str) -> dict:
    """Switch an offer on/off. Reversible — never deletes the row."""
    now = _now()
    with db.tx() as conn:
        live = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
        if live is None:
            raise OfferError("no such offer")
        conn.execute("UPDATE offers SET active=?, updated_at=?, updated_by=? WHERE id=?",
                     (1 if active else 0, now, by, offer_id))
    return get(offer_id)


def history(offer_id: str) -> list[dict]:
    rows = db.query(
        "SELECT id, content_json, retired_at FROM offer_history WHERE offer_id = ? "
        "ORDER BY retired_at DESC, id DESC", (offer_id,))
    out = []
    for row in rows:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(row["retired_at"])).days
        content = json.loads(row["content_json"])
        out.append({"id": row["id"], "retired_at": row["retired_at"],
                    "days_left": max(0, settings.offer_history_days - age),
                    "name": content["name"], "updated_at": content["updated_at"]})
    return out


def rollback(offer_id: str, history_id: int, by: str) -> dict:
    """The chosen history row becomes live again; the current live row goes to history instead."""
    now = _now()
    with db.tx() as conn:
        live = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
        old = conn.execute("SELECT * FROM offer_history WHERE id = ? AND offer_id = ?",
                            (history_id, offer_id)).fetchone()
        if live is None or old is None:
            raise OfferError("no such offer or history entry")
        conn.execute("DELETE FROM offer_history WHERE id = ?", (history_id,))
        _history(conn, live, now)
        content = json.loads(old["content_json"])
        conn.execute(
            "UPDATE offers SET name=?, body=?, price_text=?, destination=?, tags_json=?, "
            "starts_at=?, ends_at=?, terms=?, booking_info=?, active=?, updated_at=?, updated_by=? "
            "WHERE id=?",
            (content["name"], content["body"], content["price_text"], content["destination"],
             content["tags_json"], content["starts_at"], content["ends_at"], content["terms"],
             content["booking_info"], content["active"], now, by, offer_id))
    logger.info("Offer %s rolled back by %s", offer_id, by)
    return get(offer_id)


def purge_expired() -> int:
    with db.tx() as conn:
        return conn.execute("DELETE FROM offer_history WHERE retired_at < ?", (_cutoff(),)).rowcount


async def maintenance_loop() -> None:
    """Daily: drop offer history past OFFER_HISTORY_DAYS, same cadence as prompt_store's loop."""
    import asyncio   # local: the rest of this module is synchronous
    while True:
        try:
            await asyncio.to_thread(purge_expired)
        except Exception:  # pylint: disable=broad-except
            logger.exception("Offer history purge failed")
        await asyncio.sleep(86_400)

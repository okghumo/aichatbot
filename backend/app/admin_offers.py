"""CRM-facing offers API: create/edit/switch off the dynamic offers the chatbot can mention.

Guarded by ADMIN_API_KEY, same as /api/admin/prompts/* (its own key: not the CRM chat key, not the
dashboard key). Blank key = 503. Contract for the CRM team: the routes and request/response models
in this file.
"""
import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app import offer_store
from app.admin_prompts import _auth   # same Bearer-ADMIN_API_KEY check as the prompt admin routes

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/offers")


class OfferIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4_000)
    price_text: str = Field(default="", max_length=200)
    destination: str = Field(default="", max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=20)
    starts_at: str | None = None
    ends_at: str | None = None
    terms: str = Field(default="", max_length=2_000)
    booking_info: str = Field(default="", max_length=2_000)
    by: str = Field(default="crm", min_length=1, max_length=100)


class ActiveIn(BaseModel):
    active: bool
    by: str = Field(default="crm", min_length=1, max_length=100)


class RollbackIn(BaseModel):
    by: str = Field(default="crm", min_length=1, max_length=100)


def _refuse(exc: offer_store.OfferError) -> HTTPException:
    status = 404 if str(exc).startswith("no such") else 422
    return HTTPException(status, str(exc))


@router.get("")
async def list_offers(http_request: Request, status: str | None = None) -> dict:
    """status: running | starts_later | ended | switched_off, or omit for all."""
    _auth(http_request)
    if status is not None and status not in ("running", "starts_later", "ended", "switched_off"):
        raise HTTPException(422, "status must be one of: running, starts_later, ended, "
                                  "switched_off")
    return {"offers": await asyncio.to_thread(offer_store.list_offers, status)}


@router.get("/{offer_id}")
async def get_offer(offer_id: str, http_request: Request) -> dict:
    _auth(http_request)
    offer = await asyncio.to_thread(offer_store.get, offer_id)
    if offer is None:
        raise HTTPException(404, "no such offer")
    return offer


@router.post("")
async def create_offer(body: OfferIn, http_request: Request) -> dict:
    _auth(http_request)
    try:
        offer = await asyncio.to_thread(
            offer_store.create, body.model_dump(exclude={"by"}), body.by)
    except offer_store.OfferError as exc:
        raise _refuse(exc) from exc
    logger.info("Offer %s created by %s", offer["id"], body.by)
    return offer


@router.put("/{offer_id}")
async def update_offer(offer_id: str, body: OfferIn, http_request: Request) -> dict:
    _auth(http_request)
    try:
        offer = await asyncio.to_thread(
            offer_store.update, offer_id, body.model_dump(exclude={"by"}), body.by)
    except offer_store.OfferError as exc:
        raise _refuse(exc) from exc
    return offer


@router.post("/{offer_id}/active")
async def set_active(offer_id: str, body: ActiveIn, http_request: Request) -> dict:
    """Switch an offer on/off without touching its content. Reversible: nothing is deleted."""
    _auth(http_request)
    try:
        return await asyncio.to_thread(offer_store.set_active, offer_id, body.active, body.by)
    except offer_store.OfferError as exc:
        raise _refuse(exc) from exc


@router.get("/{offer_id}/history")
async def offer_history(offer_id: str, http_request: Request) -> dict:
    _auth(http_request)
    return {"history": await asyncio.to_thread(offer_store.history, offer_id)}


@router.post("/{offer_id}/rollback/{history_id}")
async def rollback_offer(
        offer_id: str, history_id: int, body: RollbackIn, http_request: Request) -> dict:
    _auth(http_request)
    try:
        return await asyncio.to_thread(offer_store.rollback, offer_id, history_id, body.by)
    except offer_store.OfferError as exc:
        raise _refuse(exc) from exc

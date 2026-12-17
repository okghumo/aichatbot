"""Pydantic request/response models for the chat API.

Restricting `role` to "user"/"assistant" (no "system") means FastAPI's
normal request validation already rejects a client-supplied system message
with a 422 - no custom validator needed.
"""
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ChatAttachment(BaseModel):
    """A CRM-supplied attachment riding on a message (e.g. a WhatsApp voice note).

    Distinct from `attachment_ids` below: that one references a file the client
    uploaded to *us* via POST /api/chat/attachments; this one is a pointer to a
    file the CRM already holds (a pre-signed, short-lived URL), sent inline.
    """

    type: str  # "audio" today; unknown types are ignored, never rejected (422)
    id: str = Field(max_length=256)          # stable across requests/retries — cache key
    url: str = Field(max_length=4096)        # pre-signed, time-limited; re-fetch, never store
    mime_type: str | None = None


class ChatMessage(BaseModel):
    """A single message in the conversation, as sent by the client."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)
    attachments: list[ChatAttachment] = Field(default_factory=list, max_length=5)


class AttachmentUploadResponse(BaseModel):
    attachment_id: str
    type: str        # "image" | "pdf" | "text"
    filename: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(
        min_length=1,
        max_length=40,
        description="Full conversation history. The client resends full history each turn, so capping this bounds the worst-case request size."
    )
    session_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional client-generated session UUID, used to persist auth tokens across requests."
    )
    channel: str | None = Field(
        default=None,
        max_length=32,
        description='Optional delivery channel, e.g. "whatsapp". Unknown values behave like the default web chat.',
    )
    request_id: str | None = Field(
        default=None,
        max_length=256,
        description=(
            "Caller's message id (optional). Used by POST /api/v2/chat for idempotent retries: a repeat of "
            "the same session_id + request_id within 10 minutes returns the stored reply "
            "(header Idempotency-Replayed: true) without re-running tools. Ignored by POST /api/chat."
        ),
    )

class UserInfo(BaseModel):
    name: str = ""
    phone: str = ""
    email: str = ""

class UserInfoRequest(BaseModel):
    session_id: str = Field(max_length=128)
    user_info: UserInfo

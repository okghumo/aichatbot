"""FastAPI application entrypoint. Thin route handlers only - business
logic lives in app.llm / app.tools.
"""
import asyncio
import hmac
import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app.config import settings
from app.crm_chat import router as crm_router
from app.followup import router as followup_router
from app.followup_v2 import router as followup_v2_router
from app.feedback import router as feedback_router
from app.admin_prompts import router as admin_router
from app.admin_offers import router as admin_offers_router
from app.feedback_proposer import proposer_loop
from app import prompt_store, offer_store
from app.llm_health import llm_health_loop
from app.dashboard import get_summary, idle_scan_loop, list_summaries
from app.llm import stream_chat_response
from app.mcp_client import close_http_client
from app.rate_limit import RateLimitMiddleware, has_valid_chat_key
from app.schemas import ChatRequest, UserInfoRequest, AttachmentUploadResponse
from app.session_store import init_redis, close_redis, save_user_info, mask_session_id
from app.attachments import store_attachment, AttachmentError
from fastapi import UploadFile, File

class _OneLineRecord(logging.LogRecord):
    """Escape CR/LF in every log message so client-supplied text can't forge extra log lines
    (OWASP log injection). Tracebacks are formatted separately and unaffected."""

    def getMessage(self) -> str:
        return super().getMessage().replace("\r", "\\r").replace("\n", "\\n")


logging.setLogRecordFactory(_OneLineRecord)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "Starting up — model=%s, MCP=%s, Weaviate=%s, reactions_enabled=%s, reactions_configured=%s",
        settings.llm_model,
        bool(settings.mcp_server_url),
        bool(settings.weaviate_url),
        settings.reactions_enabled,
        bool(settings.crm_reactions_url and settings.crm_reactions_api_key),
    )
    await init_redis()
    scan_task = asyncio.create_task(idle_scan_loop())
    maintenance_task = asyncio.create_task(prompt_store.maintenance_loop())
    offer_maintenance_task = asyncio.create_task(offer_store.maintenance_loop())
    proposer_task = asyncio.create_task(proposer_loop()) if settings.proposer_enabled else None
    health_task = asyncio.create_task(llm_health_loop()) if settings.llm_health_enabled else None
    yield
    scan_task.cancel()
    if health_task:
        health_task.cancel()
    maintenance_task.cancel()
    offer_maintenance_task.cancel()
    if proposer_task:
        proposer_task.cancel()
    await close_redis()
    await close_http_client()
    logger.info("Shutting down")


# With a CHAT_API_KEY the API is meant for a trusted gateway: don't publish its schema.
_docs_off = bool(settings.chat_api_key) and not settings.docs_enabled
app = FastAPI(
    title="Chatbot Backend",
    lifespan=lifespan,
    docs_url=None if _docs_off else "/docs",
    redoc_url=None if _docs_off else "/redoc",
    openapi_url=None if _docs_off else "/openapi.json",
)

app.include_router(crm_router)
app.include_router(followup_router)
app.include_router(followup_v2_router)
app.include_router(feedback_router)
app.include_router(admin_router)
app.include_router(admin_offers_router)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict:
    """Liveness/readiness probe: the configured model, and the commit and branch the image was built from."""
    return {"status": "ok", "model": settings.llm_model,
            "commit": os.getenv("GIT_SHA", "unknown"), "branch": os.getenv("GIT_BRANCH", "unknown")}


@app.post("/api/chat")
async def chat(request: ChatRequest, http_request: Request) -> StreamingResponse:
    """Stream a chat completion as Server-Sent Events.

    Open to the public website: the browser cannot hold a secret. CHAT_API_KEY only
    guards /api/v2/* (the CRM); here a valid key merely unlocks the WhatsApp channel.

    session_id resolution: an explicit value in the request body wins (a
    frontend that manages its own), else an existing session_id cookie,
    else a freshly generated one — set as a cookie on the response so a
    frontend that does nothing special still gets a stable session across
    requests, with no client-side UUID generation required.
    """
    session_id = request.session_id or http_request.cookies.get("session_id") or str(uuid.uuid4())
    logger.info(
        "POST /api/chat — %d messages, session=%s",
        len(request.messages),
        mask_session_id(session_id),
    )
    response = StreamingResponse(
        # The WhatsApp persona/format is for the trusted CRM only: an anonymous web caller cannot opt in.
        stream_chat_response(
            request.messages, session_id,
            channel=request.channel if has_valid_chat_key(http_request) else None,
        ),
        media_type="text/event-stream",
    )
    # ponytail: secure mirrors the scheme uvicorn itself sees — if this ever
    # sits behind a TLS-terminating proxy (e.g. Caddy) run uvicorn with
    # --proxy-headers, or the cookie's Secure flag silently stays off even
    # though users are on https.
    response.set_cookie(
        "session_id",
        session_id,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite="lax",
        secure=http_request.url.scheme == "https",
    )
    return response

@app.post("/api/session/user-info")
async def store_user_info(request: UserInfoRequest, http_request: Request) -> dict:
    """Store captured user contact information in their Redis session."""
    if not request.session_id:
        return {"status": "error", "message": "No session ID provided"}
        
    logger.info("POST /api/session/user-info — session=%s", mask_session_id(request.session_id))
    await save_user_info(
        request.session_id,
        request.user_info.name,
        request.user_info.phone,
        request.user_info.email
    )
    return {"status": "ok"}


def _check_dashboard_auth(http_request: Request) -> None:
    """Bearer-token guard for /api/admin/*. 503 (not 401) when unconfigured —
    tells you "this feature is off", not "your token is wrong"."""
    if not settings.dashboard_api_key:
        raise HTTPException(503, "Dashboard API not configured (set DASHBOARD_API_KEY)")
    supplied = http_request.headers.get("authorization", "")
    if not hmac.compare_digest(supplied.encode(), f"Bearer {settings.dashboard_api_key}".encode()):
        raise HTTPException(401, "Unauthorized")


@app.get("/api/admin/session-summaries")
def get_session_summaries(http_request: Request, since: str | None = None) -> dict:
    """All session summaries, or those ended at/after `since` (ISO 8601).
    Pull endpoint for the employee dashboard — see app/dashboard.py for
    where a push-style webhook would hook in once you have a receiver.
    """
    _check_dashboard_auth(http_request)
    logger.info("GET /api/admin/session-summaries — since=%s", since)
    return {"summaries": list_summaries(since=since)}


@app.get("/api/admin/session-summaries/{session_id}")
def get_session_summary(session_id: str, http_request: Request) -> dict:
    _check_dashboard_auth(http_request)
    logger.info("GET /api/admin/session-summaries/%s", mask_session_id(session_id))
    record = get_summary(session_id)
    if record is None:
        raise HTTPException(404, "No summary for this session (not yet idle-summarized, or unknown id)")
    return record

@app.post("/api/chat/attachments", response_model=AttachmentUploadResponse)
async def upload_attachment(http_request: Request, file: UploadFile = File(...)) -> AttachmentUploadResponse:
    """Validate, scan, and store one attachment. Returns an id to reference
    from a subsequent /api/chat call — see schemas.ChatMessage.attachment_ids.

    Multipart, not JSON: files don't belong in a JSON body (base64 inflates
    the payload ~33% and breaks the existing text-length cap semantics on
    ChatMessage.content).
    """
    try:
        result = await store_attachment(file)
    except AttachmentError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    logger.info("Attachment stored: id=%s type=%s size=%d", result.attachment_id, result.media_type, result.size_bytes)
    return AttachmentUploadResponse(
        attachment_id=result.attachment_id, type=result.media_type, filename=result.filename
    )

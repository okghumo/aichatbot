"""Application configuration, loaded from environment variables / a .env file.

Key settings:
    ANTHROPIC_API_KEY      — required always: used by litellm when LLM_PROVIDER=anthropic, AND by
                             app/tools.py's web-search tool directly, which stays on Anthropic
                             regardless of LLM_PROVIDER (Bedrock has no equivalent hosted tool)
    OPENAI_API_KEY         — required for RAG embeddings (text-embedding-3-small)
    LLM_PROVIDER           — "anthropic" (default), "bedrock" or "sarvam". Gates the prompt-cache
                             default below and the system-message shape (see LLM_MODEL) — the
                             actual provider routing comes from LLM_MODEL's prefix, which litellm
                             reads (e.g. "anthropic/..." vs "bedrock/..." vs "sarvam/..."). Set
                             both together when switching. Bedrock auth — litellm/boto3 read these
                             from os.environ by AWS convention, so AWS_BEARER_TOKEN_BEDROCK and
                             AWS_REGION_NAME are mirrored there from the fields below if set;
                             either:
                               - AWS_BEARER_TOKEN_BEDROCK + AWS_REGION_NAME (a Bedrock API key
                                 from the console's "API keys" page — simplest), or
                               - AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_REGION_NAME
                                 (an IAM user's access key, or an IAM role's env if on AWS compute —
                                 these two are not config fields here; set them directly if used)
    SARVAM_API_KEY         — required when LLM_PROVIDER=sarvam. From the Sarvam dashboard.
    LLM_MODEL              — litellm model string, default anthropic/claude-sonnet-5-5. For
                             Bedrock, e.g. bedrock/global.anthropic.claude-sonnet-4-6 — model
                             access is granted per account+region on Bedrock and newer models can
                             show as available in the console while still being denied at call
                             time, so verify with a real call before relying on a model/region.
                             For Sarvam, e.g.
                             sarvam/sarvam-105b-conversations (tuned for casual multi-turn chat —
                             use sarvam/sarvam-105b instead only for its bigger 128K context or
                             deeper reasoning; it reads flatter/less warm in testing).
    PROMPT_CACHE_ENABLED   — true/false, default: on for anthropic, OFF for bedrock/sarvam until
                             you've verified cache support works there via litellm. Flip to true
                             once confirmed — no code change needed either way.
    WEB_SEARCH_MODEL       — Anthropic model for web search, default claude-haiku-4-5
    MULTILINGUAL_MODEL     — Anthropic model for GJ/MH/DL region-tagged replies (app/region.py),
                             default anthropic/claude-sonnet-5-5. Always Claude regardless of
                             LLM_PROVIDER — see its field docstring.
    LLM_FALLBACK_MODEL     — optional litellm model string (e.g. bedrock/global.anthropic.claude-
                             sonnet-4-6). When set, every chat completion call is routed through a
                             litellm.Router: if LLM_MODEL (or MULTILINGUAL_MODEL) is rate-limited,
                             times out, or errors, the request automatically retries against this
                             model instead of failing outright. Blank (default) = off, unchanged
                             behavior. Needs that model's own credentials configured too.
    SYSTEM_PROMPT_FILE     — path to base system-prompt markdown file
    CORS_ORIGINS           — comma-separated list of allowed CORS origins
    PORT                   — uvicorn port
    WEAVIATE_URL           — Weaviate URL, self-hosted or Cloud (optional, enables RAG)
    WEAVIATE_API_KEY       — Weaviate Cloud admin API key (leave blank for self-hosted)
    MCP_SERVER_URL         — bucketlistt MCP server URL (optional, enables live catalog tools)
    REDIS_URL              — Redis URL (optional, MCP result cache + chat session store)
    SESSION_TTL_SECONDS    — chat session TTL in Redis, default 86400 (24h, matching WhatsApp's
                             own 24h customer-service messaging window)
    LOGIN_PROMPT_AFTER     — user messages before showing the login-details prompt, default 3
    MAX_MESSAGES_PER_SESSION — user messages allowed per chat session before the CRM channel
                             hands off to a human instead of calling the LLM, default 25
    CHAT_API_KEY           — optional; when set, POST /api/chat and /api/session/user-info need
                             `Authorization: Bearer <key>`, and valid-key calls skip the rate limit
    PARTNER_API_KEY        — optional second key for another website: chat endpoints only, session_id
                             must start with "partner-"
    CHAT_LIMIT_PER_MINUTE  — per-IP /api/chat limit for callers without a valid key, default 20
    CHAT_KEY_LIMIT_PER_MINUTE — combined limit for all requests with a valid key, default 120 (0 = off)
    TRUSTED_PROXY_HOPS     — reverse proxies appending to X-Forwarded-For, default 1 (client IP is
                             taken that many entries from the right; 0 = ignore the header)
    WHATSAPP_PERSONA_NAME  — first name of the WhatsApp-only female persona (channel="whatsapp"), default Prachi
    LOG_HASH_KEY           — secret for hashing session ids in logs (random per run if unset; set it to
                             follow one chat across restarts/workers)
    DOCS_ENABLED           — true to keep /docs and /openapi.json when CHAT_API_KEY is set, default false
    DASHBOARD_API_KEY      — bearer token guarding GET /api/admin/session-summaries (optional,
                             endpoints return 503 if unset — see app/dashboard.py)
    FOLLOWUP_SCHEDULE_MINUTES — comma list: minutes of silence after the bot's last message before
                             follow-up 1, 2, 3...; default 15,360 (see app/followup.py)
    IDLE_SUMMARY_MINUTES   — inactivity before a session is summarized for the dashboard, default 15
    SUMMARY_WEBHOOK_URL    — optional; POSTed with every newly generated session summary
                             (see app/dashboard.py _send_webhook). Blank = feature off.
    SUMMARY_WEBHOOK_SECRET — optional HMAC-SHA256 secret used to sign SUMMARY_WEBHOOK_URL
                             deliveries (X-Webhook-Signature header). Recommended whenever
                             SUMMARY_WEBHOOK_URL is set; deliveries go out unsigned without it.
    OFFER_HISTORY_KEEP     — old versions kept per offer for rollback, default 20
    OFFER_HISTORY_DAYS     — how long old offer versions are kept, default 180
"""
import os
from typing import Literal, Optional

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration for the chatbot backend.

    Every field is overridable via an environment variable of the same
    name (case-insensitive) or via a `.env` file in the working directory.
    """

    anthropic_api_key: str
    openai_api_key: str = ""
    sarvam_api_key: str = ""
    # Bedrock: litellm/boto3 read these two straight from os.environ (AWS convention), so
    # they must be mirrored there below like the other provider keys, not just declared here.
    aws_bearer_token_bedrock: str = ""
    aws_region_name: str = ""
    # Which provider litellm's completion calls should use. The real routing comes from
    # LLM_MODEL's prefix (litellm reads that); this picks the prompt_caching_enabled default
    # below and the system-message shape (see build_messages). Switching provider = set this +
    # LLM_MODEL + that provider's credentials, nothing else.
    llm_provider: Literal["anthropic", "bedrock", "sarvam"] = "anthropic"
    llm_model: str = "anthropic/claude-sonnet-5-5"
    # None = auto (on for anthropic, off for bedrock until verified — see prompt_caching_enabled).
    prompt_cache_enabled: Optional[bool] = None
    web_search_model: str = "claude-haiku-4-5"
    # The GJ/MH/DL multilingual reply style (app/region.py) always answers via this model,
    # regardless of LLM_PROVIDER/LLM_MODEL — same carve-out as web_search_model above, for the
    # same reason: tested and approved on Claude specifically, so switching the main provider
    # must never silently change these replies.
    multilingual_model: str = "anthropic/claude-sonnet-5-5"
    # Opt-in cross-provider fallback (see LLM_FALLBACK_MODEL above). Blank = disabled.
    llm_fallback_model: str = ""
    system_prompt_file: str = "data/knowledge_base.md"
    cors_origins: str = "http://localhost:5173"
    port: int = 8000
    # Weaviate vector DB for RAG — optional; if blank, falls back to flat file KB
    weaviate_url: str = ""
    weaviate_api_key: str = ""
    # bucketlistt MCP server — read-only catalog tools only, see app/mcp_client.py
    mcp_server_url: str = ""
    # Redis — MCP result cache (app/cache.py) and chat session store /
    # login-prompt trigger (app/session_store.py). Optional; both features
    # no-op if unset or unreachable.
    redis_url: str = "redis://localhost:6379/0"
    session_ttl_seconds: int = 86400         # 24 hours — matches WhatsApp's own customer-service window
    login_prompt_after: int = 3              # prompt after 3 user messages
    max_messages_per_session: int = 25       # past this, the CRM channel hands off to a human
    # Machine-to-machine callers (e.g. the WhatsApp CRM). Blank = /api/chat
    # stays open exactly as before (the browser frontend can't hold a secret).
    # Set it on a dedicated deployment to require `Authorization: Bearer <key>`;
    # requests carrying a valid key also skip the per-IP rate limit.
    chat_api_key: str = ""
    # A second key for another website: /api/chat and /api/v2/chat[/stream] only, with its own
    # rate-limit bucket; its session_ids must start with "partner-". Blank = off.
    partner_api_key: str = ""
    chat_limit_per_minute: int = 20          # per-IP, requests without a valid key
    # Ceiling on ALL requests carrying a valid key combined, so a leaked key can't
    # run up an unbounded LLM bill. 0 = off. Generous: the CRM sends ~1 call per customer message.
    chat_key_limit_per_minute: int = 120
    # Outbound: Bucky -> CRM reaction calls (app/reactions.py), POST {crm_reactions_url}, auth
    # header x-bucky-api-key: {crm_reactions_api_key}. A different key from chat_api_key above —
    # that one authenticates the CRM calling us, this one authenticates us calling the CRM.
    # Blank = feature off (a reaction is never essential, so no reply is ever held up for it).
    crm_reactions_url: str = ""
    crm_reactions_api_key: str = ""
    # Kill switch, checked first in app.reactions.maybe_react: flip to false (no restart needed
    # beyond the container, no key to touch) if reactions misbehave in production. Separate from
    # blanking crm_reactions_url/key above so on-call doesn't have to find and re-enter a secret
    # to turn this back on later.
    reactions_enabled: bool = True
    # How many reverse proxies sit in front of the app and append to X-Forwarded-For.
    # The client IP is the entry that many places from the RIGHT (the left side is
    # caller-controlled and spoofable). 0 = ignore the header, use the socket address.
    trusted_proxy_hops: int = 1
    # The WhatsApp-only persona's name (data/whatsapp_persona.md). The website chat never uses it.
    whatsapp_persona_name: str = "Prachi"
    # Secret key for the log-safe session id hash (app/session_store.mask_session_id). Empty = random per run.
    log_hash_key: str = ""
    # /docs, /redoc and /openapi.json are hidden when CHAT_API_KEY is set, unless this is true.
    docs_enabled: bool = False
    # Employee-dashboard session summaries — see app/dashboard.py. Idle-scan
    # runs regardless of REDIS_URL/DASHBOARD_API_KEY; it just no-ops without
    # them (nothing to scan / no way to authenticate reads).
    dashboard_api_key: str = ""              # blank = /api/admin/* returns 503
    followup_schedule_minutes: str = "15,360"              # when the CRM should ask for each follow-up
    idle_summary_minutes: int = 15           # inactivity before summarizing a session
    idle_scan_interval_seconds: int = 300    # how often to check for idle sessions
    # Push delivery of generated summaries to an external system — optional,
    # blank = off. See app/dashboard.py _send_webhook for retry/signing.
    summary_webhook_url: str = ""
    summary_webhook_secret: str = ""

    # SMTP for out-of-credits / critical error notifications
    smtp_server: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_to: str = ""
    llm_health_enabled: bool = True          # hourly 1-token LLM ping; failure emails SMTP_TO
    llm_health_interval_seconds: int = 3600

    # Attachments (§4) — all optional; the feature no-ops if attachment_ids
    # is never sent, same pattern as MCP_SERVER_URL/WEAVIATE_URL.
    attachments_dir: str = "/tmp/chatbot-attachments"  # local disk, TTL-swept — see app/dashboard.py
    attachment_max_image_mb: int = 10       # matches Claude's own per-image cap
    attachment_max_pdf_mb: int = 32         # matches Claude's request-body cap for documents
    attachment_max_docx_mb: int = 8
    attachment_max_per_message: int = 5
    clamd_host: str = "localhost"
    clamd_port: int = 3310

    # SQLite file: feedback inbox, editable-prompt store + history, reply log (app/db.py).
    # In Docker point this at a mounted volume or it is lost on redeploy.
    db_path: str = "data/bucky.db"
    # Feedback from the CRM (POST /api/v2/feedback): hard caps on one request.
    feedback_max_bytes: int = 1_000_000
    feedback_max_messages: int = 500
    # Editable prompts: how many OLD versions to keep per prompt, and for how long.
    prompt_history_keep: int = 5
    prompt_history_days: int = 45
    # Largest an editable prompt may be, and the smallest a change may shrink it to (fraction of the old text).
    prompt_max_bytes: int = 120_000
    prompt_min_ratio: float = 0.5
    # Guards /api/admin/prompts/* and /api/admin/feedback/*. Blank = those endpoints return 503.
    admin_api_key: str = ""
    # The proposer turns approved feedback into DRAFT prompt edits (a human still approves them). Off by default.
    proposer_enabled: bool = False
    proposer_model: str = ""                 # blank = use llm_model
    proposer_interval_seconds: int = 600
    # A draft changing the live prompt's length by at least this fraction gets a BIG CHANGE email (to SMTP_TO).
    big_change_ratio: float = 0.2
    # Dynamic offers (POST /api/admin/offers, see app/admin_offers.py): how many old versions of
    # each offer to keep, and for how long. Guarded by the same ADMIN_API_KEY as the prompts.
    offer_history_keep: int = 20
    offer_history_days: int = 180

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def _llm_provider_matches_model(self) -> "Settings":
        """Catch the classic footgun: flipping LLM_PROVIDER without also updating LLM_MODEL
        (or vice versa) leaves litellm routing to the wrong provider with a confusing runtime
        error. Fail fast at startup instead.
        """
        prefix = self.llm_model.split("/", 1)[0]
        if prefix != self.llm_provider:
            raise ValueError(
                f"LLM_PROVIDER={self.llm_provider!r} but LLM_MODEL={self.llm_model!r} starts "
                f"with {prefix!r} — set both together, e.g. LLM_MODEL="
                f"{self.llm_provider}/<model-id>."
            )
        return self

    @model_validator(mode="after")
    def _multilingual_model_has_known_provider(self) -> "Settings":
        """Same footgun as above, for MULTILINGUAL_MODEL: a typo'd or unsupported provider
        prefix would otherwise only surface as a confusing litellm error on a GJ/MH/DL reply,
        and only once someone writes in one of those languages.
        """
        prefix = self.multilingual_model.split("/", 1)[0]
        if prefix not in ("anthropic", "bedrock", "sarvam"):
            raise ValueError(
                f"MULTILINGUAL_MODEL={self.multilingual_model!r} has an unrecognized provider "
                f"prefix {prefix!r} — expected anthropic/..., bedrock/... or sarvam/<model-id>."
            )
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        """CORS_ORIGINS as a list, split on commas, for use with CORSMiddleware."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def prompt_caching_enabled(self) -> bool:
        """Whether to add cache_control blocks to the system/tool messages.

        Explicit PROMPT_CACHE_ENABLED always wins. Otherwise: on for anthropic
        (today's behavior, unchanged), off for bedrock/sarvam until tested — see llm_provider.
        """
        if self.prompt_cache_enabled is not None:
            return self.prompt_cache_enabled
        return self.llm_provider == "anthropic"

    @property
    def system_prompt_as_string(self) -> bool:
        """Sarvam's API (via litellm) rejects a content-block-list system message with a 400 —
        it wants a single string there, unlike Anthropic/Bedrock. Confirmed by hand against the
        live API before wiring this in; see the Sarvam section of .env.example.

        Reflects the main LLM_PROVIDER only. build_messages() doesn't use this directly — it
        checks the model actually resolved for the call (region -> multilingual_model), since
        that can be Sarvam even while LLM_PROVIDER stays anthropic/bedrock.
        """
        return self.llm_provider == "sarvam"


settings = Settings()


def prompt_caching_enabled_for(model: str) -> bool:
    """Same policy as Settings.prompt_caching_enabled, but for a specific model string rather
    than the main LLM_MODEL — use this wherever a call's model can differ from the main one
    (MULTILINGUAL_MODEL, LLM_FALLBACK_MODEL), so a Bedrock/Sarvam call never gets a cache_control
    block just because the main provider is Anthropic (or vice versa).
    """
    if settings.prompt_cache_enabled is not None:
        return settings.prompt_cache_enabled
    return model.split("/", 1)[0] == "anthropic"

# litellm and the Anthropic SDK read credentials from os.environ. If a key
# only came from a .env file (not an actual exported env var) it wouldn't be
# visible otherwise, so mirror them here.
os.environ.setdefault("ANTHROPIC_API_KEY", settings.anthropic_api_key)
if settings.openai_api_key:
    os.environ.setdefault("OPENAI_API_KEY", settings.openai_api_key)
if settings.sarvam_api_key:
    os.environ.setdefault("SARVAM_API_KEY", settings.sarvam_api_key)
if settings.aws_bearer_token_bedrock:
    os.environ.setdefault("AWS_BEARER_TOKEN_BEDROCK", settings.aws_bearer_token_bedrock)
if settings.aws_region_name:
    os.environ.setdefault("AWS_REGION_NAME", settings.aws_region_name)

# Optional cross-provider fallback (LLM_FALLBACK_MODEL) via litellm.Router: if the primary
# model for a call (LLM_MODEL or MULTILINGUAL_MODEL) is rate-limited/times out/errors after
# its own retries, the Router automatically retries the same request against the fallback
# model instead of failing it. None when LLM_FALLBACK_MODEL is unset, so behavior is unchanged.
llm_router: "litellm.Router | None" = None
if settings.llm_fallback_model:
    import litellm

    _fallback_map: dict[str, list[str]] = {}
    for _primary in {settings.llm_model, settings.multilingual_model}:
        if _primary and _primary != settings.llm_fallback_model:
            _fallback_map.setdefault(_primary, []).append(settings.llm_fallback_model)
    _model_names = set(_fallback_map) | {settings.llm_fallback_model}
    llm_router = litellm.Router(
        model_list=[{"model_name": m, "litellm_params": {"model": m}} for m in _model_names],
        fallbacks=[{k: v} for k, v in _fallback_map.items()],
    )


async def llm_acompletion(**kwargs):
    """litellm.acompletion, routed through llm_router when LLM_FALLBACK_MODEL is set.

    Drop-in replacement for a direct `litellm.acompletion(**kwargs)` call — same kwargs,
    same return shape (including streaming). With no fallback configured this just calls
    litellm.acompletion directly, so behavior is identical to before this existed.
    """
    import litellm

    if llm_router is not None:
        return await llm_router.acompletion(**kwargs)
    return await litellm.acompletion(**kwargs)

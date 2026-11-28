"""Tests for app/mcp_client.py's result post-processing.

Covers the one behavioral difference get_activities_summary has from every
other catalog tool: it is exempt from MAX_TOOL_RESULT_CHARS truncation (see
_postprocess). Everything else still truncates as before.
"""
import asyncio
import json
import time
from contextlib import asynccontextmanager

import pytest
from app import mcp_client, offer_store
from app.mcp_client import MAX_TOOL_RESULT_CHARS, _postprocess, _active_closure, _DotDict

_BIG_PAYLOAD = json.dumps([{"title": "x" * 200, "_id": str(i)} for i in range(200)])
assert len(_BIG_PAYLOAD) > MAX_TOOL_RESULT_CHARS  # sanity: the fixture is actually big enough


@pytest.mark.asyncio
async def test_fresh_session_times_out_instead_of_hanging_forever(monkeypatch):
    """Regression for the incident where a wedged MCP server (bad DNS/cert)
    hung session.initialize() forever with no timeout, and an external
    cancellation mid-handshake corrupted anyio's cancel scopes and crashed
    the whole SSE response instead of failing cleanly. _fresh_session must
    now bound the wait and clean up its own stack on failure."""
    closed = []

    @asynccontextmanager
    async def fake_transport(*args, **kwargs):
        yield ("read", "write", None)

    class _FakeSession:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            closed.append("session")

        async def initialize(self):
            await asyncio.sleep(10)  # simulates the wedged server — never returns

    monkeypatch.setattr(mcp_client, "streamablehttp_client", fake_transport)
    monkeypatch.setattr(mcp_client, "ClientSession", _FakeSession)
    monkeypatch.setattr(mcp_client, "_MCP_CONNECT_TIMEOUT_SECONDS", 0.05)

    t0 = time.monotonic()
    with pytest.raises(asyncio.TimeoutError):
        await mcp_client._fresh_session()
    elapsed = time.monotonic() - t0

    assert elapsed < 1.0, "should fail fast on the configured timeout, not hang"
    assert "session" in closed, "the partially-opened stack must be cleaned up, not leaked"


@pytest.mark.asyncio
async def test_get_activities_summary_is_not_truncated():
    result = await _postprocess("get_activities_summary", _BIG_PAYLOAD, {})
    assert len(result["result"]) > MAX_TOOL_RESULT_CHARS
    assert "[truncated" not in result["result"]


@pytest.mark.asyncio
async def test_other_tools_still_get_truncated():
    result = await _postprocess("get_activities", _BIG_PAYLOAD, {})
    assert "[truncated" in result["result"]
    assert len(result["result"]) <= MAX_TOOL_RESULT_CHARS + len("\n...[truncated; use a more specific query or `select`]")

@pytest.mark.asyncio
async def test_search_tool_result_carries_a_matching_running_offer_as_a_separate_hint():
    offer_store.create({"name": "Bungee+Rafting Combo", "body": "Save big", "tags": ["bungee"]}, "tester")
    result = await _postprocess("search_activities_by_destination_and_tag", '{"data":[]}', {"tag": "bungee"})
    assert "Bungee+Rafting Combo" in result["_live_offer"]
    assert "do NOT lead with these" in result["_live_offer"]
    assert "availability" in result["_hint"]   # the existing hint is still there, untouched


@pytest.mark.asyncio
async def test_search_tool_result_has_no_offer_hint_when_nothing_matches():
    result = await _postprocess("search_activities_by_destination_and_tag", '{"data":[]}', {"tag": "paragliding"})
    assert "_live_offer" not in result


def test_active_closure():
    closures = [
        {"isActive": True, "startDate": "2026-07-01", "endDate": "2026-09-30", "message": "Closed for monsoon"}
    ]
    # Within date
    assert _active_closure(closures, "2026-08-15") is not None
    # Boundary dates
    assert _active_closure(closures, "2026-07-01") is not None
    assert _active_closure(closures, "2026-09-30") is not None
    # Outside dates
    assert _active_closure(closures, "2026-10-01") is None
    
    # Inactive closure
    closures[0]["isActive"] = False
    assert _active_closure(closures, "2026-08-15") is None

    # Empty array
    assert _active_closure([], "2026-08-15") is None


def test_dotdict_supports_dual_access_for_litellm_transform():
    """Regression for a bug that silently broke the get_time_slots closure
    check in production: the supplementary lookup in _postprocess builds a
    fake tool-call object that needs BOTH .function.name (call_catalog_tool
    reads it via attribute) AND ["function"]["name"] (litellm's internal MCP
    transform reads it via subscript). A plain pydantic BaseModel only
    supports the former, so every real call raised
    `TypeError: 'DummyCall' object is not subscriptable`, was swallowed by a
    bare except, and every empty-slots closure check silently fell back to
    the generic "try other providers" hint instead of ever reporting a
    closure. _DotDict (also reused by app.llm for real streamed tool calls)
    supports both.
    """
    from litellm.experimental_mcp_client.tools import (
        transform_openai_tool_call_request_to_mcp_tool_call_request,
    )

    call = _DotDict(function=_DotDict(name="get_activity", arguments='{"identifier": "x"}'))
    assert call.function.name == "get_activity"  # attribute access
    params = transform_openai_tool_call_request_to_mcp_tool_call_request(openai_tool=call)
    assert params.name == "get_activity"  # subscript access under the hood


@pytest.mark.asyncio
async def test_empty_slots_hint_reports_closure_when_activity_is_closed(monkeypatch):
    """Regression for a second bug in the same supplementary-lookup block:
    get_activity's real shape is {"success": bool, "data": {...activity
    fields...}}, and _slim() injects _closed_until into that nested "data"
    dict (where bucketlisttSeasonalClosures actually lives) — not at the top
    level. The lookup code checked `"_closed_until" in res_obj` (top level),
    which is always False for a real response, so the closure was silently
    never detected even once the lookup call itself stopped crashing.
    """
    import app.mcp_client as mc

    async def fake_call_catalog_tool(tool_call, session=None):
        return {
            "result": json.dumps({
                "success": True,
                "data": {
                    "_closed_until": "2026-09-30",
                    "_closure_reason": "Closed for monsoon",
                },
            })
        }

    monkeypatch.setattr(mc, "call_catalog_tool", fake_call_catalog_tool)
    result = await mc._postprocess(
        "get_time_slots",
        json.dumps({"slots": []}),
        {"activityId": "abc123", "date": "2026-08-22"},
    )
    assert "CLOSED for the season until 2026-09-30" in result["_hint"]
    assert "Closed for monsoon" in result["_hint"]

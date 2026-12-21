"""Live Exotel PSTN Telephony Adapter (App Bazaar Voicebot AgentStream, Calls/connect, Passthru & Status).

Reuses the verified Exotel API contracts from ProductX:
- Outbound Calls/connect: POST https://{EXOTEL_SUBDOMAIN}/v1/Accounts/{EXOTEL_ACCOUNT_SID}/Calls/connect
- Hangup: POST https://{EXOTEL_SUBDOMAIN}/v1/Accounts/{EXOTEL_ACCOUNT_SID}/Calls/{CallSid} (Status=completed)
- AgentStream bidirectional WebSocket: WS /ws/exotel/stream (8 kHz / 16 kHz 16-bit mono PCM)
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import math
import re
import struct
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from psycopg.types.json import Jsonb

from app.agent.tools import ToolContext, identify_retailer, request_human_handoff, save_callback_request
from app.api.call_store import (
    abandon_open_drafts_for_call,
    append_transcript_entries,
    build_agent_call_context,
    get_agent_settings,
    get_last_confirmed_order_summary,
    greeting_for_retailer,
    infer_text_language,
    load_call_bundle,
    resolve_stt_language_hint,
    resolve_voice_for_lang,
)
from app.api.schemas import OutboundCallRequest
from app.config import Settings
from app.db.pool import call_scoped_transaction
from app.db.seed import get_stt_keyterms
from app.logging_setup import get_logger
from app.telephony.audio import (
    EnergyVAD,
    chunk_pcm_for_exotel,
    compute_pcm_rms,
    pcm16_to_wav_bytes,
    resample_pcm16,
    wav_bytes_to_pcm16,
)
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, current_trace_id_hex, get_tracer
from app.voice.stt import transcribe_audio
from app.voice.tts import resolve_tts_routing, synthesize_speech

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.telephony.exotel")
telephony_router = APIRouter(tags=["telephony"])

_BACKCHANNEL_PHRASES = {
    "te-IN": "ఒక్క నిమిషం అండీ, స్టాక్ చూస్తున్నాను.",
    "hi-IN": "जी, एक सेकंड स्टॉक देख रहा हूँ।",
    "en-IN": "One second, checking stock.",
}
_BACKCHANNEL_CHUNKS_CACHE: dict[tuple[str, str, str, int], list[bytes]] = {}


def clear_backchannel_cache() -> None:
    """Clear cached Exotel PCM backchannel clips after voice/provider settings change."""
    _BACKCHANNEL_CHUNKS_CACHE.clear()


def _generate_hold_ringback_chunks(sample_rate: int) -> list[bytes]:
    """Synthesize a soft 0.6s dual-tone ringback/hold chime in 16-bit PCM (zero API cost)."""
    num_samples = int(sample_rate * 0.6)
    samples = [
        int(1100 * 0.5 * (math.sin(2 * math.pi * 440.0 * i / sample_rate) + math.sin(2 * math.pi * 480.0 * i / sample_rate)))
        for i in range(num_samples)
    ]
    pcm = struct.pack(f"<{num_samples}h", *samples)
    return chunk_pcm_for_exotel(pcm, sample_rate=sample_rate)


def _mask_phone(phone: str) -> str:
    cleaned = phone.strip()
    if len(cleaned) <= 4:
        return cleaned
    return f"{cleaned[:3]}***{cleaned[-4:]}"


def _extract_exotel_call_sid(resp: httpx.Response) -> str:
    """Extract Exotel Call Sid from JSON or XML response body."""
    content_type = (resp.headers.get("content-type") or "").lower()
    raw_text = (resp.text or "").strip()
    if "json" in content_type or raw_text.startswith("{"):
        try:
            body = resp.json()
            call_obj = body.get("Call") or body.get("call") or body
            if isinstance(call_obj, dict):
                sid = call_obj.get("Sid") or call_obj.get("sid") or ""
                if sid:
                    return str(sid)
        except Exception:
            pass
    if raw_text.startswith("<"):
        try:
            root = ET.fromstring(raw_text)
            sid_el = root.find(".//Sid")
            if sid_el is not None and sid_el.text:
                return sid_el.text.strip()
        except ET.ParseError:
            pass
    return ""


async def initiate_exotel_outbound_call(
    *,
    to_number: str,
    call_id: uuid.UUID,
    settings: Settings,
    from_number: str | None = None,
    bridge_to_number: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Place an outbound Voice AI or bridge call via Exotel's v1 Calls/connect API."""
    missing = []
    if not settings.exotel_account_sid.strip():
        missing.append("EXOTEL_ACCOUNT_SID")
    if not settings.exotel_api_key.strip():
        missing.append("EXOTEL_API_KEY")
    if not settings.exotel_api_token.strip():
        missing.append("EXOTEL_API_TOKEN")
    if not settings.resolved_exophone:
        missing.append("EXOTEL_EXOPHONE")

    flow_url = settings.resolved_exotel_flow_url
    stream_wss = settings.exotel_stream_wss_url
    if not bridge_to_number and not flow_url and not stream_wss:
        missing.append("PUBLIC_BASE_URL/PUBLIC_WS_URL (or EXOTEL_FLOW_URL)")
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Missing required Exotel configuration: {', '.join(missing)}",
        )

    subdomain = settings.normalized_exotel_subdomain
    endpoint = f"https://{subdomain}/v1/Accounts/{settings.exotel_account_sid.strip()}/Calls/connect"

    form_data: dict[str, str] = {
        "From": (from_number or to_number).strip(),
        "CallerId": settings.resolved_exophone,
        "CustomField": str(call_id),
    }
    if bridge_to_number:
        form_data["To"] = bridge_to_number.strip()
    elif flow_url:
        form_data["Url"] = flow_url
    else:
        form_data["StreamUrl"] = stream_wss
        form_data["StreamType"] = "bidirectional"

    if settings.exotel_status_callback_url:
        form_data["StatusCallback"] = settings.exotel_status_callback_url

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=15.0)
    try:
        resp = await client.post(
            endpoint,
            auth=(settings.exotel_api_key.strip(), settings.exotel_api_token.strip()),
            data=form_data,
            headers={"Accept": "application/json"},
        )
    except Exception as exc:
        logger.exception("exotel_outbound_call_request_failed")
        raise HTTPException(status_code=502, detail=f"Exotel API error: {exc}") from exc
    finally:
        if owns_client:
            await client.aclose()

    if resp.status_code < 200 or resp.status_code >= 300:
        clean_body = re.sub(r"\s+", " ", resp.text or "").strip()[:300]
        logger.error("exotel_api_rejected", status_code=resp.status_code, body=clean_body)
        raise HTTPException(
            status_code=502,
            detail=f"Exotel API error (HTTP {resp.status_code}): {clean_body or 'Request rejected'}",
        )

    return {
        "call_id": str(call_id),
        "exotel_call_sid": _extract_exotel_call_sid(resp),
        "mode": "bridge" if bridge_to_number else ("flow" if flow_url else "agentstream"),
        "stream_url": stream_wss,
        "flow_url": flow_url,
        "status": "ringing",
    }


async def hangup_exotel_call(
    call_sid: str,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> bool:
    """Terminate an active Exotel call leg via POST /Calls/{CallSid}."""
    cleaned = (call_sid or "").strip()
    if not cleaned or not settings.exotel_configured:
        return False

    endpoint = (
        f"https://{settings.normalized_exotel_subdomain}/v1/Accounts/"
        f"{settings.exotel_account_sid.strip()}/Calls/{cleaned}"
    )
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await client.post(
            endpoint,
            auth=(settings.exotel_api_key.strip(), settings.exotel_api_token.strip()),
            data={"Status": "completed"},
            headers={"Accept": "application/json"},
        )
        return 200 <= resp.status_code < 300
    except Exception as exc:
        logger.warning("exotel_hangup_failed", call_sid=cleaned, error=str(exc))
        return False
    finally:
        if owns_client:
            await client.aclose()


def _verify_webhook_token(request: Request, settings: Settings) -> None:
    expected = settings.webhook_shared_token.strip()
    if not expected:
        return
    provided = (
        request.query_params.get("token")
        or request.headers.get("x-webhook-token")
        or request.headers.get("x-exotel-token")
        or ""
    ).strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="Invalid webhook token")


def _verify_admin_api_key(request: Request, settings: Settings) -> None:
    expected = settings.admin_api_key.strip()
    if not expected:
        return
    provided = (request.headers.get("x-admin-api-key") or "").strip()
    if not provided:
        auth_hdr = (request.headers.get("authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            provided = auth_hdr[7:].strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing admin API key")


async def _parse_exotel_webhook_payload(request: Request) -> dict[str, str]:
    """Read parameters cleanly from Exotel GET query string, POST form, or JSON body."""
    params: dict[str, str] = {k: str(v) for k, v in request.query_params.items()}
    if request.method in ("POST", "PUT"):
        ctype = (request.headers.get("content-type") or "").lower()
        if "json" in ctype:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    params.update({k: str(v) for k, v in body.items() if v is not None})
            except Exception:
                pass
        else:
            try:
                form = await request.form()
                params.update({k: str(v) for k, v in form.items()})
            except Exception:
                pass
    return params


async def _find_session_by_webhook_params(conn: Any, params: dict[str, str]) -> dict[str, Any] | None:
    custom = (params.get("CustomField") or params.get("custom_field") or params.get("call_id") or "").strip()
    call_sid = (params.get("CallSid") or params.get("call_sid") or "").strip()

    if custom:
        try:
            cid = uuid.UUID(custom)
            row = await (await conn.execute("SELECT * FROM call_sessions WHERE id = %s", (cid,))).fetchone()
            if row:
                return row
        except ValueError:
            pass
    if call_sid:
        return await (
            await conn.execute(
                "SELECT * FROM call_sessions WHERE exotel_call_sid = %s ORDER BY started_at DESC LIMIT 1",
                (call_sid,),
            )
        ).fetchone()
    return None


@telephony_router.get("/api/telephony/status")
async def telephony_status(request: Request) -> dict[str, Any]:
    """Report live Exotel readiness and exact App Bazaar / webhook URLs."""
    settings: Settings = request.app.state.settings
    missing = []
    if not settings.exotel_account_sid.strip():
        missing.append("EXOTEL_ACCOUNT_SID")
    if not settings.exotel_api_key.strip():
        missing.append("EXOTEL_API_KEY")
    if not settings.exotel_api_token.strip():
        missing.append("EXOTEL_API_TOKEN")
    if not settings.resolved_exophone:
        missing.append("EXOTEL_EXOPHONE")
    if not settings.resolved_public_ws_base:
        missing.append("PUBLIC_BASE_URL / PUBLIC_WS_URL")

    return {
        "ready": len(missing) == 0,
        "exotel_configured": settings.exotel_configured,
        "missing": missing,
        "subdomain": settings.normalized_exotel_subdomain,
        "exophone_masked": _mask_phone(settings.resolved_exophone) if settings.resolved_exophone else "",
        "exophone_configured": bool(settings.resolved_exophone),
        "sample_rate": settings.exotel_sample_rate,
        "handoff_mode": settings.exotel_handoff_mode,
        "flow_configured": bool(settings.resolved_exotel_flow_url),
        "shopkeeper_configured": bool(settings.shopkeeper_phone.strip()),
        "shopkeeper_masked": _mask_phone(settings.shopkeeper_phone) if settings.shopkeeper_phone.strip() else "",
        "public_base_url": settings.resolved_public_base_url,
        "stream_wss_url": settings.exotel_stream_wss_url,
        "passthru_url": settings.exotel_passthru_url,
        "status_callback_url": settings.exotel_status_callback_url,
    }


@telephony_router.post("/api/telephony/call-out")
async def start_outbound_phone_call(body: OutboundCallRequest, request: Request) -> dict[str, Any]:
    """Initiate a real outbound Exotel PSTN call to a retailer's phone number."""
    settings: Settings = request.app.state.settings
    _verify_admin_api_key(request, settings)
    pool = request.app.state.db_pool
    phone = body.phone_number.strip()
    if not phone:
        raise HTTPException(status_code=400, detail="phone_number is required")

    call_id = uuid.uuid4()
    with tracer.start_as_current_span("exotel.call_out") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
        trace_id = current_trace_id_hex()

        retailer = None
        async with pool.connection() as conn:
            if body.retailer_id is not None:
                retailer = await (
                    await conn.execute("SELECT * FROM retailers WHERE id = %s", (body.retailer_id,))
                ).fetchone()
            if not retailer:
                digits = re.sub(r"\D", "", phone)
                tail = digits[-10:] if len(digits) >= 10 else digits
                if tail:
                    retailer = await (
                        await conn.execute(
                            "SELECT * FROM retailers WHERE regexp_replace(phone, '\\D', '', 'g') LIKE %s LIMIT 1",
                            (f"%{tail}",),
                        )
                    ).fetchone()

            lang = (retailer or {}).get("preferred_lang") or "hi-IN"
            retailer_id = (retailer or {}).get("id")
            await conn.execute(
                """
                INSERT INTO call_sessions (id, retailer_id, caller_phone, direction, language, status)
                VALUES (%s, %s, %s, 'outbound', %s, 'ringing')
                """,
                (call_id, retailer_id, phone, lang),
            )

        async with call_scoped_transaction(pool, call_id) as conn:
            await conn.execute(
                """
                INSERT INTO orders (call_id, retailer_id, status)
                VALUES (%s, %s, 'draft')
                ON CONFLICT DO NOTHING
                """,
                (call_id, retailer_id),
            )

        try:
            exo_res = await initiate_exotel_outbound_call(
                to_number=phone,
                call_id=call_id,
                settings=settings,
                http_client=getattr(request.app.state, "voice_http_client", None),
            )
        except Exception:
            async with pool.connection() as conn:
                await conn.execute(
                    "UPDATE call_sessions SET status = 'failed', ended_at = NOW() WHERE id = %s",
                    (call_id,),
                )
            await abandon_open_drafts_for_call(pool, call_id)
            raise

        exotel_call_sid = exo_res.get("exotel_call_sid") or ""
        async with call_scoped_transaction(pool, call_id) as conn:
            await conn.execute(
                "UPDATE call_sessions SET exotel_call_sid = %s WHERE id = %s",
                (exotel_call_sid, call_id),
            )
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'exotel_outbound_initiated', 'info', %s)
                """,
                (
                    call_id,
                    trace_id,
                    Jsonb(
                        {
                            "to": _mask_phone(phone),
                            "exotel_call_sid": exotel_call_sid,
                            "mode": exo_res["mode"],
                        }
                    ),
                ),
            )

        bundle = await load_call_bundle(pool, call_id)
        await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
        return {**bundle, **exo_res}


@telephony_router.api_route("/api/telephony/exotel-passthru", methods=["GET", "POST"])
async def exotel_passthru(request: Request) -> dict[str, Any]:
    """App Bazaar Passthru endpoint controlling handoff routing to Connect applet."""
    settings: Settings = request.app.state.settings
    _verify_webhook_token(request, settings)
    params = await _parse_exotel_webhook_payload(request)
    pool = request.app.state.db_pool
    masked_shopkeeper = _mask_phone(settings.shopkeeper_phone.strip()) if settings.shopkeeper_phone.strip() else ""

    with tracer.start_as_current_span("exotel.passthru") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        trace_id = current_trace_id_hex()
        dial_status = (params.get("DialCallStatus") or params.get("Status") or "").strip().lower()
        async with pool.connection() as conn:
            session = await _find_session_by_webhook_params(conn, params)
            if not session:
                return {
                    "ok": False,
                    "handoff": False,
                    "status": "not_found",
                    "shopkeeper_phone": masked_shopkeeper,
                }

            call_id = session["id"]
            span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
            if dial_status in ("no-answer", "busy", "failed", "canceled"):
                await conn.execute(
                    "UPDATE call_sessions SET status = 'no_answer' WHERE id = %s",
                    (call_id,),
                )
            elif dial_status in ("completed", "answered", "in-progress"):
                new_st = "human_connected" if session["status"] == "handoff_requested" else session["status"]
                await conn.execute("UPDATE call_sessions SET status = %s WHERE id = %s", (new_st, call_id))

        if dial_status in ("no-answer", "busy", "failed", "canceled"):
            ctx = ToolContext(pool=pool, call_id=call_id, trace_id=trace_id)
            await save_callback_request(
                ctx,
                preferred_time="As soon as available",
                reason=f"Shopkeeper Connect leg {dial_status}",
            )
            await abandon_open_drafts_for_call(pool, call_id)
            bundle = await load_call_bundle(pool, call_id)
            await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
            return {"ok": True, "handoff": False, "status": "no_answer", "call_id": str(call_id)}

        handoff_needed = session["status"] == "handoff_requested"
        async with call_scoped_transaction(pool, call_id) as conn:
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'exotel_passthru', 'info', %s)
                """,
                (call_id, trace_id, Jsonb({"handoff": handoff_needed, "dial_status": dial_status or None})),
            )

        return {
            "ok": True,
            "call_id": str(call_id),
            "handoff": handoff_needed,
            "status": session["status"],
            "shopkeeper_phone": masked_shopkeeper,
            "handoff_reason": session.get("handoff_reason") or "",
        }


@telephony_router.api_route("/api/telephony/exotel-status", methods=["GET", "POST"])
@telephony_router.post("/api/telephony/exotel/connect-callback")
async def exotel_status_callback(request: Request) -> dict[str, Any]:
    """Exotel StatusCallback webhook updating live call lifecycle (ringing/in_progress/human_connected/no_answer/completed)."""
    settings: Settings = request.app.state.settings
    _verify_webhook_token(request, settings)
    params = await _parse_exotel_webhook_payload(request)
    pool = request.app.state.db_pool

    with tracer.start_as_current_span("exotel.status_callback") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        trace_id = current_trace_id_hex()

        raw_status = (
            params.get("DialCallStatus")
            or params.get("CallStatus")
            or params.get("Status")
            or ""
        ).strip().lower()

        async with pool.connection() as conn:
            session = await _find_session_by_webhook_params(conn, params)
            if not session:
                return {"ok": False, "error": "session_not_found"}

            call_id = session["id"]
            span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
            cur_status = session["status"]
            new_status = cur_status
            ended = False

            if raw_status in ("in-progress", "answered"):
                new_status = "human_connected" if cur_status == "handoff_requested" else "in_progress"
            elif raw_status in ("no-answer", "busy", "failed", "canceled"):
                new_status = "no_answer"
                ended = True
            elif raw_status == "completed":
                if cur_status not in ("handoff_requested", "no_answer", "unanswered", "callback_scheduled"):
                    new_status = "completed"
                ended = cur_status not in ("handoff_requested",)

        async with call_scoped_transaction(pool, call_id) as conn:
            if ended:
                await conn.execute(
                    "UPDATE call_sessions SET status = %s, ended_at = COALESCE(ended_at, NOW()) WHERE id = %s",
                    (new_status, call_id),
                )
            else:
                await conn.execute(
                    "UPDATE call_sessions SET status = %s WHERE id = %s",
                    (new_status, call_id),
                )

            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'exotel_status_callback', 'info', %s)
                """,
                (call_id, trace_id, Jsonb({"raw_status": raw_status, "new_status": new_status, "params": params})),
            )

        if new_status in ("no_answer", "completed", "failed"):
            await abandon_open_drafts_for_call(pool, call_id)

        bundle = await load_call_bundle(pool, call_id)
        await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
        logger.info("exotel_status_callback", call_id=str(call_id), raw_status=raw_status, new_status=new_status)
        return {"ok": True, "call_id": str(call_id), "status": new_status}


async def _read_exotel_handshake(websocket: WebSocket) -> tuple[str, str, dict[str, str], int]:
    """Read Exotel AgentStream initial 'connected' + 'start' frames (snake_case & camelCase safe)."""
    msg: dict[str, Any] = {}
    for idx in range(10):
        raw = await websocket.receive_text()
        msg = json.loads(raw)
        logger.info("exotel_ws_handshake_frame", frame_index=idx + 1, ws_event=msg.get("event"), raw=raw[:400])
        if msg.get("event") == "start":
            break
    if msg.get("event") != "start":
        raise ValueError("Exotel WebSocket did not send a 'start' frame")

    start_info = msg.get("start") or {}
    stream_sid = str(
        start_info.get("stream_sid")
        or start_info.get("streamSid")
        or msg.get("stream_sid")
        or uuid.uuid4()
    )
    call_sid = str(
        start_info.get("call_sid")
        or start_info.get("callSid")
        or msg.get("call_sid")
        or ""
    )

    raw_custom = (
        start_info.get("custom_parameters")
        or start_info.get("customParameters")
        or start_info.get("CustomField")
        or {}
    )
    custom: dict[str, str] = {}
    if isinstance(raw_custom, str):
        try:
            parsed = json.loads(raw_custom)
            if isinstance(parsed, dict):
                custom = {str(k): str(v) for k, v in parsed.items() if v is not None}
            elif raw_custom.strip():
                custom = {"call_id": raw_custom.strip()}
        except json.JSONDecodeError:
            if raw_custom.strip():
                custom = {"call_id": raw_custom.strip()}
    elif isinstance(raw_custom, dict):
        custom = {str(k): str(v) for k, v in raw_custom.items() if v is not None}

    if not custom.get("call_id") and start_info.get("custom_field"):
        custom["call_id"] = str(start_info["custom_field"])
    if not custom.get("from_number"):
        caller_from = start_info.get("from") or start_info.get("From") or msg.get("from")
        if caller_from:
            custom["from_number"] = str(caller_from)
    if start_info.get("to") or start_info.get("To"):
        custom["to_number"] = str(start_info.get("to") or start_info.get("To"))

    media_format = start_info.get("media_format") or start_info.get("mediaFormat") or {}
    qp_rate = websocket.query_params.get("sample-rate") or websocket.query_params.get("sample_rate")
    try:
        sample_rate = int(media_format.get("sample_rate") or qp_rate or 8000)
    except (TypeError, ValueError):
        sample_rate = 8000
    if sample_rate <= 0:
        sample_rate = 8000

    return stream_sid, call_sid, custom, sample_rate


@dataclass
class _ExotelLiveRunner:
    websocket: WebSocket
    app: Any
    call_id: uuid.UUID
    stream_sid: str
    call_sid: str
    sample_rate: int
    caller_phone: str
    sequence_number: int = 0
    playback_task: asyncio.Task[None] | None = None
    playback_started_at: float = 0.0
    playback_echo_until: float = 0.0
    barge_in_frames: int = 0
    closing: bool = False
    utterance_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def cancel_playback(self) -> None:
        if self.playback_task and not self.playback_task.done():
            self.playback_task.cancel()
            try:
                await self.playback_task
            except asyncio.CancelledError:
                pass
            try:
                await self.websocket.send_json({"event": "clear", "stream_sid": self.stream_sid})
            except Exception:
                pass
        self.playback_task = None
        self.playback_echo_until = 0.0

    async def _get_backchannel_chunks(
        self,
        lang_code: str,
        speaker: str | None = None,
        *,
        tts_provider: str | None = None,
        cartesia_voice_id: str | None = None,
    ) -> list[bytes]:
        resolved_lang = lang_code if lang_code in _BACKCHANNEL_PHRASES else "hi-IN"
        resolved_provider = (tts_provider or "auto").strip().lower() or "auto"
        voice_key = (cartesia_voice_id or "").strip() or (speaker or "default")
        cache_key = (resolved_lang, resolved_provider, voice_key, self.sample_rate)
        if cache_key in _BACKCHANNEL_CHUNKS_CACHE:
            return _BACKCHANNEL_CHUNKS_CACHE[cache_key]

        settings: Settings = self.app.state.settings
        phrase = _BACKCHANNEL_PHRASES[resolved_lang]
        tts = await synthesize_speech(
            text=phrase,
            preferred_lang=resolved_lang,
            settings=settings,
            call_id=str(self.call_id),
            speech_sample_rate=self.sample_rate if self.sample_rate in (8000, 16000, 22050, 24000) else 16000,
            speaker_override=speaker,
            pace=1.05,
            http_client=getattr(self.app.state, "voice_http_client", None),
            tts_provider=resolved_provider,
            cartesia_voice_id=cartesia_voice_id,
        )
        if not tts.ok or not tts.audio_base64:
            return []
        def _decode_and_chunk() -> list[bytes]:
            wav_bytes = base64.b64decode(tts.audio_base64)
            pcm_bytes, wav_rate = wav_bytes_to_pcm16(wav_bytes)
            if wav_rate != self.sample_rate:
                pcm_bytes = resample_pcm16(pcm_bytes, wav_rate, self.sample_rate)
            return chunk_pcm_for_exotel(pcm_bytes, sample_rate=self.sample_rate)

        chunks = await asyncio.to_thread(_decode_and_chunk)
        _BACKCHANNEL_CHUNKS_CACHE[cache_key] = chunks
        return chunks

    async def _stream_pcm_chunks(self, chunks: list[bytes], label: str = "reply") -> None:
        await self.cancel_playback()
        total_audio_s = sum((len(c) / 2.0) / self.sample_rate for c in chunks)
        self.playback_started_at = time.monotonic()
        self.playback_echo_until = self.playback_started_at + total_audio_s + 0.35

        async def _send_chunks() -> None:
            logger.info(
                "exotel_tts_playback_starting",
                call_id=str(self.call_id),
                label=label,
                chunks=len(chunks),
                chunk_bytes=len(chunks[0]) if chunks else 0,
                sample_rate=self.sample_rate,
            )
            try:
                for idx, chunk in enumerate(chunks):
                    if self.closing:
                        break
                    await self.websocket.send_json(
                        {
                            "event": "media",
                            "stream_sid": self.stream_sid,
                            "media": {"payload": base64.b64encode(chunk).decode("ascii")},
                        }
                    )
                    if idx == 0:
                        logger.info("exotel_first_media_chunk_sent", call_id=str(self.call_id), label=label, bytes=len(chunk))
                    chunk_seconds = (len(chunk) / 2.0) / self.sample_rate
                    await asyncio.sleep(max(0.02, chunk_seconds * 0.85))
                logger.info("exotel_tts_playback_completed", call_id=str(self.call_id), label=label, chunks_sent=len(chunks))
            except asyncio.CancelledError:
                logger.info("exotel_tts_playback_cancelled", call_id=str(self.call_id), label=label)
                raise
            except Exception as exc:
                logger.exception("exotel_tts_playback_error", call_id=str(self.call_id), error=str(exc))

        self.playback_task = asyncio.create_task(_send_chunks())

    async def stream_tts_reply(
        self,
        text: str,
        lang_code: str,
        speaker_override: str | None = None,
        pace: float = 1.0,
        *,
        tts_provider: str | None = None,
        cartesia_voice_id: str | None = None,
    ) -> int:
        """Synthesize reply via Cartesia Sonic TTS and stream Exotel PCM frames."""
        settings: Settings = self.app.state.settings
        tts = await synthesize_speech(
            text=text,
            preferred_lang=lang_code,
            settings=settings,
            call_id=str(self.call_id),
            speech_sample_rate=self.sample_rate if self.sample_rate in (8000, 16000, 22050, 24000) else 16000,
            speaker_override=speaker_override,
            pace=pace,
            http_client=getattr(self.app.state, "voice_http_client", None),
            tts_provider=tts_provider,
            cartesia_voice_id=cartesia_voice_id,
        )
        if not tts.ok or not tts.audio_base64:
            logger.warning("exotel_tts_unavailable", call_id=str(self.call_id), error=tts.error)
            return tts.tts_ms

        def _decode_and_chunk() -> list[bytes]:
            wav_bytes = base64.b64decode(tts.audio_base64)
            pcm_bytes, wav_rate = wav_bytes_to_pcm16(wav_bytes)
            if wav_rate != self.sample_rate:
                pcm_bytes = resample_pcm16(pcm_bytes, wav_rate, self.sample_rate)
            return chunk_pcm_for_exotel(pcm_bytes, sample_rate=self.sample_rate)

        chunks = await asyncio.to_thread(_decode_and_chunk)
        await self._stream_pcm_chunks(chunks, label="reply")
        return tts.tts_ms

    async def handle_utterance(self, pcm_bytes: bytes) -> None:
        """Transcribe caller PCM burst, play quick filler if LLM is thinking, run LangGraph, and speak reply."""
        async with self.utterance_lock:
            min_pcm_bytes = int(self.sample_rate * 2 * 0.35)
            rms = compute_pcm_rms(pcm_bytes)
            if len(pcm_bytes) < min_pcm_bytes or rms < 180.0:
                logger.info(
                    "exotel_utterance_ignored_noise",
                    call_id=str(self.call_id),
                    bytes=len(pcm_bytes),
                    rms=round(rms, 1),
                )
                return

            pool = self.app.state.db_pool
            settings: Settings = self.app.state.settings
            t0 = time.perf_counter()

            bundle = await load_call_bundle(pool, self.call_id)
            session = bundle["session"]
            agent_cfg = await get_agent_settings(pool)
            stt_hint = resolve_stt_language_hint(agent_cfg, session.get("language"))

            wav_bytes = await asyncio.to_thread(pcm16_to_wav_bytes, pcm_bytes, self.sample_rate)
            keyterms = await get_stt_keyterms(pool, limit=50)
            stt = await transcribe_audio(
                audio_bytes=wav_bytes,
                filename="exotel_turn.wav",
                content_type="audio/wav",
                keyterms=keyterms,
                settings=settings,
                call_id=str(self.call_id),
                language_hint=stt_hint,
                http_client=getattr(self.app.state, "voice_http_client", None),
            )

            if not stt.ok:
                trace_id = current_trace_id_hex()
                async with pool.connection() as conn:
                    fail_row = await (
                        await conn.execute(
                            "UPDATE call_sessions SET stt_failure_count = COALESCE(stt_failure_count, 0) + 1 WHERE id = %s RETURNING stt_failure_count",
                            (self.call_id,),
                        )
                    ).fetchone()
                    new_fail_count = int((fail_row or {}).get("stt_failure_count") or 1)
                async with call_scoped_transaction(pool, self.call_id) as conn:
                    await conn.execute(
                        """
                        INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                        VALUES (%s, %s, 'stt_error', 'warning', %s)
                        """,
                        (
                            self.call_id,
                            trace_id,
                            Jsonb({"channel": "exotel_pstn", "attempt": new_fail_count, "error": stt.error, "stt_ms": stt.stt_ms}),
                        ),
                    )

                err_lang = stt_hint if stt_hint in ("te-IN", "hi-IN", "en-IN") else "hi-IN"
                if new_fail_count >= 3:
                    ctx = ToolContext(
                        pool=pool,
                        call_id=self.call_id,
                        order_id=(bundle.get("draft") or {}).get("order_id"),
                        retailer_id=session.get("retailer_id"),
                        trace_id=trace_id,
                    )
                    await request_human_handoff(
                        ctx,
                        reason="repeated_stt_failure",
                        summary=f"PSTN speech recognition failed {new_fail_count} times ({stt.error}). Escalated to shopkeeper.",
                    )
                    if err_lang == "te-IN":
                        esc_msg = "క్షమించండి, మీ వాయిస్ సరిగ్గా వినిపించడం లేదు. ఇప్పుడే షాప్ ఓనర్‌కు కాల్ కలుపుతున్నాను, లైన్‌లో ఉండండి."
                    elif err_lang == "en-IN":
                        esc_msg = "Sorry, the audio is still unclear. I'm ringing the shopkeeper now with your details—please hold."
                    else:
                        esc_msg = "माफ़ कीजिए, आवाज़ साफ़ नहीं आ रही है। मैं अभी दुकानदार जी को कॉल मिला रहा हूँ, कृपया लाइन पर रुकिए।"
                    await append_transcript_entries(
                        pool,
                        self.call_id,
                        [
                            {"role": "user", "text": "[Unrecognized speech]"},
                            {"role": "assistant", "text": esc_msg, "provider": "stt-escalation", "language": err_lang},
                        ],
                    )
                    esc_route = await resolve_tts_routing(
                        agent_cfg,
                        err_lang,
                        settings,
                        http_client=getattr(self.app.state, "voice_http_client", None),
                    )
                    await self.stream_tts_reply(
                        esc_msg,
                        err_lang,
                        speaker_override=esc_route["speaker_override"],
                        pace=agent_cfg["tts_pace"],
                        tts_provider=esc_route["tts_provider"],
                        cartesia_voice_id=esc_route["cartesia_voice_id"],
                    )
                    bundle_after = await load_call_bundle(pool, self.call_id)
                    await self.app.state.ws_manager.broadcast(
                        str(self.call_id), {"type": "session_update", "data": bundle_after}
                    )
                    if self.playback_task:
                        try:
                            await self.playback_task
                        except asyncio.CancelledError:
                            pass
                    await self._execute_handoff_transfer()
                    return

                await append_transcript_entries(
                    pool,
                    self.call_id,
                    [{"role": "system", "text": f"[Speech unclear: {stt.error}]"}],
                )
                if err_lang == "te-IN":
                    err_msg = "క్షమించండి, సరిగ్గా వినిపించలేదు. దయచేసి మళ్ళీ చెప్పగలరా?"
                elif err_lang == "en-IN":
                    err_msg = "Sorry, I couldn't hear that clearly—could you please say it once more?"
                else:
                    err_msg = "माफ़ कीजिए, आवाज़ साफ़ नहीं आई। कृपया एक बार फिर से बोलिए?"
                retry_route = await resolve_tts_routing(
                    agent_cfg,
                    err_lang,
                    settings,
                    http_client=getattr(self.app.state, "voice_http_client", None),
                )
                await self.stream_tts_reply(
                    err_msg,
                    err_lang,
                    speaker_override=retry_route["speaker_override"],
                    pace=agent_cfg["tts_pace"],
                    tts_provider=retry_route["tts_provider"],
                    cartesia_voice_id=retry_route["cartesia_voice_id"],
                )
                return

            if int(session.get("stt_failure_count") or 0) > 0:
                async with pool.connection() as conn:
                    await conn.execute(
                        "UPDATE call_sessions SET stt_failure_count = 0 WHERE id = %s",
                        (self.call_id,),
                    )

            detected_lang = stt.language_code if stt.language_code != "unknown" else infer_text_language(stt.transcript)
            retailer_ctx = build_agent_call_context(session, agent_cfg, detected_lang)

            async with pool.connection() as conn:
                await conn.execute(
                    "UPDATE call_sessions SET language = %s WHERE id = %s",
                    (detected_lang, self.call_id),
                )

            # Schedule a quick natural human filler ("Ji, dekh raha hoon...") if LLM+tools take > 650ms
            filler_lang = (
                agent_cfg["default_language"]
                if agent_cfg.get("language_mode") == "fixed" and agent_cfg.get("default_language") != "auto"
                else detected_lang
            )
            filler_route = await resolve_tts_routing(
                agent_cfg,
                filler_lang,
                settings,
                http_client=getattr(self.app.state, "voice_http_client", None),
            )

            async def _delayed_backchannel() -> None:
                await asyncio.sleep(0.65)
                chunks = await self._get_backchannel_chunks(
                    filler_lang,
                    filler_route["speaker_override"],
                    tts_provider=filler_route["tts_provider"],
                    cartesia_voice_id=filler_route["cartesia_voice_id"],
                )
                if chunks and not self.closing:
                    await self._stream_pcm_chunks(chunks, label="backchannel")

            filler_task = asyncio.create_task(_delayed_backchannel())

            sim_flags = session.get("sim_flags") or {}
            draft_order_id = (bundle.get("draft") or {}).get("order_id")
            try:
                agent_res = await self.app.state.graph_runner.run_turn(
                    call_id=str(self.call_id),
                    user_text=stt.transcript,
                    retailer_context=retailer_ctx,
                    force_groq_429=bool(sim_flags.get("force_groq_429")),
                    simulate_outage=bool(sim_flags.get("simulate_outage")),
                    order_id=draft_order_id,
                    retailer_id=session.get("retailer_id"),
                )
            finally:
                if not filler_task.done():
                    filler_task.cancel()
                    try:
                        await filler_task
                    except asyncio.CancelledError:
                        pass

            # Wait briefly if backchannel audio is almost done (< 600ms) instead of harshly cutting our own filler word
            if self.playback_task and not self.playback_task.done():
                try:
                    await asyncio.wait_for(self.playback_task, timeout=0.6)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pass

            if agent_cfg.get("language_mode") == "fixed" and agent_cfg.get("default_language", "auto") != "auto":
                reply_lang = agent_cfg["default_language"]
            else:
                reply_lang = infer_text_language(agent_res["reply_text"], detected_lang)

            reply_route = await resolve_tts_routing(
                agent_cfg,
                reply_lang,
                settings,
                http_client=getattr(self.app.state, "voice_http_client", None),
            )
            tts_ms = await self.stream_tts_reply(
                agent_res["reply_text"],
                reply_lang,
                speaker_override=reply_route["speaker_override"],
                pace=agent_cfg["tts_pace"],
                tts_provider=reply_route["tts_provider"],
                cartesia_voice_id=reply_route["cartesia_voice_id"],
            )
            total_ms = int((time.perf_counter() - t0) * 1000)

            await append_transcript_entries(
                pool,
                self.call_id,
                [
                    {
                        "role": "user",
                        "text": stt.transcript,
                        "language": detected_lang,
                    },
                    {
                        "role": "assistant",
                        "text": agent_res["reply_text"],
                        "provider": agent_res["active_provider"],
                        "model": agent_res["active_model"],
                        "language": reply_lang,
                        "tool_traces": agent_res["tool_traces"],
                        "fallback_events": agent_res["fallback_events"],
                        "latencies": {
                            "stt_ms": stt.stt_ms,
                            "agent_ms": agent_res["agent_ms"],
                            "tts_ms": tts_ms,
                            "total_ms": total_ms,
                        },
                        "trace_id": agent_res.get("trace_id"),
                    },
                ],
            )

            async with pool.connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                    VALUES (%s, %s, 'turn_completed', 'info', %s)
                    """,
                    (
                        self.call_id,
                        agent_res.get("trace_id") or current_trace_id_hex(),
                        Jsonb(
                            {
                                "channel": "exotel_pstn",
                                "user_text": stt.transcript[:300],
                                "reply_text": agent_res["reply_text"][:300],
                                "provider": agent_res["active_provider"],
                                "model": agent_res["active_model"],
                                "stt_ms": stt.stt_ms,
                                "agent_ms": agent_res["agent_ms"],
                                "tts_ms": tts_ms,
                                "total_ms": total_ms,
                            }
                        ),
                    ),
                )

            bundle_after = await load_call_bundle(pool, self.call_id)
            await self.app.state.ws_manager.broadcast(
                str(self.call_id), {"type": "session_update", "data": bundle_after}
            )

            # Handle live Exotel transfer when LangGraph escalated to human_handoff
            if bundle_after["session"]["status"] == "handoff_requested":
                if self.playback_task:
                    try:
                        await self.playback_task
                    except asyncio.CancelledError:
                        pass
                await self._execute_handoff_transfer()
            elif bundle_after["session"]["status"] == "completed":
                # Agent invoked end_call after caller asked to hang up
                if self.playback_task:
                    try:
                        await self.playback_task
                    except asyncio.CancelledError:
                        pass
                self.closing = True
                try:
                    await self.websocket.close(code=1000)
                except Exception:
                    pass
                if self.call_sid:
                    await hangup_exotel_call(
                        self.call_sid,
                        settings,
                        http_client=getattr(self.app.state, "voice_http_client", None),
                    )

    async def _execute_handoff_transfer(self) -> None:
        settings: Settings = self.app.state.settings
        pool = self.app.state.db_pool
        trace_id = current_trace_id_hex()
        mode = settings.exotel_handoff_mode.strip().lower()
        use_flow = bool(settings.resolved_exotel_flow_url) and mode in ("auto", "flow")
        if use_flow:
            logger.info("exotel_handoff_closing_ws_for_flow_connect", call_id=str(self.call_id))
            self.closing = True
            try:
                await self.websocket.close(code=1000)
            except Exception:
                pass
            return

        if mode != "bridge":
            logger.info("exotel_handoff_workflow_only", call_id=str(self.call_id), mode=mode)
            try:
                hold_chunks = _generate_hold_ringback_chunks(self.sample_rate)
                if hold_chunks and not self.closing:
                    await self._stream_pcm_chunks(hold_chunks, label="hold_ringback")
            except Exception:
                pass
            async with call_scoped_transaction(pool, self.call_id) as conn:
                await conn.execute(
                    """
                    INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                    VALUES (%s, %s, 'exotel_handoff_workflow', 'info', %s)
                    """,
                    (
                        self.call_id,
                        trace_id,
                        Jsonb({"handoff_mode": mode, "note": "Escalated to Wholesaler Dashboard workflow without outbound shopkeeper dial."}),
                    ),
                )
            return

        shopkeeper = settings.shopkeeper_phone.strip()
        if shopkeeper and settings.exotel_configured and self.caller_phone:
            sk_digits = re.sub(r"\D", "", shopkeeper)[-10:]
            caller_digits = re.sub(r"\D", "", self.caller_phone)[-10:]
            if sk_digits and sk_digits == caller_digits:
                logger.info("exotel_bridge_skipped_same_number", call_id=str(self.call_id))
                async with call_scoped_transaction(pool, self.call_id) as conn:
                    await conn.execute(
                        """
                        INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                        VALUES (%s, %s, 'exotel_bridge_skipped', 'warning', %s)
                        """,
                        (self.call_id, trace_id, Jsonb({"reason": "SHOPKEEPER_PHONE matches caller_phone; awaiting Dashboard action"})),
                    )
                self.closing = True
                try:
                    await self.websocket.close(code=1000)
                except Exception:
                    pass
                return

            logger.info("exotel_handoff_initiating_bridge_call", call_id=str(self.call_id))
            self.closing = True

            async def _run_bridge_detached() -> None:
                http_client = getattr(self.app.state, "voice_http_client", None)
                if self.call_sid:
                    await hangup_exotel_call(self.call_sid, settings, http_client=http_client)
                    await asyncio.sleep(0.6)
                try:
                    res = await initiate_exotel_outbound_call(
                        to_number=shopkeeper,
                        from_number=shopkeeper,
                        bridge_to_number=self.caller_phone,
                        call_id=self.call_id,
                        settings=settings,
                        http_client=http_client,
                    )
                    async with call_scoped_transaction(pool, self.call_id) as conn:
                        await conn.execute(
                            "UPDATE call_sessions SET exotel_call_sid = COALESCE(NULLIF(%s, ''), exotel_call_sid) WHERE id = %s",
                            (res.get("exotel_call_sid") or "", self.call_id),
                        )
                        await conn.execute(
                            """
                            INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                            VALUES (%s, %s, 'exotel_bridge_initiated', 'info', %s)
                            """,
                            (self.call_id, trace_id, Jsonb({"bridge_call_sid": res.get("exotel_call_sid")})),
                        )
                except Exception as exc:
                    logger.warning("exotel_bridge_transfer_failed", call_id=str(self.call_id), error=str(exc))
                    async with call_scoped_transaction(pool, self.call_id) as conn:
                        await conn.execute(
                            """
                            INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                            VALUES (%s, %s, 'exotel_bridge_failed', 'error', %s)
                            """,
                            (self.call_id, trace_id, Jsonb({"error": str(exc)[:300]})),
                        )

            # Detached from WebSocket background_tasks so closing WS does not cancel the bridge API call
            asyncio.create_task(_run_bridge_detached())
            try:
                await self.websocket.close(code=1000)
            except Exception:
                pass


@telephony_router.websocket("/ws/exotel/stream")
@telephony_router.websocket("/ws/exotel-stream")
@telephony_router.websocket("/ws/telephony/exotel")
async def exotel_agentstream_ws(websocket: WebSocket) -> None:
    """Bidirectional PCM WebSocket bridge connecting Exotel AgentStream to LangGraph + Sarvam."""
    await websocket.accept()
    app = websocket.app
    pool = app.state.db_pool
    runner: _ExotelLiveRunner | None = None
    background_tasks: set[asyncio.Task[Any]] = set()

    try:
        stream_sid, call_sid, custom, sample_rate = await _read_exotel_handshake(websocket)
        call_id_raw = custom.get("call_id") or custom.get("call_db_id") or custom.get("CustomField")
        caller_phone = custom.get("from_number") or ""

        session = None
        async with pool.connection() as conn:
            if call_id_raw:
                try:
                    cid = uuid.UUID(call_id_raw)
                    session = await (await conn.execute("SELECT * FROM call_sessions WHERE id = %s", (cid,))).fetchone()
                except ValueError:
                    pass
            if not session and call_sid:
                session = await (
                    await conn.execute(
                        "SELECT * FROM call_sessions WHERE exotel_call_sid = %s ORDER BY started_at DESC LIMIT 1",
                        (call_sid,),
                    )
                ).fetchone()

            if session:
                call_id = session["id"]
                caller_phone = caller_phone or session.get("caller_phone") or ""
                await conn.execute(
                    """
                    UPDATE call_sessions
                    SET status = 'in_progress',
                        exotel_call_sid = COALESCE(NULLIF(%s, ''), exotel_call_sid),
                        exotel_stream_sid = %s
                    WHERE id = %s
                    """,
                    (call_sid, stream_sid, call_id),
                )
            else:
                call_id = uuid.uuid4()
                await conn.execute(
                    """
                    INSERT INTO call_sessions (id, caller_phone, direction, exotel_call_sid, exotel_stream_sid, status)
                    VALUES (%s, %s, 'inbound', %s, %s, 'in_progress')
                    """,
                    (call_id, caller_phone, call_sid, stream_sid),
                )
                if caller_phone:
                    ctx = ToolContext(pool=pool, call_id=call_id)
                    await identify_retailer(ctx, caller_phone)

        async with call_scoped_transaction(pool, call_id) as conn:
            ses_r = await (await conn.execute("SELECT retailer_id FROM call_sessions WHERE id = %s", (call_id,))).fetchone()
            await conn.execute(
                """
                INSERT INTO orders (call_id, retailer_id, status)
                SELECT %s, %s, 'draft'
                WHERE NOT EXISTS (
                    SELECT 1 FROM orders WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation')
                )
                """,
                (call_id, (ses_r or {}).get("retailer_id"), call_id),
            )

        bundle = await load_call_bundle(pool, call_id)
        retailer_row = None
        if bundle["session"].get("retailer_id"):
            async with pool.connection() as conn:
                retailer_row = await (
                    await conn.execute("SELECT * FROM retailers WHERE id = %s", (bundle["session"]["retailer_id"],))
                ).fetchone()

        agent_cfg = await get_agent_settings(pool)
        last_order_summary = await get_last_confirmed_order_summary(pool, bundle["session"].get("retailer_id"))
        greeting_text, greeting_lang = greeting_for_retailer(
            retailer_row,
            agent_cfg,
            last_order_summary=last_order_summary,
            direction=bundle["session"].get("direction") or "inbound",
        )
        greeting_voice = resolve_voice_for_lang(agent_cfg, greeting_lang)
        async with pool.connection() as conn:
            await conn.execute("UPDATE call_sessions SET language = %s WHERE id = %s", (greeting_lang, call_id))
        await append_transcript_entries(
            pool,
            call_id,
            [{"role": "assistant", "text": greeting_text, "language": greeting_lang, "provider": "greeting"}],
        )
        await app.state.ws_manager.broadcast(
            str(call_id), {"type": "session_update", "data": await load_call_bundle(pool, call_id)}
        )

        runner = _ExotelLiveRunner(
            websocket=websocket,
            app=app,
            call_id=call_id,
            stream_sid=stream_sid,
            call_sid=call_sid,
            sample_rate=sample_rate,
            caller_phone=caller_phone,
        )
        vad = EnergyVAD(sample_rate=sample_rate)

        with tracer.start_as_current_span("exotel.voice_session") as span:
            span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
            span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
            span.set_attribute("exotel.sample_rate", sample_rate)

            greeting_route = await resolve_tts_routing(
                agent_cfg,
                greeting_lang,
                runner.app.state.settings,
                http_client=getattr(runner.app.state, "voice_http_client", None),
            )
            # Start greeting TTS asynchronously and pre-warm backchannel audio in parallel
            greeting_task = asyncio.create_task(
                runner.stream_tts_reply(
                    greeting_text,
                    greeting_lang,
                    speaker_override=greeting_route["speaker_override"] or greeting_voice,
                    pace=agent_cfg["tts_pace"],
                    tts_provider=greeting_route["tts_provider"],
                    cartesia_voice_id=greeting_route["cartesia_voice_id"],
                )
            )
            warmup_task = asyncio.create_task(
                runner._get_backchannel_chunks(
                    greeting_lang,
                    greeting_route["speaker_override"] or greeting_voice,
                    tts_provider=greeting_route["tts_provider"],
                    cartesia_voice_id=greeting_route["cartesia_voice_id"],
                )
            )
            background_tasks.add(greeting_task)
            background_tasks.add(warmup_task)
            greeting_task.add_done_callback(background_tasks.discard)
            warmup_task.add_done_callback(background_tasks.discard)

            inbound_media_count = 0
            while not runner.closing:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                event = msg.get("event")

                if event == "media":
                    payload_b64 = ((msg.get("media") or {}).get("payload")) or ""
                    if not payload_b64:
                        continue
                    pcm = base64.b64decode(payload_b64)
                    inbound_media_count += 1
                    if inbound_media_count == 1:
                        logger.info(
                            "exotel_first_inbound_media",
                            call_id=str(call_id),
                            bytes=len(pcm),
                            rms=round(compute_pcm_rms(pcm), 1),
                        )

                    # Echo gate + barge-in detection while bot audio or PSTN speaker tail is playing
                    now_mono = time.monotonic()
                    in_playback_or_echo = (
                        (runner.playback_task and not runner.playback_task.done())
                        or now_mono < runner.playback_echo_until
                    )
                    if in_playback_or_echo:
                        past_grace = (now_mono - runner.playback_started_at) >= 0.25
                        if (
                            runner.playback_task
                            and not runner.playback_task.done()
                            and past_grace
                            and compute_pcm_rms(pcm) >= 850.0
                        ):
                            runner.barge_in_frames += 1
                            if runner.barge_in_frames >= 4:
                                await runner.cancel_playback()
                                runner.barge_in_frames = 0
                                vad.reset()
                        else:
                            runner.barge_in_frames = 0
                            if vad._in_speech or vad._pre_roll:
                                vad.reset()
                        continue

                    utterance = vad.process_chunk(pcm)
                    if utterance:
                        task = asyncio.create_task(runner.handle_utterance(utterance))
                        background_tasks.add(task)
                        task.add_done_callback(background_tasks.discard)

                elif event == "dtmf":
                    digit = str(((msg.get("dtmf") or {}).get("digit")) or "")
                    if digit == "0":
                        await runner.cancel_playback()
                        async with runner.utterance_lock:
                            cur_bundle_pre = await load_call_bundle(pool, call_id)
                            ctx = ToolContext(
                                pool=pool,
                                call_id=call_id,
                                order_id=(cur_bundle_pre.get("draft") or {}).get("order_id"),
                                retailer_id=cur_bundle_pre["session"].get("retailer_id"),
                                trace_id=current_trace_id_hex(),
                            )
                            await request_human_handoff(
                                ctx,
                                reason="dtmf_zero_pressed",
                                summary="Caller pressed 0 on phone keypad requesting shopkeeper.",
                            )
                            cur_bundle = await load_call_bundle(pool, call_id)
                            dtmf_cfg = await get_agent_settings(pool)
                            dtmf_lang = cur_bundle["session"].get("language") or "hi-IN"
                            if dtmf_lang == "te-IN":
                                hold_line = "మీ ఆర్డర్ వివరాలతో ఇప్పుడే షాప్ ఓనర్‌కి కాల్ కలుపుతున్నాను, లైన్‌లో ఉండండి."
                            elif dtmf_lang == "en-IN":
                                hold_line = "I'm ringing the shopkeeper now with your order details — please stay on the line."
                            else:
                                hold_line = "मैं अभी दुकानदार जी को आपकी जानकारी के साथ कॉल मिला रहा हूँ, लाइन पर रुकिए।"
                            dtmf_route = await resolve_tts_routing(
                                dtmf_cfg,
                                dtmf_lang,
                                runner.app.state.settings,
                                http_client=getattr(runner.app.state, "voice_http_client", None),
                            )
                            await runner.stream_tts_reply(
                                hold_line,
                                dtmf_lang,
                                speaker_override=dtmf_route["speaker_override"],
                                pace=dtmf_cfg["tts_pace"],
                                tts_provider=dtmf_route["tts_provider"],
                                cartesia_voice_id=dtmf_route["cartesia_voice_id"],
                            )
                            if runner.playback_task:
                                await runner.playback_task
                            await runner._execute_handoff_transfer()

                elif event == "stop":
                    logger.info(
                        "exotel_stream_stopped",
                        call_id=str(call_id),
                        stream_sid=stream_sid,
                        inbound_media_frames=inbound_media_count,
                        stop_payload=msg.get("stop"),
                    )
                    async with pool.connection() as conn:
                        await conn.execute(
                            """
                            UPDATE call_sessions
                            SET status = CASE WHEN status IN ('active', 'in_progress', 'ringing') THEN 'completed' ELSE status END,
                                ended_at = COALESCE(ended_at, NOW())
                            WHERE id = %s
                            """,
                            (call_id,),
                        )
                    await abandon_open_drafts_for_call(pool, call_id)
                    break

    except WebSocketDisconnect:
        logger.info("exotel_ws_disconnected", call_id=str(runner.call_id) if runner else None)
    except Exception as exc:
        logger.exception("exotel_ws_error", error=str(exc))
    finally:
        if runner:
            runner.closing = True
            await runner.cancel_playback()
            try:
                async with pool.connection() as conn:
                    await conn.execute(
                        """
                        UPDATE call_sessions
                        SET status = CASE WHEN status IN ('active', 'in_progress', 'ringing') THEN 'completed' ELSE status END,
                            ended_at = COALESCE(ended_at, NOW())
                        WHERE id = %s
                        """,
                        (runner.call_id,),
                    )
                await abandon_open_drafts_for_call(pool, runner.call_id)
                await app.state.ws_manager.broadcast(
                    str(runner.call_id),
                    {"type": "session_update", "data": await load_call_bundle(pool, runner.call_id)},
                )
            except BaseException:
                pass
        for t in list(background_tasks):
            t.cancel()

"""Wholesaler Dashboard & Observability REST endpoints."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg.types.json import Jsonb

from app.api.call_store import (
    CURATED_BULBUL_V4_VOICES,
    SUPPORTED_LANGUAGES,
    get_agent_settings,
    load_call_bundle,
    update_agent_settings,
)
from app.api.routes_calls import _rate_check
from app.api.schemas import AgentSettingsUpdateRequest, HandoffActionRequest, VoicePreviewRequest
from app.db.pool import call_scoped_transaction, dashboard_scoped_transaction, format_paise_inr
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, current_trace_id_hex, get_tracer
from app.voice.cartesia import list_cartesia_voices
from app.voice.tts import resolve_tts_routing, synthesize_speech

tracer = get_tracer("voiceorder.api.dashboard")

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])
agent_router = APIRouter(prefix="/api/agent", tags=["agent-settings"])


@router.get("/overview", dependencies=[Depends(_rate_check)])
async def dashboard_overview(request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    settings = request.app.state.settings
    llm_router = request.app.state.llm_router

    async with dashboard_scoped_transaction(pool) as conn:
        kpi_row = await (
            await conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM call_sessions WHERE (started_at AT TIME ZONE 'Asia/Kolkata')::date = (NOW() AT TIME ZONE 'Asia/Kolkata')::date) AS todays_calls,
                    (SELECT COUNT(*) FROM orders WHERE status = 'confirmed' AND (confirmed_at AT TIME ZONE 'Asia/Kolkata')::date = (NOW() AT TIME ZONE 'Asia/Kolkata')::date) AS confirmed_orders,
                    COALESCE((SELECT SUM(total_paise) FROM orders WHERE status = 'confirmed' AND (confirmed_at AT TIME ZONE 'Asia/Kolkata')::date = (NOW() AT TIME ZONE 'Asia/Kolkata')::date), 0) AS today_order_value_paise,
                    (SELECT COUNT(*) FROM call_sessions WHERE status IN ('handoff_requested', 'human_connected', 'no_answer', 'unanswered')) AS needs_attention,
                    (SELECT COUNT(*) FROM callback_requests WHERE status = 'pending') AS pending_callbacks,
                    (SELECT COUNT(*) FROM call_events WHERE event_type = 'missed_demand' AND (created_at AT TIME ZONE 'Asia/Kolkata')::date = (NOW() AT TIME ZONE 'Asia/Kolkata')::date) AS missed_demand_today,
                    (SELECT COUNT(*) FROM call_events WHERE event_type IN ('llm_fallback', 'llm_provider_error') AND (created_at AT TIME ZONE 'Asia/Kolkata')::date = (NOW() AT TIME ZONE 'Asia/Kolkata')::date) AS fallback_events
                """
            )
        ).fetchone()

        orders_rows = await (
            await conn.execute(
                """
                SELECT o.id, o.call_id, o.status, o.delivery_note, o.total_paise, o.idempotency_key, o.confirmed_at,
                       r.shop_name, r.contact_name, r.phone AS retailer_phone,
                       r.drug_license_no, r.drug_license_status,
                       (
                           o.idempotency_key IN ('seed-historical-1', 'call-5-confirm-1', 'call-12345-confirm-1')
                           OR EXISTS (
                               SELECT 1 FROM order_items oi
                               JOIN products p ON p.id = oi.product_id
                               WHERE oi.order_id = o.id AND p.is_active = FALSE
                           )
                       ) AS is_legacy
                FROM orders o
                LEFT JOIN retailers r ON r.id = o.retailer_id
                WHERE o.status = 'confirmed'
                ORDER BY o.confirmed_at DESC NULLS LAST, o.id DESC
                LIMIT 30
                """
            )
        ).fetchall()

        order_ids = [r["id"] for r in orders_rows]
        items_by_order: dict[int, list[dict[str, Any]]] = {}
        if order_ids:
            item_rows = await (
                await conn.execute(
                    """
                    SELECT oi.order_id, oi.product_id, oi.product_label, oi.quantity, oi.unit_price_paise,
                           p.count_unit, p.schedule_type, p.batch_no, p.expiry_ym
                    FROM order_items oi
                    LEFT JOIN products p ON p.id = oi.product_id
                    WHERE oi.order_id = ANY(%s)
                    ORDER BY oi.id
                    """,
                    (order_ids,),
                )
            ).fetchall()
            for it in item_rows:
                items_by_order.setdefault(it["order_id"], []).append(
                    {
                        "product_id": it["product_id"],
                        "product_label": it["product_label"],
                        "quantity": it["quantity"],
                        "count_unit": it.get("count_unit") or "pack",
                        "schedule_type": it.get("schedule_type") or "OTC",
                        "batch_no": it.get("batch_no"),
                        "expiry_ym": it.get("expiry_ym"),
                        "unit_price_paise": it["unit_price_paise"],
                        "unit_price_inr": format_paise_inr(it["unit_price_paise"]),
                        "line_total_inr": format_paise_inr(it["quantity"] * it["unit_price_paise"]),
                    }
                )

        handoff_rows = await (
            await conn.execute(
                """
                SELECT cs.id, cs.status, cs.direction, cs.exotel_call_sid, cs.handoff_reason, cs.handoff_summary_json,
                       cs.language, cs.active_llm_provider, cs.sim_flags_json, cs.started_at,
                       r.shop_name, r.contact_name, r.phone AS retailer_phone, r.drug_license_no, r.drug_license_status
                FROM call_sessions cs
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                WHERE cs.status IN ('handoff_requested', 'human_connected', 'no_answer', 'unanswered')
                   OR EXISTS (SELECT 1 FROM orders o WHERE o.call_id = cs.id AND o.status = 'human_review')
                ORDER BY cs.started_at DESC
                LIMIT 25
                """
            )
        ).fetchall()

        live_calls_rows = await (
            await conn.execute(
                """
                SELECT cs.id, cs.status, cs.direction, cs.caller_phone, cs.exotel_call_sid,
                       cs.language, cs.active_llm_provider, cs.transcript_json, cs.started_at, cs.ended_at,
                       r.shop_name
                FROM call_sessions cs
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                ORDER BY cs.started_at DESC
                LIMIT 15
                """
            )
        ).fetchall()

        callback_rows = await (
            await conn.execute(
                """
                SELECT cb.id, cb.call_id, cb.order_id, cb.preferred_time, cb.reason, cb.status, cb.created_at,
                       r.shop_name, r.phone AS retailer_phone
                FROM callback_requests cb
                LEFT JOIN retailers r ON r.id = cb.retailer_id
                ORDER BY cb.created_at DESC
                LIMIT 25
                """
            )
        ).fetchall()

        lat_row = await (
            await conn.execute(
                """
                SELECT
                    COALESCE(ROUND(AVG((payload_json->>'stt_ms')::numeric)), 0) AS avg_stt_ms,
                    COALESCE(ROUND(AVG((payload_json->>'agent_ms')::numeric)), 0) AS avg_agent_ms,
                    COALESCE(ROUND(AVG((payload_json->>'tts_ms')::numeric)), 0) AS avg_tts_ms,
                    COALESCE(ROUND(AVG((payload_json->>'total_ms')::numeric)), 0) AS avg_total_ms
                FROM call_events
                WHERE event_type = 'turn_completed'
                  AND created_at >= NOW() - INTERVAL '24 hours'
                """
            )
        ).fetchone()

        event_rows = await (
            await conn.execute(
                """
                SELECT ce.id, ce.call_id, ce.trace_id, ce.event_type, ce.severity, ce.payload_json, ce.created_at,
                       r.shop_name
                FROM call_events ce
                LEFT JOIN call_sessions cs ON cs.id = ce.call_id
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                ORDER BY ce.id DESC
                LIMIT 60
                """
            )
        ).fetchall()

        error_rows = await (
            await conn.execute(
                """
                SELECT ce.id, ce.call_id, ce.trace_id, ce.event_type, ce.severity, ce.payload_json, ce.created_at,
                       r.shop_name
                FROM call_events ce
                LEFT JOIN call_sessions cs ON cs.id = ce.call_id
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                WHERE (
                    ce.severity IN ('warning', 'error')
                    OR ce.event_type IN ('llm_fallback', 'llm_provider_error', 'stt_error', 'inventory_outage_error', 'human_handoff_requested')
                )
                  AND ce.event_type NOT IN ('turn_completed', 'exotel_status_callback', 'exotel_outbound_initiated', 'call_started', 'simulation_flags_updated', 'exotel_passthru')
                ORDER BY ce.id DESC
                LIMIT 40
                """
            )
        ).fetchall()

        missed_demand_rows = await (
            await conn.execute(
                """
                SELECT
                    COALESCE(NULLIF(TRIM(ce.payload_json->>'query'), ''), 'unknown') AS query_text,
                    COUNT(*) AS ask_count,
                    MAX(ce.created_at) AS last_asked_at,
                    COALESCE(MAX(r.shop_name), 'Walk-in Chemist') AS shop_name
                FROM call_events ce
                LEFT JOIN call_sessions cs ON cs.id = ce.call_id
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                WHERE ce.event_type = 'missed_demand'
                GROUP BY COALESCE(NULLIF(TRIM(ce.payload_json->>'query'), ''), 'unknown')
                ORDER BY MAX(ce.id) DESC
                LIMIT 12
                """
            )
        ).fetchall()

    kpis_dict = dict(kpi_row)
    kpis_dict["today_order_value_inr"] = format_paise_inr(int(kpis_dict.get("today_order_value_paise") or 0))
    return {
        "kpis": kpis_dict,
        "confirmed_orders": [
            {
                "id": o["id"],
                "call_id": str(o["call_id"]),
                "shop_name": o["shop_name"] or "Walk-in Chemist",
                "contact_name": o.get("contact_name") or "",
                "retailer_phone": o["retailer_phone"] or "",
                "drug_license_no": o.get("drug_license_no") or "",
                "drug_license_status": o.get("drug_license_status") or "",
                "status": o["status"],
                "delivery_note": o["delivery_note"],
                "total_paise": o["total_paise"],
                "total_inr": format_paise_inr(o["total_paise"]),
                "idempotency_key": o["idempotency_key"],
                "confirmed_at": o["confirmed_at"].isoformat() if o["confirmed_at"] else None,
                "is_legacy": bool(o.get("is_legacy")),
                "items": items_by_order.get(o["id"], []),
            }
            for o in orders_rows
        ],
        "handoff_queue": [
            {
                "call_id": str(h["id"]),
                "status": h["status"],
                "direction": h.get("direction") or "web",
                "exotel_call_sid": h.get("exotel_call_sid"),
                "shop_name": h["shop_name"] or "Walk-in Chemist",
                "contact_name": h.get("contact_name") or "",
                "retailer_phone": h["retailer_phone"] or "",
                "drug_license_no": h.get("drug_license_no") or "",
                "drug_license_status": h.get("drug_license_status") or "",
                "language": h["language"],
                "handoff_reason": h["handoff_reason"],
                "handoff_summary": h["handoff_summary_json"] or {},
                "active_llm_provider": h["active_llm_provider"],
                "sim_flags": h["sim_flags_json"] or {},
                "started_at": h["started_at"].isoformat() if h["started_at"] else None,
            }
            for h in handoff_rows
        ],
        "live_calls": [
            {
                "call_id": str(lc["id"]),
                "status": lc["status"],
                "direction": lc.get("direction") or "web",
                "caller_phone": lc.get("caller_phone") or "",
                "exotel_call_sid": lc.get("exotel_call_sid"),
                "shop_name": lc["shop_name"] or "Walk-in / Phone Caller",
                "language": lc["language"],
                "active_llm_provider": lc["active_llm_provider"],
                "transcript": lc.get("transcript_json") or [],
                "started_at": lc["started_at"].isoformat() if lc["started_at"] else None,
                "ended_at": lc["ended_at"].isoformat() if lc["ended_at"] else None,
            }
            for lc in live_calls_rows
        ],
        "callbacks": [
            {
                "id": cb["id"],
                "call_id": str(cb["call_id"]),
                "order_id": cb["order_id"],
                "shop_name": cb["shop_name"] or "Unknown caller",
                "retailer_phone": cb["retailer_phone"] or "",
                "preferred_time": cb["preferred_time"],
                "reason": cb["reason"],
                "status": cb["status"],
                "created_at": cb["created_at"].isoformat(),
            }
            for cb in callback_rows
        ],
        "provider_health": llm_router.get_health_snapshot(),
        "latency_averages": {
            "avg_stt_ms": int(lat_row["avg_stt_ms"] or 0),
            "avg_agent_ms": int(lat_row["avg_agent_ms"] or 0),
            "avg_tts_ms": int(lat_row["avg_tts_ms"] or 0),
            "avg_total_ms": int(lat_row["avg_total_ms"] or 0),
        },
        "phoenix_url": settings.phoenix_public_url,
        "recent_events": [
            {
                "id": ev["id"],
                "call_id": str(ev["call_id"]) if ev["call_id"] else None,
                "shop_name": ev["shop_name"],
                "trace_id": ev["trace_id"],
                "event_type": ev["event_type"],
                "severity": ev["severity"],
                "payload": ev["payload_json"],
                "created_at": ev["created_at"].isoformat(),
            }
            for ev in event_rows
        ],
        "error_events": [
            {
                "id": ev["id"],
                "call_id": str(ev["call_id"]) if ev["call_id"] else None,
                "shop_name": ev["shop_name"],
                "trace_id": ev["trace_id"],
                "event_type": ev["event_type"],
                "severity": ev["severity"],
                "payload": ev["payload_json"],
                "created_at": ev["created_at"].isoformat(),
            }
            for ev in error_rows
        ],
        "missed_demand": [
            {
                "query_text": md["query_text"],
                "ask_count": int(md["ask_count"] or 1),
                "last_asked_at": md["last_asked_at"].isoformat() if md["last_asked_at"] else None,
                "shop_name": md["shop_name"],
            }
            for md in missed_demand_rows
        ],
    }


@router.post("/handoffs/{call_id}/accept", dependencies=[Depends(_rate_check)])
async def accept_handoff(
    call_id: uuid.UUID,
    request: Request,
    body: HandoffActionRequest | None = None,
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    with tracer.start_as_current_span("dashboard.accept_handoff") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
        trace_id = current_trace_id_hex()
        async with call_scoped_transaction(pool, call_id) as conn:
            row = await (
                await conn.execute("SELECT status FROM call_sessions WHERE id = %s", (call_id,))
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Call session not found")

            await conn.execute(
                "UPDATE call_sessions SET status = 'human_connected' WHERE id = %s",
                (call_id,),
            )
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'handoff_accepted', 'info', %s)
                """,
                (call_id, trace_id, Jsonb({"note": body.note if body else None})),
            )

    bundle = await load_call_bundle(pool, call_id)
    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
    return bundle


@router.post("/handoffs/{call_id}/unanswered", dependencies=[Depends(_rate_check)])
async def mark_handoff_unanswered(
    call_id: uuid.UUID,
    request: Request,
    body: HandoffActionRequest | None = None,
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    with tracer.start_as_current_span("dashboard.mark_handoff_unanswered") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
        trace_id = current_trace_id_hex()
        async with call_scoped_transaction(pool, call_id) as conn:
            row = await (
                await conn.execute("SELECT status FROM call_sessions WHERE id = %s", (call_id,))
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Call session not found")

            await conn.execute(
                "UPDATE call_sessions SET status = 'no_answer' WHERE id = %s",
                (call_id,),
            )
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'handoff_unanswered', 'warning', %s)
                """,
                (call_id, trace_id, Jsonb({"note": body.note if body else "Marked unanswered from dashboard"})),
            )

    bundle = await load_call_bundle(pool, call_id)
    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
    return bundle


@router.post("/handoffs/{call_id}/resolve", dependencies=[Depends(_rate_check)])
async def resolve_handoff(
    call_id: uuid.UUID,
    request: Request,
    body: HandoffActionRequest | None = None,
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    with tracer.start_as_current_span("dashboard.resolve_handoff") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
        trace_id = current_trace_id_hex()
        async with call_scoped_transaction(pool, call_id) as conn:
            row = await (
                await conn.execute("SELECT status FROM call_sessions WHERE id = %s", (call_id,))
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Call session not found")

            await conn.execute(
                """
                UPDATE call_sessions
                SET status = 'completed',
                    ended_at = COALESCE(ended_at, NOW())
                WHERE id = %s
                """,
                (call_id,),
            )
            await conn.execute(
                """
                UPDATE orders
                SET status = 'abandoned'
                WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation', 'human_review')
                """,
                (call_id,),
            )
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'handoff_resolved', 'info', %s)
                """,
                (call_id, trace_id, Jsonb({"note": body.note if body else "Marked resolved by wholesaler"})),
            )

    bundle = await load_call_bundle(pool, call_id)
    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
    return bundle


@router.post("/callbacks/{callback_id}/done", dependencies=[Depends(_rate_check)])
async def mark_callback_done(callback_id: int, request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with dashboard_scoped_transaction(pool) as conn:
        cb = await (
            await conn.execute(
                "UPDATE callback_requests SET status = 'done' WHERE id = %s RETURNING id, call_id, status",
                (callback_id,),
            )
        ).fetchone()
        if not cb:
            raise HTTPException(status_code=404, detail="Callback request not found")
    return {"ok": True, "callback": {**dict(cb), "call_id": str(cb["call_id"])}}


@router.post("/archive-open-drafts", dependencies=[Depends(_rate_check)])
async def archive_open_drafts(request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with dashboard_scoped_transaction(pool) as conn:
        rows = await (
            await conn.execute(
                """
                UPDATE orders o
                SET status = 'abandoned'
                FROM call_sessions cs
                WHERE o.call_id = cs.id
                  AND o.status IN ('draft', 'awaiting_confirmation')
                  AND (cs.status NOT IN ('active', 'in_progress', 'ringing') OR cs.started_at < NOW() - INTERVAL '30 minutes')
                RETURNING o.id
                """
            )
        ).fetchall()
    return {"ok": True, "archived_count": len(rows)}


@router.post("/providers/reset", dependencies=[Depends(_rate_check)])
async def reset_provider_cooldowns(request: Request) -> dict[str, Any]:
    llm_router = request.app.state.llm_router
    llm_router.reset_provider_cooldown()
    return {"provider_health": llm_router.get_health_snapshot()}


_SAMPLE_PHRASES = {
    "te-IN": "నమస్కారం! VoiceOrder Pharma desk నుండి మాట్లాడుతున్నాను. ఈరోజు మీ medical shop కి ఏ stock పంపాలి?",
    "hi-IN": "नमस्ते! VoiceOrder Pharma desk से बात हो रही है। बताइए, आज क्या OTC stock भेजना है?",
    "en-IN": "Hi there! VoiceOrder Pharma desk here. What OTC stock do you need for your pharmacy today?",
}


@agent_router.get("/settings", dependencies=[Depends(_rate_check)])
async def read_agent_settings(request: Request) -> dict[str, Any]:
    cfg = await get_agent_settings(request.app.state.db_pool)
    cartesia = await list_cartesia_voices(
        request.app.state.settings,
        http_client=getattr(request.app.state, "voice_http_client", None),
    )
    return {
        "settings": cfg,
        "languages": SUPPORTED_LANGUAGES,
        "voices": CURATED_BULBUL_V4_VOICES,
        "cartesia": cartesia,
    }


@agent_router.put("/settings", dependencies=[Depends(_rate_check)])
async def save_agent_settings(body: AgentSettingsUpdateRequest, request: Request) -> dict[str, Any]:
    from app.telephony.exotel_adapter import clear_backchannel_cache

    cfg = await update_agent_settings(
        request.app.state.db_pool,
        default_language=body.default_language,
        language_mode=body.language_mode,
        enabled_languages=body.enabled_languages,
        tts_speaker=body.tts_speaker,
        tts_pace=body.tts_pace,
        after_hours_mode=body.after_hours_mode,
        voice_notes=body.voice_notes,
        custom_greeting=body.custom_greeting,
        language_voices=body.language_voices,
        custom_greetings=body.custom_greetings,
        tts_provider=body.tts_provider,
        cartesia_voices=body.cartesia_voices,
    )
    clear_backchannel_cache()
    cartesia = await list_cartesia_voices(
        request.app.state.settings,
        http_client=getattr(request.app.state, "voice_http_client", None),
    )
    return {
        "settings": cfg,
        "languages": SUPPORTED_LANGUAGES,
        "voices": CURATED_BULBUL_V4_VOICES,
        "cartesia": cartesia,
    }


@agent_router.get("/cartesia-voices", dependencies=[Depends(_rate_check)])
async def get_cartesia_voices(request: Request, refresh: bool = False) -> dict[str, Any]:
    return await list_cartesia_voices(
        request.app.state.settings,
        http_client=getattr(request.app.state, "voice_http_client", None),
        force_refresh=refresh,
    )


@agent_router.post("/voice-preview", dependencies=[Depends(_rate_check)])
async def preview_agent_voice(body: VoicePreviewRequest, request: Request) -> dict[str, Any]:
    cfg = await get_agent_settings(request.app.state.db_pool)
    lang = body.language_code if body.language_code in ("te-IN", "hi-IN", "en-IN") else "hi-IN"
    sample = (body.text or "").strip() or _SAMPLE_PHRASES.get(lang, _SAMPLE_PHRASES["en-IN"])
    voice_client = getattr(request.app.state, "voice_http_client", None)
    route = await resolve_tts_routing(cfg, lang, request.app.state.settings, http_client=voice_client)
    speaker = (body.tts_speaker or "").strip() or route["speaker_override"]
    tts_provider = (body.tts_provider or "").strip().lower() or route["tts_provider"]
    cartesia_voice_id = (body.cartesia_voice_id or "").strip() or route["cartesia_voice_id"]
    tts = await synthesize_speech(
        text=sample,
        preferred_lang=lang,
        settings=request.app.state.settings,
        call_id="voice-preview",
        speaker_override=speaker,
        pace=body.tts_pace,
        http_client=voice_client,
        tts_provider=tts_provider,
        cartesia_voice_id=cartesia_voice_id,
    )
    cartesia_catalog = await list_cartesia_voices(request.app.state.settings, http_client=voice_client)
    voice_name = next(
        (
            f"{v.get('name')} ({'Male' if str(v.get('gender') or '').lower() in ('masculine', 'male') else 'Female' if str(v.get('gender') or '').lower() in ('feminine', 'female') else v.get('gender') or 'Voice'})"
            for v in (cartesia_catalog.get("voices") or [])
            if v.get("id") == cartesia_voice_id
        ),
        None,
    )
    return {
        "ok": tts.ok,
        "text": sample,
        "language_code": tts.language_code,
        "tts_provider": tts.provider,
        "voice_id": cartesia_voice_id,
        "voice_name": voice_name,
        "audio_base64": tts.audio_base64,
        "error": tts.error,
    }

"""FastAPI routes for caller sessions, voice/text turns, catalogue, and simulation controls."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from app.agent.tools import ToolContext, request_human_handoff, save_callback_request, update_draft_item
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
)
from app.api.schemas import (
    CallbackRequestCreate,
    CreateCallRequest,
    DraftItemSetRequest,
    RetailerLanguageUpdateRequest,
    SimulationFlagsRequest,
    TextTurnRequest,
    TurnResponse,
)
from app.db.pool import call_scoped_transaction
from app.db.seed import get_stt_keyterms
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, current_trace_id_hex, get_tracer
from app.voice.stt import transcribe_audio
from app.voice.tts import resolve_tts_routing, synthesize_speech

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.api.calls")
router = APIRouter(prefix="/api", tags=["calls"])


def _rate_check(request: Request) -> None:
    request.app.state.rate_limiter.check_ip(request)


def _get_call_lock(app: Any, call_id: str) -> asyncio.Lock:
    locks = getattr(app.state, "call_locks", None)
    if locks is None:
        locks = {}
        app.state.call_locks = locks
    lock = locks.get(call_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[call_id] = lock
    return lock


def _cleanup_call_lock(app: Any, call_id: str) -> None:
    locks = getattr(app.state, "call_locks", None)
    if isinstance(locks, dict):
        lock = locks.get(call_id)
        if lock is not None and not lock.locked():
            locks.pop(call_id, None)


async def _schedule_unanswered_simulation(app: Any, call_id: uuid.UUID, delay_s: float = 4.0) -> None:
    """When 'Simulate Shopkeeper Unanswered' is enabled, auto-transition pending handoff after delay."""
    await asyncio.sleep(delay_s)
    pool = app.state.db_pool
    async with call_scoped_transaction(pool, call_id) as conn:
        row = await (
            await conn.execute(
                "SELECT status, sim_flags_json FROM call_sessions WHERE id = %s",
                (call_id,),
            )
        ).fetchone()
        if not row:
            return
        flags = row.get("sim_flags_json") or {}
        if row["status"] == "handoff_requested" and flags.get("simulate_unanswered"):
            await conn.execute(
                "UPDATE call_sessions SET status = 'no_answer' WHERE id = %s",
                (call_id,),
            )
            await conn.execute(
                """
                INSERT INTO call_events (call_id, event_type, severity, payload_json)
                VALUES (%s, 'handoff_unanswered', 'warning', %s)
                """,
                (call_id, Jsonb({"simulated": True, "reason": "Shopkeeper did not answer within simulated ring window"})),
            )
            do_broadcast = True
        else:
            do_broadcast = False
    if do_broadcast:
        bundle = await load_call_bundle(pool, call_id)
        await app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})


@router.get("/retailers", dependencies=[Depends(_rate_check)])
async def list_retailers(request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                """
                SELECT id, shop_name, contact_name, phone, preferred_lang,
                       drug_license_no, drug_license_status, typical_items_note
                FROM retailers
                ORDER BY id
                """
            )
        ).fetchall()
    return {"retailers": rows}


@router.patch("/retailers/{retailer_id}/language", dependencies=[Depends(_rate_check)])
async def update_retailer_language(
    retailer_id: int,
    body: RetailerLanguageUpdateRequest,
    request: Request,
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "UPDATE retailers SET preferred_lang = %s WHERE id = %s RETURNING id, shop_name, phone, preferred_lang, typical_items_note",
                (body.preferred_lang.strip(), retailer_id),
            )
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Retailer not found")
    return {"retailer": row}


@router.get("/products", dependencies=[Depends(_rate_check)])
async def list_products(request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                """
                SELECT id, name, brand, variant, unit, count_unit, category, aliases,
                       price_paise, mrp_paise, gst_pct, schedule_type, orderable_by_ai,
                       allow_substitution, units_per_box, batch_no, expiry_ym, stock, is_active
                FROM products
                WHERE is_active = TRUE
                ORDER BY category, name, id
                """
            )
        ).fetchall()
    return {"products": rows}


@router.post("/calls", dependencies=[Depends(_rate_check)])
async def start_call(body: CreateCallRequest, request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    call_id = uuid.uuid4()
    retailer = None

    with tracer.start_as_current_span("voiceorder.call_start") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
        trace_id = current_trace_id_hex()

        async with pool.connection() as conn:
            if body.retailer_id is not None:
                retailer = await (
                    await conn.execute("SELECT * FROM retailers WHERE id = %s", (body.retailer_id,))
                ).fetchone()
                if not retailer:
                    raise HTTPException(status_code=404, detail="Retailer not found")

            caller_phone = body.caller_phone or (retailer["phone"] if retailer else None)
            lang = retailer["preferred_lang"] if retailer else body.language
        async with call_scoped_transaction(pool, call_id) as conn:
            await conn.execute(
                """
                INSERT INTO call_sessions (id, retailer_id, caller_phone, direction, language, status)
                VALUES (%s, %s, %s, 'web', %s, 'active')
                """,
                (call_id, retailer["id"] if retailer else None, caller_phone, lang),
            )
            await conn.execute(
                """
                INSERT INTO orders (call_id, retailer_id, status)
                VALUES (%s, %s, 'draft')
                """,
                (call_id, retailer["id"] if retailer else None),
            )
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'call_started', 'info', %s)
                """,
                (
                    call_id,
                    trace_id,
                    Jsonb({"retailer_id": retailer["id"] if retailer else None, "shop_name": retailer["shop_name"] if retailer else "Unknown"}),
                ),
            )

        agent_cfg = await get_agent_settings(pool)
        last_order_summary = await get_last_confirmed_order_summary(pool, retailer["id"] if retailer else None)
        greeting, greeting_lang = greeting_for_retailer(retailer, agent_cfg, last_order_summary=last_order_summary)
        async with call_scoped_transaction(pool, call_id) as conn:
            await conn.execute("UPDATE call_sessions SET language = %s WHERE id = %s", (greeting_lang, call_id))
        await append_transcript_entries(
            pool,
            call_id,
            [{"role": "assistant", "text": greeting, "language": greeting_lang, "provider": "greeting"}],
        )
        voice_client = getattr(request.app.state, "voice_http_client", None)
        tts_route = await resolve_tts_routing(
            agent_cfg,
            greeting_lang,
            request.app.state.settings,
            http_client=voice_client,
        )
        tts = await synthesize_speech(
            text=greeting,
            preferred_lang=greeting_lang,
            settings=request.app.state.settings,
            call_id=str(call_id),
            speaker_override=tts_route["speaker_override"],
            pace=agent_cfg["tts_pace"],
            http_client=voice_client,
            tts_provider=tts_route["tts_provider"],
            cartesia_voice_id=tts_route["cartesia_voice_id"],
        )
        bundle = await load_call_bundle(pool, call_id)
        return {
            **bundle,
            "greeting_text": greeting,
            "greeting_audio_base64": tts.audio_base64,
            "greeting_tts_provider": tts.provider,
        }


@router.post("/calls/{call_id}/draft-item", dependencies=[Depends(_rate_check)])
async def set_call_draft_item(
    call_id: uuid.UUID,
    body: DraftItemSetRequest,
    request: Request,
) -> Any:
    """Manual co-pilot cart mutation (UI +/- and + Add buttons) sharing all RLS and compliance invariants."""
    pool = request.app.state.db_pool
    async with _get_call_lock(request.app, str(call_id)):
        async with pool.connection() as conn:
            session = await (
                await conn.execute(
                    "SELECT id, retailer_id, status FROM call_sessions WHERE id = %s",
                    (call_id,),
                )
            ).fetchone()
            if not session:
                raise HTTPException(status_code=404, detail="Call session not found")
            if session["status"] in ("completed", "cancelled"):
                return JSONResponse(
                    status_code=409,
                    content={"ok": False, "error": "CALL_ALREADY_ENDED", "message": "This call has already ended."},
                )

        ctx = ToolContext(
            pool=pool,
            call_id=call_id,
            retailer_id=session["retailer_id"],
            trace_id=current_trace_id_hex(),
        )
        result = await update_draft_item(
            ctx,
            product_id=body.product_id,
            quantity=body.quantity,
            confirm_clear_all=body.confirm_clear_all,
        )
        if not result.get("ok"):
            return JSONResponse(status_code=409, content=result)

        bundle = await load_call_bundle(pool, call_id)
        await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
        return {"ok": True, **result, "bundle": bundle}


@router.get("/calls/{call_id}", dependencies=[Depends(_rate_check)])
async def get_call(call_id: uuid.UUID, request: Request) -> dict[str, Any]:
    return await load_call_bundle(request.app.state.db_pool, call_id)


@router.patch("/calls/{call_id}/simulation", dependencies=[Depends(_rate_check)])
async def update_simulation_flags(
    call_id: uuid.UUID,
    body: SimulationFlagsRequest,
    request: Request,
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT sim_flags_json FROM call_sessions WHERE id = %s", (call_id,))
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Call session not found")

        flags = dict(row["sim_flags_json"] or {})
        was_429 = bool(flags.get("force_groq_429"))
        if body.force_groq_429 is not None:
            flags["force_groq_429"] = body.force_groq_429
        if body.simulate_outage is not None:
            flags["simulate_outage"] = body.simulate_outage
        if body.simulate_unanswered is not None:
            flags["simulate_unanswered"] = body.simulate_unanswered

        await conn.execute(
            "UPDATE call_sessions SET sim_flags_json = %s WHERE id = %s",
            (Jsonb(flags), call_id),
        )
        await conn.execute(
            """
            INSERT INTO call_events (call_id, event_type, severity, payload_json)
            VALUES (%s, 'simulation_flags_updated', 'info', %s)
            """,
            (call_id, Jsonb(flags)),
        )

    if was_429 and not flags.get("force_groq_429"):
        request.app.state.llm_router.reset_provider_cooldown("groq")

    bundle = await load_call_bundle(pool, call_id)
    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
    return bundle


async def _execute_agent_and_tts_turn(
    *,
    request: Request,
    call_id: uuid.UUID,
    user_text: str,
    stt_ms: int = 0,
    detected_lang: str | None = None,
) -> TurnResponse:
    turn_t0 = time.perf_counter()
    pool = request.app.state.db_pool
    settings = request.app.state.settings
    bundle_before = await load_call_bundle(pool, call_id)
    session = bundle_before["session"]

    if session["status"] in ("completed", "ended"):
        raise HTTPException(status_code=409, detail="Call session has already ended.")

    request.app.state.rate_limiter.check_and_increment_session_turn(str(call_id))

    agent_cfg = await get_agent_settings(pool)
    turn_lang = (
        detected_lang
        if detected_lang and detected_lang != "unknown"
        else infer_text_language(user_text, session.get("language") or "hi-IN")
    )
    retailer_context = build_agent_call_context(session, agent_cfg, turn_lang)

    if session.get("language") != turn_lang:
        async with pool.connection() as conn:
            await conn.execute("UPDATE call_sessions SET language = %s WHERE id = %s", (turn_lang, call_id))

    sim_flags = session.get("sim_flags") or {}
    runner = request.app.state.graph_runner
    draft_order_id = (bundle_before.get("draft") or {}).get("order_id")

    agent_res = await runner.run_turn(
        call_id=str(call_id),
        user_text=user_text,
        retailer_context=retailer_context,
        force_groq_429=bool(sim_flags.get("force_groq_429")),
        simulate_outage=bool(sim_flags.get("simulate_outage")),
        order_id=draft_order_id,
        retailer_id=session.get("retailer_id"),
    )

    if agent_cfg.get("language_mode") == "fixed" and agent_cfg.get("default_language", "auto") != "auto":
        reply_lang = agent_cfg["default_language"]
    else:
        reply_lang = infer_text_language(agent_res["reply_text"], turn_lang)

    voice_client = getattr(request.app.state, "voice_http_client", None)
    tts_route = await resolve_tts_routing(
        agent_cfg,
        reply_lang,
        settings,
        http_client=voice_client,
    )
    tts = await synthesize_speech(
        text=agent_res["reply_text"],
        preferred_lang=reply_lang,
        settings=settings,
        call_id=str(call_id),
        speaker_override=tts_route["speaker_override"],
        pace=agent_cfg["tts_pace"],
        http_client=voice_client,
        tts_provider=tts_route["tts_provider"],
        cartesia_voice_id=tts_route["cartesia_voice_id"],
    )

    total_ms = int((time.perf_counter() - turn_t0) * 1000) + stt_ms
    trace_id = agent_res.get("trace_id") or current_trace_id_hex()

    async def _insert_turn_completed_event() -> None:
        async with pool.connection() as conn:
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, 'turn_completed', 'info', %s)
                """,
                (
                    call_id,
                    trace_id,
                    Jsonb(
                        {
                            "user_text": user_text[:300],
                            "reply_text": agent_res["reply_text"][:300],
                            "provider": agent_res["active_provider"],
                            "model": agent_res["active_model"],
                            "stt_ms": stt_ms,
                            "agent_ms": agent_res["agent_ms"],
                            "tts_ms": tts.tts_ms,
                            "total_ms": total_ms,
                            "prompt_tokens": agent_res["prompt_tokens"],
                            "completion_tokens": agent_res["completion_tokens"],
                            "fallback_count": len(agent_res["fallback_events"]),
                        }
                    ),
                ),
            )

    await asyncio.gather(
        append_transcript_entries(
            pool,
            call_id,
            [
                {"role": "user", "text": user_text, "language": turn_lang},
                {
                    "role": "assistant",
                    "text": agent_res["reply_text"],
                    "provider": agent_res["active_provider"],
                    "model": agent_res["active_model"],
                    "language": tts.language_code,
                    "tool_traces": agent_res["tool_traces"],
                    "fallback_events": agent_res["fallback_events"],
                    "latencies": {
                        "stt_ms": stt_ms,
                        "agent_ms": agent_res["agent_ms"],
                        "tts_ms": tts.tts_ms,
                        "total_ms": total_ms,
                    },
                    "trace_id": trace_id,
                },
            ],
        ),
        _insert_turn_completed_event(),
    )

    bundle_after = await load_call_bundle(pool, call_id)
    after_session = bundle_after["session"]
    if (
        after_session["status"] == "handoff_requested"
        and sim_flags.get("simulate_unanswered")
    ):
        asyncio.create_task(_schedule_unanswered_simulation(request.app, call_id, delay_s=4.0))

    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle_after})

    return TurnResponse(
        call_id=str(call_id),
        user_text=user_text,
        reply_text=agent_res["reply_text"],
        language_code=tts.language_code,
        active_provider=agent_res["active_provider"],
        active_model=agent_res["active_model"],
        audio_base64=tts.audio_base64,
        tts_provider=tts.provider,
        stt_ms=stt_ms,
        agent_ms=agent_res["agent_ms"],
        tts_ms=tts.tts_ms,
        total_ms=total_ms,
        trace_id=trace_id,
        tool_traces=agent_res["tool_traces"],
        fallback_events=agent_res["fallback_events"],
        session_status=after_session["status"],
        handoff_summary=after_session["handoff_summary"],
        draft=bundle_after["draft"],
    )


@router.post("/calls/{call_id}/turns/text", response_model=TurnResponse, dependencies=[Depends(_rate_check)])
async def submit_text_turn(
    call_id: uuid.UUID,
    body: TextTurnRequest,
    request: Request,
) -> TurnResponse:
    async with _get_call_lock(request.app, str(call_id)):
        with tracer.start_as_current_span("voiceorder.turn_text") as span:
            span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
            span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))
            span.set_attribute(SpanAttributes.INPUT_VALUE, body.text)
            res = await _execute_agent_and_tts_turn(
                request=request,
                call_id=call_id,
                user_text=body.text.strip(),
                stt_ms=0,
            )
            span.set_attribute("agent_ms", res.agent_ms)
            span.set_attribute("tts_ms", res.tts_ms)
            span.set_attribute("total_ms", res.total_ms)
            return res


@router.post("/calls/{call_id}/turns/audio", response_model=TurnResponse, dependencies=[Depends(_rate_check)])
async def submit_audio_turn(
    call_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
) -> TurnResponse:
    pool = request.app.state.db_pool
    settings = request.app.state.settings
    audio_bytes = await file.read()

    async with _get_call_lock(request.app, str(call_id)):
        bundle = await load_call_bundle(pool, call_id)
        session = bundle["session"]
        agent_cfg = await get_agent_settings(pool)
        stt_hint = resolve_stt_language_hint(agent_cfg, session.get("language"))
        keyterms = await get_stt_keyterms(pool, limit=50)

        with tracer.start_as_current_span("voiceorder.turn_voice") as span:
            span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
            span.set_attribute(SpanAttributes.SESSION_ID, str(call_id))

            stt = await transcribe_audio(
                audio_bytes=audio_bytes,
                filename=file.filename or "recording.webm",
                content_type=file.content_type or "audio/webm",
                keyterms=keyterms,
                settings=settings,
                call_id=str(call_id),
                language_hint=stt_hint,
                http_client=getattr(request.app.state, "voice_http_client", None),
            )

            if not stt.ok:
                new_fail_count = int(session["stt_failure_count"]) + 1
                trace_id = current_trace_id_hex()
                async with pool.connection() as conn:
                    await conn.execute(
                        "UPDATE call_sessions SET stt_failure_count = %s WHERE id = %s",
                        (new_fail_count, call_id),
                    )
                    await conn.execute(
                        """
                        INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                        VALUES (%s, %s, 'stt_error', 'warning', %s)
                        """,
                        (
                            call_id,
                            trace_id,
                            Jsonb({"attempt": new_fail_count, "error": stt.error, "stt_ms": stt.stt_ms}),
                        ),
                    )

                if new_fail_count >= 3:
                    ctx = ToolContext(
                        pool=pool,
                        call_id=call_id,
                        order_id=(bundle.get("draft") or {}).get("order_id"),
                        retailer_id=session.get("retailer_id"),
                        trace_id=trace_id,
                    )
                    handoff_res = await request_human_handoff(
                        ctx,
                        reason="repeated_stt_failure",
                        summary=f"Speech recognition failed {new_fail_count} times ({stt.error}). Escalated for shopkeeper assistance.",
                    )
                    session_lang = session.get("language") or "hi-IN"
                    if session_lang == "te-IN":
                        reply_text = "క్షమించండి, మీ వాయిస్ సరిగ్గా వినిపించడం లేదు. ఇప్పుడే షాప్ ఓనర్‌కు వివరాలు పంపుతున్నాను — దయచేసి లైన్‌లో ఉండండి లేదా కింద టైప్ చేయండి."
                    elif session_lang == "en-IN":
                        reply_text = "Sorry, the audio is still unclear. I'm ringing the shopkeeper now—please stay on the line, or type your order below."
                    else:
                        reply_text = "माफ़ कीजिए, आवाज़ साफ़ नहीं आ रही है। मैं अभी दुकानदार जी को कॉल मिला रहा हूँ—लाइन पर रुकिए, या नीचे टाइप कर दीजिए।"
                    await append_transcript_entries(
                        pool,
                        call_id,
                        [
                            {"role": "user", "text": "[Unrecognized speech]"},
                            {"role": "assistant", "text": reply_text, "provider": "stt-escalation"},
                        ],
                    )
                    voice_client = getattr(request.app.state, "voice_http_client", None)
                    tts_route = await resolve_tts_routing(
                        agent_cfg,
                        session_lang,
                        settings,
                        http_client=voice_client,
                    )
                    tts = await synthesize_speech(
                        text=reply_text,
                        preferred_lang=session_lang,
                        settings=settings,
                        call_id=str(call_id),
                        speaker_override=tts_route["speaker_override"],
                        pace=agent_cfg["tts_pace"],
                        http_client=voice_client,
                        tts_provider=tts_route["tts_provider"],
                        cartesia_voice_id=tts_route["cartesia_voice_id"],
                    )
                    bundle_after = await load_call_bundle(pool, call_id)
                    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle_after})
                    return TurnResponse(
                        call_id=str(call_id),
                        user_text="[Unrecognized speech]",
                        reply_text=reply_text,
                        language_code=tts.language_code,
                        active_provider=session.get("active_llm_provider") or "stt-escalation",
                        active_model="stt-guardrail",
                        audio_base64=tts.audio_base64,
                        tts_provider=tts.provider,
                        stt_ms=stt.stt_ms,
                        agent_ms=0,
                        tts_ms=tts.tts_ms,
                        total_ms=stt.stt_ms + tts.tts_ms,
                        trace_id=trace_id,
                        tool_traces=[{"tool": "request_human_handoff", "args": {"reason": "repeated_stt_failure"}, "result": handoff_res}],
                        session_status=bundle_after["session"]["status"],
                        handoff_summary=bundle_after["session"]["handoff_summary"],
                        draft=bundle_after["draft"],
                        stt_escalated=True,
                    )

                session_lang = session.get("language") or "hi-IN"
                if session_lang == "te-IN":
                    reply_text = "క్షమించండి, సరిగ్గా వినిపించలేదు. మళ్ళీ చెప్పండి, లేదా కింద టైప్ చేయండి."
                elif session_lang == "en-IN":
                    reply_text = "Sorry, I couldn't hear that clearly. Could you repeat once, or type below?"
                else:
                    reply_text = "माफ़ कीजिए, आवाज़ साफ़ नहीं आई। कृपया एक बार फिर से बोलें, या नीचे टाइप करें।"
                voice_client = getattr(request.app.state, "voice_http_client", None)
                tts_route = await resolve_tts_routing(
                    agent_cfg,
                    session_lang,
                    settings,
                    http_client=voice_client,
                )
                tts = await synthesize_speech(
                    text=reply_text,
                    preferred_lang=session_lang,
                    settings=settings,
                    call_id=str(call_id),
                    speaker_override=tts_route["speaker_override"],
                    pace=agent_cfg["tts_pace"],
                    http_client=voice_client,
                    tts_provider=tts_route["tts_provider"],
                    cartesia_voice_id=tts_route["cartesia_voice_id"],
                )
                return TurnResponse(
                    call_id=str(call_id),
                    user_text="[Speech unclear]",
                    reply_text=reply_text,
                    language_code=tts.language_code,
                    active_provider="stt-retry",
                    active_model=settings.sarvam_stt_model,
                    audio_base64=tts.audio_base64,
                    tts_provider=tts.provider,
                    stt_ms=stt.stt_ms,
                    agent_ms=0,
                    tts_ms=tts.tts_ms,
                    total_ms=stt.stt_ms + tts.tts_ms,
                    trace_id=trace_id,
                    session_status=session["status"],
                    handoff_summary=session["handoff_summary"],
                    draft=bundle["draft"],
                )

            if session["stt_failure_count"] > 0:
                async with pool.connection() as conn:
                    await conn.execute("UPDATE call_sessions SET stt_failure_count = 0 WHERE id = %s", (call_id,))

            res = await _execute_agent_and_tts_turn(
                request=request,
                call_id=call_id,
                user_text=stt.transcript,
                stt_ms=stt.stt_ms,
                detected_lang=stt.language_code,
            )
            span.set_attribute("stt_ms", res.stt_ms)
            span.set_attribute("agent_ms", res.agent_ms)
            span.set_attribute("tts_ms", res.tts_ms)
            span.set_attribute("total_ms", res.total_ms)
            return res


@router.post("/calls/{call_id}/callback", dependencies=[Depends(_rate_check)])
async def submit_callback_form(
    call_id: uuid.UUID,
    body: CallbackRequestCreate,
    request: Request,
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    ctx = ToolContext(pool=pool, call_id=call_id, trace_id=current_trace_id_hex())
    res = await save_callback_request(ctx, preferred_time=body.preferred_time, reason=body.reason)
    bundle = await load_call_bundle(pool, call_id)
    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
    return {"callback": res, **bundle}


@router.post("/calls/{call_id}/end", dependencies=[Depends(_rate_check)])
async def end_call(call_id: uuid.UUID, request: Request) -> dict[str, Any]:
    pool = request.app.state.db_pool
    async with call_scoped_transaction(pool, call_id) as conn:
        row = await (
            await conn.execute("SELECT exotel_call_sid FROM call_sessions WHERE id = %s", (call_id,))
        ).fetchone()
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
    if row and row.get("exotel_call_sid"):
        from app.telephony.exotel_adapter import hangup_exotel_call

        await hangup_exotel_call(
            row["exotel_call_sid"],
            request.app.state.settings,
            http_client=getattr(request.app.state, "voice_http_client", None),
        )

    _cleanup_call_lock(request.app, str(call_id))
    rl = getattr(request.app.state, "rate_limiter", None)
    if rl is not None and hasattr(rl, "release_session"):
        rl.release_session(str(call_id))

    bundle = await load_call_bundle(pool, call_id)
    await request.app.state.ws_manager.broadcast(str(call_id), {"type": "session_update", "data": bundle})
    return bundle

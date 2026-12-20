"""Standalone LangGraph StateGraph orchestration with AsyncPostgresSaver checkpointing."""

from __future__ import annotations

import asyncio
import json
import operator
import re
import time
import uuid
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.agent.llm_router import AllProvidersFailedError, MultiProviderLLMRouter
from app.agent.prompts import SYSTEM_PROMPT
from app.agent.tools import TOOL_SCHEMAS, ToolContext, dispatch_tool, get_current_draft
from app.api.call_store import load_live_state_context_line
from app.config import Settings
from app.db.pool import call_scoped_transaction
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, current_trace_id_hex, get_tracer

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.graph")


_LANG_LABEL_PREFIX_RE = re.compile(
    r"^\s*(?:తెలుగు|हिन्दी|हिंदी|English|Hindi|Telugu|Hinglish|Tenglish)\s*[:\-–—]\s*",
    flags=re.IGNORECASE,
)


def _strip_language_label_prefix(reply_text: str) -> str:
    """Remove accidental literal language-label prefixes like 'తెలుగు:' or 'हिन्दी:'."""
    return _LANG_LABEL_PREFIX_RE.sub("", reply_text or "").strip()


def _format_count_unit_local(count_unit: str, lang: str) -> str:
    if lang == "te-IN":
        return {
            "strip": "స్ట్రిప్",
            "sachet": "సాచెట్",
            "bottle": "బాటిల్",
            "can": "క్యాన్",
            "box": "బాక్స్",
            "jar": "జార్",
            "tube": "ట్యూబ్",
            "unit": "యూనిట్",
            "packet": "ప్యాకెట్",
            "pack": "ప్యాక్",
            "case": "కేస్",
        }.get(count_unit, count_unit)
    if lang == "hi-IN":
        return {
            "strip": "स्ट्रिप",
            "sachet": "सैशे",
            "bottle": "बोतल",
            "can": "कैन",
            "box": "बॉक्स",
            "jar": "जार",
            "tube": "ट्यूब",
            "unit": "यूनिट",
            "packet": "पैकेट",
            "pack": "पैक",
            "case": "केस",
        }.get(count_unit, count_unit)
    return count_unit


def _detect_reply_lang(reply_text: str, retailer_context: str) -> str:
    if any("\u0c00" <= c <= "\u0c7f" for c in reply_text):
        return "te-IN"
    if any("\u0900" <= c <= "\u097f" for c in reply_text):
        return "hi-IN"
    for candidate in ("te-IN", "hi-IN", "en-IN"):
        if (
            f"Target reply language: {candidate}" in retailer_context
            or f"language detected: {candidate}" in retailer_context
        ):
            return candidate
    for candidate in ("te-IN", "hi-IN", "en-IN"):
        if candidate in retailer_context and not reply_text.strip():
            return candidate
    return "en-IN" if reply_text.strip() else "hi-IN"


def _enforce_authoritative_confirmation_reply(
    reply_text: str,
    tool_traces: list[dict[str, Any]],
    retailer_context: str,
) -> str:
    """Guarantee confirmed order replies never quote stale/mismatched totals or quantities."""
    confirmed: dict[str, Any] | None = None
    for tt in reversed(tool_traces or []):
        if tt.get("tool") == "confirm_order" and isinstance(tt.get("result"), dict) and tt["result"].get("ok"):
            confirmed = tt["result"]
            break
    if not confirmed:
        return reply_text

    expected_rupees = int(confirmed.get("total_paise") or 0) // 100
    expected_inr = str(confirmed.get("total_inr") or f"₹{expected_rupees}")
    items = confirmed.get("items") or []

    clean_no_commas = reply_text.replace(",", "")
    allowed_rupee_vals = (
        {expected_rupees}
        | {int(it.get("unit_price_paise") or 0) // 100 for it in items}
        | {int(it.get("line_total_paise") or 0) // 100 for it in items}
    )

    rupee_mentions = [int(m) for m in re.findall(r"₹\s*(\d+)", clean_no_commas)]
    rupee_mentions.extend(
        int(m)
        for m in re.findall(
            r"(?:total|कुल|మొత్తం|rupees?|rs\.?|रुपये|రూపాయలు)\s*(?::|=|is|हैं|हुआ)?\s*(?:₹\s*)?(\d+)",
            clean_no_commas,
            flags=re.IGNORECASE,
        )
    )
    rupee_mentions.extend(
        int(m)
        for m in re.findall(
            r"(?<!\d)(\d+)\s*(?:rupees?|rs\.?|रुपये|రూపాయలు)",
            clean_no_commas,
            flags=re.IGNORECASE,
        )
    )
    has_wrong_rupee = any(val not in allowed_rupee_vals for val in rupee_mentions)
    missing_total = not bool(re.search(rf"(?<!\d){expected_rupees}(?!\d)", clean_no_commas))

    # Strip order numbers (#12), currency values (₹136), and pharma strengths/pack descriptors (not bare item counts!)
    qty_scan_text = re.sub(
        r"#\s*\d+|₹\s*\d+|\b(?:Dolo\s+\d+|MT-\d+)\b|\b\d+(?:\.\d+)?\s*(?:mg|ml|g|gm|gms|kg|l|ltr|%|tabs?|caps?|lozenges?|strips?/box|s)\b",
        " ",
        clean_no_commas,
        flags=re.IGNORECASE,
    )
    missing_qty = any(
        not bool(re.search(rf"(?<!\d){int(it.get('quantity') or 0)}(?!\d)", qty_scan_text))
        for it in items
    )

    if reply_text.strip() and not has_wrong_rupee and not missing_total and not missing_qty:
        return reply_text

    lang = _detect_reply_lang(reply_text, retailer_context)
    order_id = confirmed.get("order_id")
    item_strs = [
        f"{it['quantity']} {_format_count_unit_local(str(it.get('count_unit') or 'pack'), lang)} {it['product_label']}"
        for it in items
    ]
    joined = ", ".join(item_strs)
    if lang == "te-IN":
        return f"Order #{order_id} confirm అయింది — {joined}, total {expected_inr} PTR. WhatsApp లో slip పంపుతాము. ధన్యవాదాలు!"
    if lang == "hi-IN":
        return f"Order #{order_id} confirm हो गया — {joined}, total {expected_inr} PTR। WhatsApp पर order slip भेज रहे हैं। धन्यवाद!"
    return f"Order #{order_id} confirmed — {joined}, total {expected_inr} PTR. We'll send the slip on WhatsApp. Thanks!"


def _format_draft_fallback_reply(draft: dict[str, Any], lang: str) -> str:
    """Build a truthful spoken summary directly from the latest Postgres draft snapshot."""
    items = draft.get("items") or []
    total_inr = str(draft.get("total_inr") or "₹0")
    if not items:
        if lang == "te-IN":
            return "ప్రస్తుతం మీ ఆర్డర్‌లో ఏ వస్తువులు లేవు. చెప్పండి, ఏమి పంపాలి?"
        if lang == "hi-IN":
            return "अभी आपके ऑर्डर में कोई आइटम नहीं है। बताइए, क्या भेजना है?"
        return "Your order draft is currently empty. What would you like to add?"

    item_strs = [
        f"{it['quantity']} {_format_count_unit_local(str(it.get('count_unit') or 'pack'), lang)} {it['product_label']}"
        for it in items
    ]
    joined = ", ".join(item_strs)
    if lang == "te-IN":
        return f"ప్రస్తుతం మీ ఆర్డర్‌లో {joined} ఉన్నాయి, మొత్తం {total_inr}. తర్వాత ఏమి చేయమంటారు?"
    if lang == "hi-IN":
        return f"अभी आपके ऑर्डर में {joined} हैं, कुल {total_inr}। बताइए आगे क्या करना है?"
    return f"Your current draft has {joined}, total {total_inr}. What would you like to do next?"


def _append_messages(
    existing: list[dict[str, Any]] | None,
    updates: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    base = list(existing or [])
    if updates:
        base.extend(updates)
    return base


def _turn_scoped_list(
    existing: list[Any] | None,
    updates: list[Any] | None,
) -> list[Any]:
    """Accumulate items within a single turn, resetting whenever '__RESET__' sentinel leads."""
    if updates and updates[0] == "__RESET__":
        return list(updates[1:])
    base = list(existing or [])
    if updates:
        base.extend(updates)
    return base


class AgentState(TypedDict):
    messages: Annotated[list[dict[str, Any]], _append_messages]
    call_id: str
    retailer_context: str
    turn_iterations: int
    total_tool_calls: int
    active_provider: str
    active_model: str
    turn_tool_traces: Annotated[list[dict[str, Any]], _turn_scoped_list]
    turn_fallback_events: Annotated[list[dict[str, Any]], _turn_scoped_list]
    turn_prompt_tokens: int
    turn_completion_tokens: int
    force_groq_429: bool
    simulate_outage: bool


class VoiceOrderGraphRunner:
    """Compiles and runs the standalone LangGraph agent backed by AsyncPostgresSaver."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        router: MultiProviderLLMRouter,
        settings: Settings,
        checkpointer: AsyncPostgresSaver | None = None,
    ) -> None:
        self.pool = pool
        self.router = router
        self.settings = settings
        self.checkpointer = checkpointer
        self.graph = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(AgentState)
        builder.add_node("agent_reason", self._agent_reason_node)
        builder.add_node("execute_tools", self._execute_tools_node)

        builder.add_edge(START, "agent_reason")
        builder.add_conditional_edges(
            "agent_reason",
            self._route_after_reason,
            {
                "execute_tools": "execute_tools",
                "done": END,
            },
        )
        builder.add_edge("execute_tools", "agent_reason")

        if self.checkpointer is not None:
            return builder.compile(checkpointer=self.checkpointer)
        return builder.compile()

    async def _record_call_event(
        self,
        call_id: str,
        event_type: str,
        payload: dict[str, Any],
        severity: str = "info",
    ) -> None:
        trace_id = current_trace_id_hex()
        call_uuid = uuid.UUID(call_id)
        async with call_scoped_transaction(self.pool, call_uuid) as conn:
            await conn.execute(
                """
                INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (call_uuid, trace_id, event_type, severity, Jsonb(payload)),
            )

    async def _agent_reason_node(
        self,
        state: AgentState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        call_id = state["call_id"]
        cfg = (config or {}).get("configurable") or {}
        iteration = state.get("turn_iterations", 0)
        max_iters = self.settings.max_tool_iterations_per_turn
        total_tools = state.get("total_tool_calls", 0)
        already_confirmed_in_turn = any(
            t.get("tool") == "confirm_order" and isinstance(t.get("result"), dict) and t["result"].get("ok")
            for t in (state.get("turn_tool_traces") or [])
        )
        already_ended_in_turn = any(
            t.get("tool") == "end_call" and isinstance(t.get("result"), dict) and t["result"].get("ok")
            for t in (state.get("turn_tool_traces") or [])
        )

        allow_tools = (
            iteration < max_iters
            and total_tools < self.settings.max_tool_calls_per_call
            and not already_confirmed_in_turn
            and not already_ended_in_turn
        )
        live_state_line = await load_live_state_context_line(
            self.pool,
            uuid.UUID(call_id),
            order_id=cfg.get("order_id"),
        )
        # Byte-stable leading system message + static tools prefix; push volatile state to the tail
        volatile_parts: list[str] = []
        if state.get("retailer_context"):
            volatile_parts.append(f"Current Call Context:\n{state['retailer_context']}")
        if "Live DB State:" not in (state.get("retailer_context") or ""):
            volatile_parts.append(live_state_line)
        if already_confirmed_in_turn:
            volatile_parts.append(
                "Order is CONFIRMED and locked in DB. State ONLY the authoritative items, count_unit, "
                "and total_inr from confirm_order—do NOT call prepare_order_readback or edit tools."
            )
        elif already_ended_in_turn:
            volatile_parts.append("The call is now ending. Say a brief, warm closing goodbye and stop calling tools.")
        elif not allow_tools:
            volatile_parts.append(
                "Tool call limit reached for this turn. Summarize cleanly for the caller "
                "without calling more tools."
            )

        history = [dict(m) for m in state["messages"]]
        if volatile_parts:
            tail_context = "\n\n[Runtime Context]:\n" + "\n".join(volatile_parts)
            last_user_idx = -1
            for idx in range(len(history) - 1, -1, -1):
                if history[idx].get("role") == "user":
                    last_user_idx = idx
                    break
            if last_user_idx >= 0:
                history[last_user_idx] = {
                    **history[last_user_idx],
                    "content": f"{history[last_user_idx].get('content') or ''}{tail_context}",
                }
            else:
                history.append({"role": "user", "content": tail_context.strip()})

        llm_messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history]

        try:
            res = await self.router.complete(
                call_id=call_id,
                messages=llm_messages,
                tools=TOOL_SCHEMAS if allow_tools else None,
                force_groq_429=bool(state.get("force_groq_429")),
            )
            for fb in res.fallback_events:
                await self._record_call_event(
                    call_id,
                    "llm_fallback",
                    {**fb, "recovered_with": res.provider, "recovered_model": res.model},
                    severity="warning",
                )

            async with self.pool.connection() as conn:
                await conn.execute(
                    "UPDATE call_sessions SET active_llm_provider = %s WHERE id = %s",
                    (f"{res.provider}:{res.model}", uuid.UUID(call_id)),
                )

            return {
                "messages": [res.message],
                "active_provider": res.provider,
                "active_model": res.model,
                "turn_fallback_events": res.fallback_events,
                "turn_prompt_tokens": state.get("turn_prompt_tokens", 0) + res.prompt_tokens,
                "turn_completion_tokens": state.get("turn_completion_tokens", 0) + res.completion_tokens,
            }
        except AllProvidersFailedError as exc:
            for fb in exc.fallback_events:
                await self._record_call_event(
                    call_id,
                    "llm_provider_error",
                    fb,
                    severity="error",
                )
            ctx_lang = _detect_reply_lang("", state.get("retailer_context") or "")
            if already_ended_in_turn:
                if ctx_lang == "te-IN":
                    err_text = "ధన్యవాదాలు, మళ్ళీ కాల్ చేయండి! మీ రోజు శుభప్రదంగా ఉండాలి."
                elif ctx_lang == "en-IN":
                    err_text = "Thank you for ordering with VoiceOrder! Have a great day, goodbye."
                else:
                    err_text = "धन्यवाद, आपका दिन शुभ हो! फिर कॉल कीजिएगा।"
            elif ctx_lang == "te-IN":
                err_text = "క్షమించండి, ప్రస్తుతం సిస్టమ్ కనెక్ట్ కావడంలో సమస్య ఉంది. దయచేసి లైన్‌లో ఉండండి లేదా షాప్ ఓనర్ కాల్ బ్యాక్ అడగండి."
            elif ctx_lang == "en-IN":
                err_text = "Sorry, I am having trouble connecting right now—please hold or ask for a callback from our shopkeeper."
            else:
                err_text = "माफ़ कीजिए, अभी सिस्टम से जुड़ने में थोड़ी दिक्कत आ रही है। कृपया थोड़ी देर रुकें या दुकानदार से कॉलबैक का अनुरोध करें।"
            fallback_reply = {"role": "assistant", "content": err_text}
            return {
                "messages": [fallback_reply],
                "active_provider": "unavailable",
                "active_model": "none",
                "turn_fallback_events": exc.fallback_events,
            }

    def _route_after_reason(self, state: AgentState) -> str:
        messages = state.get("messages") or []
        if not messages:
            return "done"
        last = messages[-1]
        has_tools = bool(last.get("tool_calls"))
        if (
            has_tools
            and state.get("turn_iterations", 0) < self.settings.max_tool_iterations_per_turn
            and state.get("total_tool_calls", 0) < self.settings.max_tool_calls_per_call
        ):
            return "execute_tools"
        return "done"

    async def _execute_tools_node(
        self,
        state: AgentState,
        config: RunnableConfig,
    ) -> dict[str, Any]:
        call_id = state["call_id"]
        cfg = (config or {}).get("configurable") or {}
        trusted_call_id = uuid.UUID(str(cfg.get("call_id") or call_id))
        last = state["messages"][-1]
        tool_calls = last.get("tool_calls") or []
        ctx = ToolContext(
            pool=self.pool,
            call_id=trusted_call_id,
            order_id=cfg.get("order_id"),
            retailer_id=cfg.get("retailer_id"),
            trace_id=current_trace_id_hex(),
            simulate_outage=bool(state.get("simulate_outage")),
        )

        tool_messages: list[dict[str, Any]] = []
        tool_traces: list[dict[str, Any]] = []

        # Bulk-wipe safety guard: block unconfirmed multi-item zero deletions (>=2 items in one batch)
        zero_delete_indices: list[int] = []
        has_confirm_clear = False
        for idx, tc in enumerate(tool_calls):
            if tc["function"]["name"] == "update_draft_item":
                try:
                    parsed = json.loads(tc["function"].get("arguments") or "{}")
                except Exception:
                    parsed = {}
                if parsed.get("quantity") == 0:
                    zero_delete_indices.append(idx)
                    if parsed.get("confirm_clear_all"):
                        has_confirm_clear = True
        block_bulk_clear = len(zero_delete_indices) >= 2 and not has_confirm_clear

        read_only_tools = {"list_categories", "search_catalogue", "find_alternatives", "get_last_confirmed_order"}

        async def _run_one_tool(idx: int, tc: dict[str, Any]) -> tuple[int, str, dict[str, Any], dict[str, Any], int, str, str]:
            fn_name = tc["function"]["name"]
            raw_args = tc["function"].get("arguments") or "{}"
            args = json.loads(raw_args)
            t0 = time.perf_counter()

            with tracer.start_as_current_span(f"tool.{fn_name}") as span:
                span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.TOOL.value)
                span.set_attribute(SpanAttributes.TOOL_NAME, fn_name)
                span.set_attribute(SpanAttributes.TOOL_PARAMETERS, raw_args)
                span.set_attribute(SpanAttributes.INPUT_VALUE, raw_args)
                span.set_attribute(SpanAttributes.SESSION_ID, call_id)

                if block_bulk_clear and idx in zero_delete_indices:
                    result = {
                        "ok": False,
                        "error": "CONFIRM_CLEAR_ALL_REQUIRED",
                        "message": (
                            f"Blocked unconfirmed bulk clear across {len(zero_delete_indices)} items. "
                            "Ask the caller which specific product to remove or if they want to empty the whole cart."
                        ),
                    }
                else:
                    result = await dispatch_tool(ctx, fn_name, args)
                duration_ms = int((time.perf_counter() - t0) * 1000)
                serialized = json.dumps(result, ensure_ascii=False)
                span.set_attribute(SpanAttributes.OUTPUT_VALUE, serialized[:2000])
                span.set_attribute("tool.ok", bool(result.get("ok", True)))
                span.set_attribute("tool.duration_ms", duration_ms)

            return idx, fn_name, args, result, duration_ms, serialized, tc["id"]

        executed_results: list[tuple[int, str, dict[str, Any], dict[str, Any], int, str, str]] = []
        cursor = 0
        while cursor < len(tool_calls):
            fn_cur = tool_calls[cursor]["function"]["name"]
            if fn_cur in read_only_tools:
                ro_batch: list[tuple[int, dict[str, Any]]] = []
                while cursor < len(tool_calls) and tool_calls[cursor]["function"]["name"] in read_only_tools:
                    ro_batch.append((cursor, tool_calls[cursor]))
                    cursor += 1
                if len(ro_batch) > 1:
                    executed_results.extend(await asyncio.gather(*[_run_one_tool(i, tc) for i, tc in ro_batch]))
                else:
                    executed_results.append(await _run_one_tool(ro_batch[0][0], ro_batch[0][1]))
            else:
                executed_results.append(await _run_one_tool(cursor, tool_calls[cursor]))
                cursor += 1

        executed_results.sort(key=lambda item: item[0])
        for _idx, fn_name, args, result, duration_ms, serialized, tc_id in executed_results:
            severity = "info" if result.get("ok", True) else "warning"
            await self._record_call_event(
                call_id,
                f"tool:{fn_name}",
                {
                    "tool": fn_name,
                    "args": args,
                    "ok": bool(result.get("ok", True)),
                    "error": result.get("error"),
                    "duration_ms": duration_ms,
                    "result_summary": serialized[:500],
                },
                severity=severity,
            )

            logger.info(
                "agent_tool_executed",
                call_id=call_id,
                tool=fn_name,
                ok=bool(result.get("ok", True)),
                duration_ms=duration_ms,
            )

            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": serialized,
                }
            )
            tool_traces.append(
                {
                    "tool": fn_name,
                    "args": args,
                    "result": result,
                    "duration_ms": duration_ms,
                }
            )

        return {
            "messages": tool_messages,
            "turn_iterations": state.get("turn_iterations", 0) + 1,
            "total_tool_calls": state.get("total_tool_calls", 0) + len(tool_calls),
            "turn_tool_traces": tool_traces,
        }

    async def run_turn(
        self,
        *,
        call_id: str,
        user_text: str,
        retailer_context: str = "",
        force_groq_429: bool = False,
        simulate_outage: bool = False,
        order_id: int | None = None,
        retailer_id: int | None = None,
    ) -> dict[str, Any]:
        """Run one conversational turn through LangGraph and return assistant reply & telemetry."""
        t0 = time.perf_counter()
        config: RunnableConfig = {
            "configurable": {
                "thread_id": call_id,
                "call_id": call_id,
                "order_id": order_id,
                "retailer_id": retailer_id,
            }
        }

        with tracer.start_as_current_span("voiceorder.agent_turn") as span:
            span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.AGENT.value)
            span.set_attribute(SpanAttributes.SESSION_ID, call_id)
            span.set_attribute(SpanAttributes.INPUT_VALUE, user_text)

            input_state: dict[str, Any] = {
                "messages": [{"role": "user", "content": user_text}],
                "call_id": call_id,
                "retailer_context": retailer_context,
                "turn_iterations": 0,
                "active_provider": "",
                "active_model": "",
                "turn_tool_traces": ["__RESET__"],
                "turn_fallback_events": ["__RESET__"],
                "turn_prompt_tokens": 0,
                "turn_completion_tokens": 0,
                "force_groq_429": force_groq_429,
                "simulate_outage": simulate_outage,
            }
            # Preserve total_tool_calls if checkpoint exists, otherwise seed 0
            if self.checkpointer is not None:
                existing_snap = await self.graph.aget_state(config)
                if not existing_snap or not existing_snap.values:
                    input_state["total_tool_calls"] = 0
            else:
                input_state["total_tool_calls"] = 0

            final_state = await self.graph.ainvoke(input_state, config=config)
            agent_ms = int((time.perf_counter() - t0) * 1000)

            messages = final_state.get("messages", [])
            last_user_idx = -1
            for idx in range(len(messages) - 1, -1, -1):
                if messages[idx].get("role") == "user":
                    last_user_idx = idx
                    break
            turn_msgs = messages[last_user_idx + 1 :] if last_user_idx >= 0 else messages
            prev_assistant_text = ""
            if last_user_idx > 0:
                for pmsg in reversed(messages[:last_user_idx]):
                    if pmsg.get("role") == "assistant" and str(pmsg.get("content") or "").strip():
                        prev_assistant_text = str(pmsg["content"]).strip()
                        break

            reply_text = ""
            for msg in reversed(turn_msgs):
                if msg.get("role") == "assistant" and str(msg.get("content") or "").strip():
                    reply_text = str(msg["content"]).strip()
                    break

            tool_traces = final_state.get("turn_tool_traces", [])
            reply_text = _strip_language_label_prefix(reply_text)
            reply_text = _enforce_authoritative_confirmation_reply(
                reply_text,
                tool_traces,
                retailer_context,
            )

            had_end_call = any(
                t.get("tool") == "end_call" and isinstance(t.get("result"), dict) and t["result"].get("ok")
                for t in (tool_traces or [])
            )
            if not reply_text and had_end_call:
                end_lang = _detect_reply_lang("", retailer_context)
                if end_lang == "te-IN":
                    reply_text = "ధన్యవాదాలు, మళ్ళీ కాల్ చేయండి! మీ రోజు శుభప్రదంగా ఉండాలి."
                elif end_lang == "en-IN":
                    reply_text = "Thank you for ordering with VoiceOrder! Have a great day, goodbye."
                else:
                    reply_text = "धन्यवाद, आपका दिन शुभ हो! फिर कॉल कीजिएगा।"

            had_draft_mutation = any(
                t.get("tool") == "update_draft_item" and isinstance(t.get("result"), dict) and t["result"].get("ok")
                for t in (tool_traces or [])
            )
            if not reply_text or had_draft_mutation:
                live_draft = await get_current_draft(
                    ToolContext(
                        pool=self.pool,
                        call_id=uuid.UUID(call_id),
                        order_id=order_id,
                        retailer_id=retailer_id,
                    )
                )
                draft_items = live_draft.get("items") or []
                looks_empty_claim = any(
                    kw in reply_text.lower()
                    for kw in ("खाली", "empty", "no items", "हटा दिए गए", "ఏ వస్తువులు లేవు")
                )
                repeated_prev = bool(prev_assistant_text and reply_text == prev_assistant_text)
                if not reply_text or (had_draft_mutation and ((draft_items and looks_empty_claim) or repeated_prev)):
                    fallback_lang = _detect_reply_lang(reply_text or user_text, retailer_context)
                    reply_text = _format_draft_fallback_reply(live_draft, fallback_lang)

            span.set_attribute(SpanAttributes.OUTPUT_VALUE, reply_text)
            span.set_attribute("agent_ms", agent_ms)
            span.set_attribute("llm.active_provider", final_state.get("active_provider", ""))
            span.set_attribute("llm.active_model", final_state.get("active_model", ""))

            return {
                "reply_text": reply_text,
                "active_provider": final_state.get("active_provider", ""),
                "active_model": final_state.get("active_model", ""),
                "tool_traces": final_state.get("turn_tool_traces", []),
                "fallback_events": final_state.get("turn_fallback_events", []),
                "prompt_tokens": final_state.get("turn_prompt_tokens", 0),
                "completion_tokens": final_state.get("turn_completion_tokens", 0),
                "agent_ms": agent_ms,
                "trace_id": current_trace_id_hex(),
            }


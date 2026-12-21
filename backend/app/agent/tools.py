"""Authoritative database-backed tools exposed to the standalone LangGraph agent."""

from __future__ import annotations

import asyncio
import random
import re
import uuid
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.db.pool import call_scoped_transaction, dashboard_scoped_transaction, format_paise_inr


def _product_label(row: dict[str, Any]) -> str:
    return f"{row['name']} ({row['variant']}, {row['unit']})"


def _count_unit_for_product(row: dict[str, Any]) -> str:
    """Return singular spoken count unit ('strip', 'sachet', 'bottle', 'box', 'pack', etc.) so quantities are never misspoken."""
    explicit = (row.get("count_unit") or row.get("product_count_unit") or "").strip().lower()
    if explicit:
        return explicit
    unit_lower = (row.get("unit") or row.get("product_unit") or "").lower()
    for token in ("strip", "sachet", "bottle", "tube", "can", "jar", "box", "case", "unit"):
        if token in unit_lower:
            return token
    cat_lower = (row.get("category") or row.get("product_category") or "").lower()
    if "dairy" in cat_lower or "1l" in unit_lower:
        return "packet"
    return "pack"


def _tokenize(text: str) -> list[str]:
    # Support English/ASCII, Devanagari (Hindi), and Telugu scripts only.
    return [tok for tok in re.split(r"[^a-z0-9\u0900-\u097f\u0c00-\u0c7f]+", text.lower()) if tok]


_PACKAGING_NOISE_TOKENS = {
    "packet",
    "packets",
    "pack",
    "packs",
    "pkt",
    "pkts",
    "strip",
    "strips",
    "sachet",
    "sachets",
    "tube",
    "tubes",
    "can",
    "cans",
    "jar",
    "jars",
    "unit",
    "units",
    "tabs",
    "caps",
    "dabba",
    "dabbe",
    "piece",
    "pieces",
    "pcs",
    "pouch",
    "pouches",
}


@dataclass
class ToolContext:
    pool: AsyncConnectionPool
    call_id: uuid.UUID
    order_id: int | None = None
    retailer_id: int | None = None
    trace_id: str | None = None
    simulate_outage: bool = False


async def _record_event(
    pool: AsyncConnectionPool,
    call_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    severity: str = "info",
    trace_id: str | None = None,
) -> None:
    async with call_scoped_transaction(pool, call_id) as conn:
        await conn.execute(
            """
            INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (call_id, trace_id, event_type, severity, Jsonb(payload)),
        )


async def _check_outage_with_bounded_retry(ctx: ToolContext, op_name: str) -> dict[str, Any] | None:
    """Simulate transient inventory service outage with bounded jittered retries (~0.5s, ~1.2s)."""
    async with ctx.pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT sim_flags_json FROM call_sessions WHERE id = %s",
                (ctx.call_id,),
            )
        ).fetchone()
    flags = (row or {}).get("sim_flags_json") or {}
    outage_active = bool(ctx.simulate_outage or flags.get("simulate_outage"))
    if not outage_active:
        return None

    backoff_delays = [0.45, 1.1]
    for attempt, base_delay in enumerate(backoff_delays, start=1):
        jitter = random.uniform(0.0, 0.15)
        await _record_event(
            ctx.pool,
            ctx.call_id,
            "inventory_retry",
            {"operation": op_name, "attempt": attempt, "backoff_ms": int((base_delay + jitter) * 1000)},
            severity="warning",
            trace_id=ctx.trace_id,
        )
        await asyncio.sleep(base_delay + jitter)

    await _record_event(
        ctx.pool,
        ctx.call_id,
        "inventory_outage_error",
        {"operation": op_name, "error": "Inventory backend unreachable after retries"},
        severity="error",
        trace_id=ctx.trace_id,
    )
    return {
        "ok": False,
        "error": "inventory_outage",
        "retryable": True,
        "message": (
            "The live inventory and pricing service is temporarily unreachable. "
            "Do NOT guess prices or stock. Apologize honestly to the caller and offer to retry shortly, "
            "escalate to the shopkeeper via request_human_handoff, or save a callback request."
        ),
    }


async def _get_or_create_active_draft(
    conn: Any,
    call_id: uuid.UUID,
    expected_order_id: int | None = None,
    default_retailer_id: int | None = None,
) -> dict[str, Any]:
    session_row = await (
        await conn.execute("SELECT retailer_id FROM call_sessions WHERE id = %s", (call_id,))
    ).fetchone()
    retailer_id = session_row["retailer_id"] if session_row and session_row.get("retailer_id") is not None else default_retailer_id

    if expected_order_id is not None:
        order = await (
            await conn.execute(
                """
                SELECT * FROM orders
                WHERE id = %s AND call_id = %s AND status IN ('draft', 'awaiting_confirmation')
                ORDER BY id DESC LIMIT 1
                """,
                (expected_order_id, call_id),
            )
        ).fetchone()
        if order:
            return order

    order = await (
        await conn.execute(
            """
            SELECT * FROM orders
            WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation')
            ORDER BY id DESC LIMIT 1
            """,
            (call_id,),
        )
    ).fetchone()
    if order:
        return order

    created = await (
        await conn.execute(
            """
            INSERT INTO orders (call_id, retailer_id, status)
            VALUES (%s, %s, 'draft')
            RETURNING *
            """,
            (call_id, retailer_id),
        )
    ).fetchone()
    return created


async def _fetch_order_snapshot(conn: Any, order_id: int, call_id: uuid.UUID | None = None) -> dict[str, Any]:
    if call_id is not None:
        order = await (
            await conn.execute("SELECT * FROM orders WHERE id = %s AND call_id = %s", (order_id, call_id))
        ).fetchone()
        items = await (
            await conn.execute(
                """
                SELECT oi.product_id, oi.product_label, oi.quantity, oi.unit_price_paise,
                       p.stock AS current_stock, p.is_active, p.unit AS product_unit,
                       p.count_unit AS product_count_unit, p.category AS product_category,
                       p.mrp_paise, p.gst_pct, p.schedule_type, p.units_per_box, p.batch_no, p.expiry_ym
                FROM order_items oi
                JOIN products p ON p.id = oi.product_id
                WHERE oi.order_id = %s AND oi.call_id = %s
                ORDER BY oi.id ASC
                """,
                (order_id, call_id),
            )
        ).fetchall()
    else:
        order = await (await conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,))).fetchone()
        items = await (
            await conn.execute(
                """
                SELECT oi.product_id, oi.product_label, oi.quantity, oi.unit_price_paise,
                       p.stock AS current_stock, p.is_active, p.unit AS product_unit,
                       p.count_unit AS product_count_unit, p.category AS product_category,
                       p.mrp_paise, p.gst_pct, p.schedule_type, p.units_per_box, p.batch_no, p.expiry_ym
                FROM order_items oi
                JOIN products p ON p.id = oi.product_id
                WHERE oi.order_id = %s
                ORDER BY oi.id ASC
                """,
                (order_id,),
            )
        ).fetchall()

    formatted_items = []
    summary_parts = []
    subtotal_paise = 0
    for item in items:
        line_total = item["quantity"] * item["unit_price_paise"]
        subtotal_paise += line_total
        count_unit = _count_unit_for_product(item)
        unit_inr = format_paise_inr(item["unit_price_paise"])
        line_inr = format_paise_inr(line_total)
        formatted_items.append(
            {
                "product_id": item["product_id"],
                "product_label": item["product_label"],
                "quantity": item["quantity"],
                "unit": item["product_unit"],
                "count_unit": count_unit,
                "unit_price_paise": item["unit_price_paise"],
                "unit_price_inr": unit_inr,
                "line_total_paise": line_total,
                "line_total_inr": line_inr,
                "mrp_paise": item.get("mrp_paise"),
                "mrp_inr": format_paise_inr(item["mrp_paise"]) if item.get("mrp_paise") is not None else None,
                "gst_pct": float(item.get("gst_pct") or 5.0),
                "schedule_type": item.get("schedule_type") or "OTC",
                "units_per_box": int(item.get("units_per_box") or 1),
                "batch_no": item.get("batch_no"),
                "expiry_ym": item.get("expiry_ym"),
                "current_stock": item["current_stock"],
            }
        )
        summary_parts.append(f"{item['quantity']} {count_unit}(s) {item['product_label']} @ {unit_inr} = {line_inr}")

    total_inr = format_paise_inr(subtotal_paise)
    return {
        "order_id": order["id"],
        "status": order["status"],
        "draft_version": order.get("draft_version") or 1,
        "readback_version": order.get("readback_version"),
        "delivery_note": order["delivery_note"],
        "subtotal_paise": subtotal_paise,
        "total_paise": subtotal_paise,
        "total_inr": total_inr,
        "items": formatted_items,
        "authoritative_summary": f"{', '.join(summary_parts)} | Total: {total_inr}" if summary_parts else f"Empty draft | Total: {total_inr}",
        "confirmed_at": order["confirmed_at"].isoformat() if order["confirmed_at"] else None,
    }


async def _recompute_order_totals(
    conn: Any,
    order_id: int,
    call_id: uuid.UUID,
    new_status: str | None = None,
    bump_version: bool = False,
) -> dict[str, Any]:
    row = await (
        await conn.execute(
            "SELECT COALESCE(SUM(quantity * unit_price_paise), 0) AS subtotal FROM order_items WHERE order_id = %s AND call_id = %s",
            (order_id, call_id),
        )
    ).fetchone()
    subtotal = int(row["subtotal"])
    if bump_version and new_status == "draft":
        await conn.execute(
            """
            UPDATE orders
            SET subtotal_paise = %s,
                total_paise = %s,
                status = 'draft',
                draft_version = COALESCE(draft_version, 1) + 1,
                readback_version = NULL
            WHERE id = %s AND call_id = %s
            """,
            (subtotal, subtotal, order_id, call_id),
        )
    elif new_status == "awaiting_confirmation":
        await conn.execute(
            """
            UPDATE orders
            SET subtotal_paise = %s,
                total_paise = %s,
                status = 'awaiting_confirmation',
                readback_version = COALESCE(draft_version, 1)
            WHERE id = %s AND call_id = %s
            """,
            (subtotal, subtotal, order_id, call_id),
        )
    elif new_status:
        await conn.execute(
            "UPDATE orders SET subtotal_paise = %s, total_paise = %s, status = %s WHERE id = %s AND call_id = %s",
            (subtotal, subtotal, new_status, order_id, call_id),
        )
    else:
        await conn.execute(
            "UPDATE orders SET subtotal_paise = %s, total_paise = %s WHERE id = %s AND call_id = %s",
            (subtotal, subtotal, order_id, call_id),
        )
    return await _fetch_order_snapshot(conn, order_id, call_id=call_id)


async def identify_retailer(ctx: ToolContext, phone_or_shop_name: str) -> dict[str, Any]:
    """Look up a returning retailer by phone number or shop name and bind to the current call session."""
    cleaned = phone_or_shop_name.strip()
    digits = re.sub(r"\D", "", cleaned)

    async with dashboard_scoped_transaction(ctx.pool) as conn:
        retailer = None
        if digits:
            tail = digits[-10:] if len(digits) >= 10 else digits
            retailer = await (
                await conn.execute(
                    "SELECT * FROM retailers WHERE regexp_replace(phone, '\\D', '', 'g') LIKE %s LIMIT 1",
                    (f"%{tail}",),
                )
            ).fetchone()
        if not retailer and cleaned:
            retailer = await (
                await conn.execute(
                    "SELECT * FROM retailers WHERE shop_name ILIKE %s LIMIT 1",
                    (f"%{cleaned}%",),
                )
            ).fetchone()

        if not retailer:
            return {
                "ok": True,
                "found": False,
                "message": "Retailer not found in directory; treat as a new or walk-in caller and proceed helpfully.",
            }

        last_order = await (
            await conn.execute(
                """
                SELECT o.id, o.total_paise, o.confirmed_at,
                       ARRAY_AGG(oi.product_label || ' x' || oi.quantity ORDER BY oi.id) AS items
                FROM orders o
                JOIN order_items oi ON oi.order_id = o.id
                WHERE o.retailer_id = %s AND o.status = 'confirmed' AND o.call_id <> %s
                GROUP BY o.id
                ORDER BY o.confirmed_at DESC LIMIT 1
                """,
                (retailer["id"], ctx.call_id),
            )
        ).fetchone()

    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        await conn.execute(
            "UPDATE call_sessions SET retailer_id = %s, caller_phone = %s WHERE id = %s",
            (retailer["id"], retailer["phone"], ctx.call_id),
        )
        await conn.execute(
            "UPDATE orders SET retailer_id = %s WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation')",
            (retailer["id"], ctx.call_id),
        )

    return {
        "ok": True,
        "found": True,
        "retailer": {
            "id": retailer["id"],
            "shop_name": retailer["shop_name"],
            "contact_name": retailer.get("contact_name") or "",
            "phone": retailer["phone"],
            "preferred_lang": retailer["preferred_lang"],
            "drug_license_no": retailer.get("drug_license_no") or "",
            "drug_license_status": retailer.get("drug_license_status") or "VERIFIED",
            "typical_items_note": retailer["typical_items_note"],
        },
        "last_confirmed_order": (
            {
                "order_id": last_order["id"],
                "total_inr": format_paise_inr(last_order["total_paise"]),
                "items": last_order["items"],
            }
            if last_order
            else None
        ),
    }


async def get_last_confirmed_order(ctx: ToolContext) -> dict[str, Any]:
    """Read-only lookup of the identified retailer's most recent confirmed order from past visits (never modifies current cart)."""
    async with dashboard_scoped_transaction(ctx.pool) as conn:
        retailer_id = ctx.retailer_id
        if retailer_id is None:
            session_row = await (
                await conn.execute("SELECT retailer_id FROM call_sessions WHERE id = %s", (ctx.call_id,))
            ).fetchone()
            retailer_id = session_row["retailer_id"] if session_row else None

        if retailer_id is None:
            return {
                "ok": True,
                "found": False,
                "message": "No identified retailer linked to this call yet; cannot load past orders.",
            }

        last_order = await (
            await conn.execute(
                """
                SELECT o.id, o.total_paise, o.confirmed_at
                FROM orders o
                WHERE o.retailer_id = %s AND o.status = 'confirmed' AND o.call_id <> %s
                ORDER BY o.confirmed_at DESC LIMIT 1
                """,
                (retailer_id, ctx.call_id),
            )
        ).fetchone()
        if not last_order:
            return {
                "ok": True,
                "found": False,
                "message": "This retailer has no previous confirmed orders.",
            }

        items = await (
            await conn.execute(
                """
                SELECT product_id, product_label, quantity, unit_price_paise
                FROM order_items
                WHERE order_id = %s
                ORDER BY id ASC
                """,
                (last_order["id"],),
            )
        ).fetchall()

    return {
        "ok": True,
        "found": True,
        "read_only": True,
        "order_id": last_order["id"],
        "confirmed_at": last_order["confirmed_at"].isoformat() if last_order["confirmed_at"] else None,
        "total_inr": format_paise_inr(last_order["total_paise"]),
        "items": [
            {
                "product_id": row["product_id"],
                "product_label": row["product_label"],
                "quantity": row["quantity"],
                "unit_price_inr": format_paise_inr(row["unit_price_paise"]),
            }
            for row in items
        ],
        "instruction": "Read-only past order history. Mention briefly if asked, and only add items via update_draft_item after explicit caller request.",
    }


async def list_categories(ctx: ToolContext) -> dict[str, Any]:
    """Return active wholesale product categories and SKU counts (no hallucination-prone price/SKU dumps)."""
    outage = await _check_outage_with_bounded_retry(ctx, "list_categories")
    if outage:
        return outage

    async with ctx.pool.connection() as conn:
        rows = await (
            await conn.execute(
                """
                SELECT category,
                       COUNT(*)::int AS sku_count,
                       SUM(CASE WHEN stock > 0 THEN 1 ELSE 0 END)::int AS in_stock_count
                FROM products
                WHERE is_active = TRUE
                GROUP BY category
                ORDER BY MIN(id)
                """
            )
        ).fetchall()

    cat_rows = [
        {
            "category": r["category"],
            "sku_count": int(r["sku_count"]),
            "in_stock_count": int(r["in_stock_count"]),
        }
        for r in rows
    ]
    return {
        "ok": True,
        "categories": [r["category"] for r in cat_rows],
        "category_counts": cat_rows,
        "note": (
            "Category names & counts only. Summarize categories briefly in 1 spoken sentence and ask which "
            "category/item they want. NEVER state prices or stock without calling search_catalogue first."
        ),
    }


_OVERVIEW_QUERY_TOKENS = {
    "wholesale",
    "all",
    "everything",
    "available",
    "category",
    "categories",
    "catalogue",
    "catalog",
    "products",
    "product",
    "items",
    "item",
    "list",
    "menu",
    "sab",
    "kya",
    "stock",
    "overview",
}


_CATEGORY_SYNONYMS = {
    "fever": "fever & pain",
    "pain": "fever & pain",
    "headache": "fever & pain",
    "paracetamol": "fever & pain",
    "pcm": "fever & pain",
    "fever & pain": "fever & pain",
    "fever pain": "fever & pain",
    "ors": "hydration & ors",
    "hydration": "hydration & ors",
    "rehydration": "hydration & ors",
    "electrolyte": "hydration & ors",
    "glucose": "hydration & ors",
    "energy": "hydration & ors",
    "hydration & ors": "hydration & ors",
    "antiseptic": "antiseptics & wound care",
    "antiseptics": "antiseptics & wound care",
    "wound": "antiseptics & wound care",
    "wound care": "antiseptics & wound care",
    "cream": "antiseptics & wound care",
    "bandage": "antiseptics & wound care",
    "cold": "cold, sprays & devices",
    "cough": "cold, sprays & devices",
    "spray": "cold, sprays & devices",
    "sprays": "cold, sprays & devices",
    "pain spray": "cold, sprays & devices",
    "device": "cold, sprays & devices",
    "devices": "cold, sprays & devices",
    "thermometer": "cold, sprays & devices",
    "syrup": "syrups & rx",
    "syrups": "syrups & rx",
    "rx": "syrups & rx",
    "prescription": "syrups & rx",
    "antibiotic": "syrups & rx",
    "schedule h": "syrups & rx",
    "schedule h1": "syrups & rx",
}


async def search_catalogue(ctx: ToolContext, query: str) -> dict[str, Any]:
    """Search active B2B Pharma SKUs or return real category overview on broad browse queries."""
    outage = await _check_outage_with_bounded_retry(ctx, "search_catalogue")
    if outage:
        return outage

    q = query.strip().lower()
    if not q:
        return {"ok": True, "query": query, "count": 0, "is_ambiguous": False, "matches": []}

    q_tokens = _tokenize(q)
    core_tokens = [t for t in q_tokens if t not in _PACKAGING_NOISE_TOKENS] or q_tokens
    non_overview_tokens = [
        t
        for t in core_tokens
        if t not in _OVERVIEW_QUERY_TOKENS and t not in {"mein", "me", "hai", "hain", "lo", "unna", "unnayi", "enti", "ke", "ka", "ki"}
    ]
    match_tokens = non_overview_tokens or core_tokens
    q_core = " ".join(match_tokens)
    synonym_cat = _CATEGORY_SYNONYMS.get(q_core)
    async with ctx.pool.connection() as conn:
        rows = await (
            await conn.execute(
                """
                SELECT id, name, brand, variant, unit, count_unit, category, aliases,
                       price_paise, mrp_paise, gst_pct, schedule_type, orderable_by_ai,
                       allow_substitution, units_per_box, batch_no, expiry_ym, stock
                FROM products
                WHERE is_active = TRUE
                ORDER BY id
                """
            )
        ).fetchall()

    is_pure_overview = bool(core_tokens) and set(core_tokens).issubset(_OVERVIEW_QUERY_TOKENS)
    scored: list[tuple[int, dict[str, Any]]] = []
    if not is_pure_overview:
        for row in rows:
            name_l = row["name"].lower()
            brand_l = row["brand"].lower()
            variant_l = row["variant"].lower()
            unit_l = row["unit"].lower()
            cat_l = row["category"].lower()
            aliases_l = [a.lower() for a in (row["aliases"] or [])]
            full_text = f"{name_l} {brand_l} {variant_l} {unit_l} {cat_l} {' '.join(aliases_l)}"

            score = 0
            if q == name_l or q_core == name_l or q in aliases_l or q_core in aliases_l:
                score += 120
            # Multi-word alias hit (e.g., "oral suspension", "paracetamol syrup") outranks single-token category synonyms
            if any(len(a.split()) >= 2 and (a in q or a in q_core) for a in aliases_l):
                score += 160
            cat_syn_weight = 140 if len(match_tokens) <= 2 else 60
            if q_core == cat_l or cat_l in match_tokens or synonym_cat == cat_l or any(_CATEGORY_SYNONYMS.get(t) == cat_l for t in match_tokens):
                score += cat_syn_weight
            if q_core in f"{name_l} {unit_l}":
                score += 80
            elif q_core in variant_l:
                # Slight preference for variant text match without dropping sister SKUs
                score += 20
            if q in full_text or q_core in full_text:
                score += 50
            if brand_l in match_tokens:
                score += 90
            if unit_l in q_tokens or unit_l in q.replace(" ", ""):
                score += 120

            matched_tokens = sum(1 for tok in match_tokens if tok in full_text)
            if match_tokens and matched_tokens == len(match_tokens):
                score += 80 + matched_tokens * 35
            elif matched_tokens > 0:
                score += matched_tokens * 40

            if score > 0:
                scored.append((score, row))

    if is_pure_overview or (not scored and any(tok in _OVERVIEW_QUERY_TOKENS for tok in core_tokens)):
        cat_overview = await list_categories(ctx)
        if not cat_overview.get("ok"):
            return cat_overview
        cat_names = cat_overview["categories"]
        return {
            "ok": True,
            "query": query,
            "is_overview": True,
            "is_ambiguous": False,
            "categories": cat_names,
            "category_counts": cat_overview["category_counts"],
            "count": len(cat_names),
            "matches": [],
            "message": (
                "Overview returns categories only (no product prices or SKU list). "
                "Summarize ONLY these categories in 1 crisp spoken sentence and ask which category or item they want; "
                "NEVER guess prices or read out all SKUs."
            ),
        }

    scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    if not scored:
        await _record_event(
            ctx.pool,
            ctx.call_id,
            "missed_demand",
            {"query": query.strip()},
            severity="info",
            trace_id=ctx.trace_id,
        )
        return {
            "ok": True,
            "query": query,
            "count": 0,
            "is_ambiguous": False,
            "matches": [],
            "message": "No matching SKU found in the active pharma catalogue (logged under Missed Demand).",
        }

    top_score = scored[0][0]
    filtered = [row for score, row in scored if score >= max(45, top_score - 35)][:8]
    matches = []
    for r in filtered:
        orderable = bool(r.get("orderable_by_ai", True)) and r.get("schedule_type") not in ("SCHEDULE_H", "SCHEDULE_H1")
        item: dict[str, Any] = {
            "product_id": r["id"],
            "label": _product_label(r),
            "name": r["name"],
            "brand": r["brand"],
            "variant": r["variant"],
            "unit": r["unit"],
            "count_unit": _count_unit_for_product(r),
            "category": r["category"],
            "schedule_type": r.get("schedule_type") or "OTC",
            "orderable_by_ai": orderable,
            "allow_substitution": bool(r.get("allow_substitution", True)),
            "units_per_box": int(r.get("units_per_box") or 1),
            "batch_no": r.get("batch_no"),
            "expiry_ym": r.get("expiry_ym"),
            "stock": r["stock"],
            "in_stock": r["stock"] > 0,
        }
        if orderable:
            item["price_paise"] = r["price_paise"]
            item["price_inr"] = format_paise_inr(r["price_paise"])
            item["mrp_paise"] = r.get("mrp_paise")
            item["mrp_inr"] = format_paise_inr(r["mrp_paise"]) if r.get("mrp_paise") is not None else None
            item["gst_pct"] = float(r.get("gst_pct") or 5.0)
        else:
            item["price_paise"] = None
            item["price_inr"] = None
            item["mrp_inr"] = None
            item["restricted_note"] = (
                f"Prescription-only ({r.get('schedule_type')}). Never add, substitute (Rule 65(11-A)), or quote price; "
                "immediately escalate to Pharmacist Queue via request_human_handoff."
            )
        matches.append(item)

    return {
        "ok": True,
        "query": query,
        "count": len(matches),
        "is_ambiguous": len(matches) > 1,
        "matches": matches,
    }


async def find_alternatives(
    ctx: ToolContext,
    category: str | None = None,
    product_id: int | None = None,
) -> dict[str, Any]:
    """Find in-stock OTC/Schedule K substitutes; enforces Rule 65(11-A) prohibition on Schedule H/H1 substitution."""
    outage = await _check_outage_with_bounded_retry(ctx, "find_alternatives")
    if outage:
        return outage

    async with ctx.pool.connection() as conn:
        resolved_category = category
        exclude_id = product_id or -1
        if product_id is not None:
            prod = await (
                await conn.execute(
                    "SELECT name, category, schedule_type, allow_substitution FROM products WHERE id = %s",
                    (product_id,),
                )
            ).fetchone()
            if prod and not prod.get("allow_substitution", True):
                return {
                    "ok": False,
                    "error": "SUBSTITUTION_PROHIBITED_RULE_65_11A",
                    "schedule_type": prod.get("schedule_type") or "SCHEDULE_H",
                    "alternatives": [],
                    "message": (
                        f"Substitution prohibited under Rule 65(11-A) for {prod['name']} ({prod.get('schedule_type')}) — "
                        "even for the same molecule. Explain plainly on phone speech (without reciting rule numbers) that it cannot be substituted and escalate via request_human_handoff."
                    ),
                }
            if prod and not resolved_category:
                resolved_category = prod["category"]

        if not resolved_category:
            return {"ok": True, "alternatives": [], "message": "Specify a category or product_id to find substitutes."}

        if "syrups & rx" in resolved_category.lower() or resolved_category.strip().lower() in ("rx", "schedule h", "schedule h1"):
            return {
                "ok": False,
                "error": "SUBSTITUTION_PROHIBITED_RULE_65_11A",
                "schedule_type": "SCHEDULE_H",
                "alternatives": [],
                "message": "Substitution prohibited under Rule 65(11-A) for scheduled Rx items. Explain plainly (without reciting rule numbers) and escalate via request_human_handoff.",
            }

        rows = await (
            await conn.execute(
                """
                SELECT id, name, brand, variant, unit, count_unit, category, price_paise, mrp_paise,
                       schedule_type, units_per_box, batch_no, expiry_ym, stock
                FROM products
                WHERE is_active = TRUE
                  AND orderable_by_ai = TRUE
                  AND allow_substitution = TRUE
                  AND stock > 0
                  AND category ILIKE %s
                  AND id != %s
                ORDER BY price_paise ASC, id ASC
                LIMIT 6
                """,
                (f"%{resolved_category.strip()}%", exclude_id),
            )
        ).fetchall()

    return {
        "ok": True,
        "category": resolved_category,
        "alternatives": [
            {
                "product_id": r["id"],
                "label": _product_label(r),
                "unit": r["unit"],
                "count_unit": _count_unit_for_product(r),
                "price_paise": r["price_paise"],
                "price_inr": format_paise_inr(r["price_paise"]),
                "schedule_type": r.get("schedule_type") or "OTC",
                "units_per_box": int(r.get("units_per_box") or 1),
                "batch_no": r.get("batch_no"),
                "expiry_ym": r.get("expiry_ym"),
                "stock": r["stock"],
            }
            for r in rows
        ],
    }


async def get_current_draft(ctx: ToolContext) -> dict[str, Any]:
    """Return the active draft order items, authoritative unit prices, running total, and status."""
    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        order = await (
            await conn.execute(
                """
                SELECT * FROM orders
                WHERE call_id = %s
                  AND (%s::bigint IS NULL OR id = %s)
                  AND status IN ('draft', 'awaiting_confirmation', 'human_review', 'confirmed')
                ORDER BY id DESC LIMIT 1
                """,
                (ctx.call_id, ctx.order_id, ctx.order_id),
            )
        ).fetchone()
        if not order:
            return {
                "ok": True,
                "order_id": None,
                "status": "draft",
                "items": [],
                "subtotal_paise": 0,
                "total_paise": 0,
                "total_inr": "₹0",
            }
        snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=ctx.call_id)
        return {"ok": True, **snapshot}


async def update_draft_item(
    ctx: ToolContext,
    product_id: int,
    quantity: int,
    confirm_clear_all: bool = False,
) -> dict[str, Any]:
    """Set exact quantity for a product in the active draft (quantity=0 removes it; call-scoped via RLS + composite FK)."""
    outage = await _check_outage_with_bounded_retry(ctx, "update_draft_item")
    if outage:
        return outage

    if quantity < 0:
        return {"ok": False, "error": "invalid_quantity", "message": "Quantity must be 0 or greater."}

    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        latest = await (
            await conn.execute(
                """
                SELECT id, status FROM orders
                WHERE call_id = %s AND (%s::bigint IS NULL OR id = %s)
                ORDER BY id DESC LIMIT 1
                FOR UPDATE
                """,
                (ctx.call_id, ctx.order_id, ctx.order_id),
            )
        ).fetchone()
        if latest and latest["status"] == "confirmed":
            return {
                "ok": False,
                "error": "ORDER_ALREADY_CONFIRMED",
                "order_id": latest["id"],
                "message": "Order is already confirmed and locked.",
            }

        order = await _get_or_create_active_draft(
            conn,
            ctx.call_id,
            expected_order_id=ctx.order_id,
            default_retailer_id=ctx.retailer_id,
        )
        if quantity == 0:
            existing_items = await (
                await conn.execute(
                    "SELECT product_id, product_label FROM order_items WHERE order_id = %s AND call_id = %s ORDER BY id ASC",
                    (order["id"], ctx.call_id),
                )
            ).fetchall()
            target_present = any(it["product_id"] == product_id for it in existing_items)
            if target_present:
                if len(existing_items) >= 2 and not confirm_clear_all:
                    await conn.execute(
                        """
                        INSERT INTO call_events (call_id, trace_id, event_type, severity, payload_json)
                        VALUES (%s, %s, 'draft_item_removed', 'info', %s)
                        """,
                        (
                            ctx.call_id,
                            ctx.trace_id,
                            Jsonb({"order_id": order["id"], "product_id": product_id}),
                        ),
                    )
                elif len(existing_items) == 1 and not confirm_clear_all:
                    prior_removed = await (
                        await conn.execute(
                            """
                            SELECT 1 FROM call_events
                            WHERE call_id = %s
                              AND event_type = 'draft_item_removed'
                              AND (payload_json->>'order_id')::int = %s
                            LIMIT 1
                            """,
                            (ctx.call_id, order["id"]),
                        )
                    ).fetchone()
                    if prior_removed:
                        return {
                            "ok": False,
                            "error": "CONFIRM_CLEAR_ALL_REQUIRED",
                            "message": (
                                "Removing this last item sequentially would empty your entire multi-item cart. "
                                "Ask the caller to explicitly confirm emptying the full order before setting confirm_clear_all=true."
                            ),
                        }
                elif confirm_clear_all and len(existing_items) <= 1:
                    await conn.execute(
                        """
                        DELETE FROM call_events
                        WHERE call_id = %s
                          AND event_type = 'draft_item_removed'
                          AND (payload_json->>'order_id')::int = %s
                        """,
                        (ctx.call_id, order["id"]),
                    )
            await conn.execute(
                "DELETE FROM order_items WHERE order_id = %s AND call_id = %s AND product_id = %s",
                (order["id"], ctx.call_id, product_id),
            )
            snapshot = await _recompute_order_totals(
                conn,
                order["id"],
                call_id=ctx.call_id,
                new_status="draft",
                bump_version=True,
            )
            return {"ok": True, "action": "removed", "draft": snapshot}

        product = await (
            await conn.execute(
                """
                SELECT id, name, variant, unit, count_unit, category, price_paise, mrp_paise, gst_pct,
                       schedule_type, orderable_by_ai, allow_substitution, units_per_box, batch_no, expiry_ym,
                       stock, is_active
                FROM products WHERE id = %s
                """,
                (product_id,),
            )
        ).fetchone()
        if not product or not product["is_active"]:
            return {"ok": False, "error": "product_not_found", "message": f"Product ID {product_id} is unavailable."}

        schedule_type = product.get("schedule_type") or "OTC"
        if not product.get("orderable_by_ai", True) or schedule_type in ("SCHEDULE_H", "SCHEDULE_H1"):
            return {
                "ok": False,
                "error": "PRESCRIPTION_ONLY_HANDOFF_REQUIRED",
                "product_id": product_id,
                "label": _product_label(product),
                "schedule_type": schedule_type,
                "allow_substitution": bool(product.get("allow_substitution", False)),
                "message": (
                    f"{product['name']} is {schedule_type} prescription-only — it was NOT added to the cart/draft and cannot be substituted. "
                    "Immediately call request_human_handoff and explain concisely in plain everyday speech (never recite rule numbers) why it cannot be added."
                ),
            }

        if schedule_type == "LICENCED_SYRUP":
            eff_retailer_id = order.get("retailer_id") or ctx.retailer_id
            lic_row = None
            if eff_retailer_id is not None:
                lic_row = await (
                    await conn.execute(
                        "SELECT shop_name, drug_license_no, drug_license_status FROM retailers WHERE id = %s",
                        (eff_retailer_id,),
                    )
                ).fetchone()
            lic_status = (lic_row or {}).get("drug_license_status") or "PENDING"
            if lic_status != "VERIFIED":
                return {
                    "ok": False,
                    "error": "DRUG_LICENSE_REQUIRED",
                    "rule": "G.S.R. 477(E)",
                    "effective_date": "2026-06-15",
                    "product_id": product_id,
                    "label": _product_label(product),
                    "drug_license_status": lic_status,
                    "drug_license_no": (lic_row or {}).get("drug_license_no") or "",
                    "message": (
                        f"Oral syrups require an active VERIFIED Form 20B/21B drug license; this chemist's license status is {lic_status}. "
                        "Explain simply in everyday speech (never quote notification numbers aloud) and offer Pharmacist verification via request_human_handoff."
                    ),
                }

        count_unit = _count_unit_for_product(product)
        if product["stock"] <= 0:
            return {
                "ok": False,
                "error": "out_of_stock",
                "product_id": product_id,
                "label": _product_label(product),
                "unit": count_unit,
                "pack_size": product["unit"],
                "available_stock": 0,
                "message": f"{_product_label(product)} is out of stock (0 {count_unit}s available). Offer an in-stock substitute via find_alternatives.",
            }

        if quantity > product["stock"]:
            return {
                "ok": False,
                "error": "insufficient_stock",
                "product_id": product_id,
                "label": _product_label(product),
                "unit": count_unit,
                "pack_size": product["unit"],
                "requested_qty": quantity,
                "available_stock": product["stock"],
                "message": (
                    f"Requested {quantity} {count_unit}(s) of {_product_label(product)}, but only {product['stock']} {count_unit}(s) are in stock. "
                    "Explain this exact stock cap first and ask whether they want the available quantity or an alternative—never substitute silently."
                ),
            }

        label = _product_label(product)
        await conn.execute(
            """
            INSERT INTO order_items (order_id, call_id, product_id, product_label, quantity, unit_price_paise)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (order_id, product_id)
            DO UPDATE SET
                call_id = EXCLUDED.call_id,
                product_label = EXCLUDED.product_label,
                quantity = EXCLUDED.quantity,
                unit_price_paise = EXCLUDED.unit_price_paise
            """,
            (order["id"], ctx.call_id, product_id, label, quantity, product["price_paise"]),
        )
        snapshot = await _recompute_order_totals(
            conn,
            order["id"],
            call_id=ctx.call_id,
            new_status="draft",
            bump_version=True,
        )
        return {
            "ok": True,
            "action": "upserted",
            "item_added": {
                "product_id": product_id,
                "unit": product["unit"],
                "count_unit": count_unit,
                "units_per_box": int(product.get("units_per_box") or 1),
                "schedule_type": schedule_type,
                "batch_no": product.get("batch_no"),
                "expiry_ym": product.get("expiry_ym"),
            },
            "draft": snapshot,
        }


async def prepare_order_readback(ctx: ToolContext, delivery_note: str = "") -> dict[str, Any]:
    """Transition draft order to awaiting_confirmation and return authoritative itemized readback summary."""
    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        latest = await (
            await conn.execute(
                """
                SELECT id, status FROM orders
                WHERE call_id = %s AND (%s::bigint IS NULL OR id = %s)
                ORDER BY id DESC LIMIT 1
                FOR UPDATE
                """,
                (ctx.call_id, ctx.order_id, ctx.order_id),
            )
        ).fetchone()
        if latest and latest["status"] == "confirmed":
            return {
                "ok": False,
                "error": "ORDER_ALREADY_CONFIRMED",
                "order_id": latest["id"],
                "message": "Order is already confirmed; do not call prepare_order_readback again.",
            }
        if latest and latest["status"] == "human_review":
            snapshot = await _fetch_order_snapshot(conn, latest["id"], call_id=ctx.call_id)
            return {
                "ok": False,
                "error": "ORDER_IN_HUMAN_REVIEW",
                "order_id": latest["id"],
                "draft": snapshot,
                "message": (
                    "Order is in human_review awaiting shopkeeper approval. "
                    "Do NOT ask for confirmation or promise to confirm/send a receipt; tell the caller the shopkeeper handles finalizing it."
                ),
            }

        order = await (
            await conn.execute(
                """
                SELECT * FROM orders
                WHERE call_id = %s
                  AND (%s::bigint IS NULL OR id = %s)
                  AND status IN ('draft', 'awaiting_confirmation')
                ORDER BY id DESC LIMIT 1
                """,
                (ctx.call_id, ctx.order_id, ctx.order_id),
            )
        ).fetchone()
        if not order:
            return {"ok": False, "error": "empty_draft", "message": "No active draft order exists yet."}

        if delivery_note.strip():
            await conn.execute(
                "UPDATE orders SET delivery_note = %s WHERE id = %s AND call_id = %s",
                (delivery_note.strip(), order["id"], ctx.call_id),
            )

        snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=ctx.call_id)
        if not snapshot["items"]:
            return {"ok": False, "error": "empty_draft", "message": "Add at least one item before readback."}

        updated = await _recompute_order_totals(
            conn,
            order["id"],
            call_id=ctx.call_id,
            new_status="awaiting_confirmation",
        )
        return {
            "ok": True,
            "ready_for_confirmation": True,
            "draft": updated,
            "instruction": (
                "Read back each item, quantity, count_unit (never say kilo for packet items), unit price, "
                "and the authoritative total INR to the caller, then ask for explicit verbal confirmation."
            ),
        }


async def confirm_order(
    ctx: ToolContext,
    explicit_customer_confirmed: bool,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Atomically lock product rows (SELECT ... FOR UPDATE), verify readback_version, decrement stock, and confirm order."""
    outage = await _check_outage_with_bounded_retry(ctx, "confirm_order")
    if outage:
        return outage

    if not explicit_customer_confirmed:
        return {
            "ok": False,
            "error": "confirmation_required",
            "message": "Order cannot be confirmed without explicit verbal confirmation from the caller.",
        }

    explicit_key: str | None = None
    if idempotency_key is not None:
        cleaned = idempotency_key.strip()
        if not cleaned or cleaned.startswith("call-12345"):
            return {
                "ok": False,
                "error": "invalid_idempotency_key",
                "message": "Placeholder or empty idempotency_key rejected; server generates call-scoped keys automatically.",
            }
        explicit_key = cleaned

    if explicit_key is not None:
        async with dashboard_scoped_transaction(ctx.pool) as conn:
            existing_cross = await (
                await conn.execute(
                    "SELECT id, call_id FROM orders WHERE idempotency_key = %s",
                    (explicit_key,),
                )
            ).fetchone()
            if existing_cross and existing_cross["call_id"] != ctx.call_id:
                return {
                    "ok": False,
                    "error": "idempotency_key_conflict",
                    "message": "Idempotency key belongs to a different call session and cannot confirm this order.",
                }

    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        if explicit_key is not None:
            existing = await (
                await conn.execute(
                    "SELECT id, call_id FROM orders WHERE idempotency_key = %s AND call_id = %s",
                    (explicit_key, ctx.call_id),
                )
            ).fetchone()
            if existing:
                snapshot = await _fetch_order_snapshot(conn, existing["id"], call_id=ctx.call_id)
                return {"ok": True, "idempotent_replay": True, "idempotency_key": explicit_key, **snapshot}

        order = await (
            await conn.execute(
                """
                SELECT * FROM orders
                WHERE call_id = %s
                  AND (%s::bigint IS NULL OR id = %s)
                  AND status IN ('draft', 'awaiting_confirmation', 'human_review', 'confirmed')
                ORDER BY id DESC LIMIT 1
                FOR UPDATE
                """,
                (ctx.call_id, ctx.order_id, ctx.order_id),
            )
        ).fetchone()

        if not order:
            return {"ok": False, "error": "no_active_order", "message": "No active order found to confirm."}
        if order["status"] == "confirmed":
            snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=ctx.call_id)
            return {
                "ok": True,
                "idempotent_replay": True,
                "idempotency_key": order.get("idempotency_key"),
                **snapshot,
            }
        if order["status"] == "human_review":
            return {
                "ok": False,
                "error": "order_in_human_review",
                "message": "Order is under human review and cannot be auto-confirmed.",
            }
        draft_ver = order.get("draft_version") or 1
        readback_ver = order.get("readback_version")
        if order["status"] != "awaiting_confirmation" or readback_ver != draft_ver:
            current_snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=ctx.call_id)
            return {
                "ok": False,
                "error": "readback_required",
                "draft": current_snapshot,
                "message": (
                    "Draft items or quantities changed since last readback (readback_version mismatch). "
                    "Call prepare_order_readback and confirm the exact items and INR total before confirming."
                ),
            }

        key = explicit_key or f"{ctx.call_id}:{order['id']}:v{draft_ver}"
        existing_server = await (
            await conn.execute("SELECT id FROM orders WHERE idempotency_key = %s AND call_id = %s", (key, ctx.call_id))
        ).fetchone()
        if existing_server:
            snapshot = await _fetch_order_snapshot(conn, existing_server["id"], call_id=ctx.call_id)
            return {"ok": True, "idempotent_replay": True, "idempotency_key": key, **snapshot}

        items = await (
            await conn.execute(
                "SELECT * FROM order_items WHERE order_id = %s AND call_id = %s ORDER BY product_id ASC FOR UPDATE",
                (order["id"], ctx.call_id),
            )
        ).fetchall()
        if not items:
            return {"ok": False, "error": "empty_order", "message": "Cannot confirm an empty order."}

        product_ids = [item["product_id"] for item in items]
        locked_products = await (
            await conn.execute(
                """
                SELECT id, name, variant, unit, price_paise, stock, is_active
                FROM products
                WHERE id = ANY(%s)
                ORDER BY id ASC
                FOR UPDATE
                """,
                (product_ids,),
            )
        ).fetchall()
        product_map = {p["id"]: p for p in locked_products}

        conflicts = []
        for item in items:
            prod = product_map.get(item["product_id"])
            if not prod or not prod["is_active"]:
                conflicts.append(
                    {"product_id": item["product_id"], "label": item["product_label"], "reason": "inactive"}
                )
            elif prod["stock"] < item["quantity"]:
                conflicts.append(
                    {
                        "product_id": item["product_id"],
                        "label": _product_label(prod),
                        "requested": item["quantity"],
                        "available_stock": prod["stock"],
                        "reason": "insufficient_stock",
                    }
                )

        if conflicts:
            return {
                "ok": False,
                "error": "insufficient_stock",
                "conflicts": conflicts,
                "message": "Stock changed before confirmation. Explain the stock shortfall and adjust the draft.",
            }

        subtotal_paise = 0
        for item in items:
            prod = product_map[item["product_id"]]
            auth_price = prod["price_paise"]
            subtotal_paise += auth_price * item["quantity"]
            await conn.execute(
                "UPDATE order_items SET unit_price_paise = %s WHERE id = %s AND call_id = %s",
                (auth_price, item["id"], ctx.call_id),
            )
            await conn.execute(
                "UPDATE products SET stock = stock - %s WHERE id = %s",
                (item["quantity"], prod["id"]),
            )

        await conn.execute(
            """
            UPDATE orders
            SET status = 'confirmed',
                subtotal_paise = %s,
                total_paise = %s,
                idempotency_key = %s,
                confirmed_at = NOW()
            WHERE id = %s AND call_id = %s
            """,
            (subtotal_paise, subtotal_paise, key, order["id"], ctx.call_id),
        )

        snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=ctx.call_id)

    await _record_event(
        ctx.pool,
        ctx.call_id,
        "order_confirmed",
        {"order_id": snapshot["order_id"], "total_paise": snapshot["total_paise"], "idempotency_key": key},
        severity="info",
        trace_id=ctx.trace_id,
    )
    return {
        "ok": True,
        "idempotent_replay": False,
        "idempotency_key": key,
        "terminal": True,
        "terminal_instruction": (
            "Order is CONFIRMED in DB. Speak ONLY the committed items and total_inr shown here and stop calling draft/readback tools."
        ),
        **snapshot,
    }


async def request_human_handoff(ctx: ToolContext, reason: str, summary: str) -> dict[str, Any]:
    """Escalate call to human review with a structured brief; appends repeated escalations without overwriting prior briefs."""
    clean_reason = reason.strip() or "unresolved_issue"
    clean_summary = summary.strip() or clean_reason

    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        session = await (
            await conn.execute(
                """
                SELECT cs.id, cs.caller_phone, cs.language, cs.handoff_reason, cs.handoff_summary_json,
                       r.shop_name, r.contact_name, r.phone AS retailer_phone,
                       r.drug_license_no, r.drug_license_status
                FROM call_sessions cs
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                WHERE cs.id = %s
                FOR UPDATE OF cs
                """,
                (ctx.call_id,),
            )
        ).fetchone()

        order = await (
            await conn.execute(
                """
                SELECT id FROM orders
                WHERE call_id = %s
                  AND (%s::bigint IS NULL OR id = %s)
                  AND status IN ('draft', 'awaiting_confirmation', 'human_review')
                ORDER BY id DESC LIMIT 1
                """,
                (ctx.call_id, ctx.order_id, ctx.order_id),
            )
        ).fetchone()

        draft_snapshot = None
        if order:
            await conn.execute(
                "UPDATE orders SET status = 'human_review' WHERE id = %s AND call_id = %s",
                (order["id"], ctx.call_id),
            )
            draft_snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=ctx.call_id)

        prev_brief = (session or {}).get("handoff_summary_json") or {}
        escalations: list[dict[str, str]] = []
        if isinstance(prev_brief, dict) and prev_brief:
            existing_list = prev_brief.get("escalations")
            if isinstance(existing_list, list) and existing_list:
                escalations.extend(existing_list)
            elif prev_brief.get("reason") or prev_brief.get("summary"):
                escalations.append(
                    {
                        "reason": str(prev_brief.get("reason") or (session or {}).get("handoff_reason") or "escalated"),
                        "summary": str(prev_brief.get("summary") or ""),
                    }
                )

        new_entry = {"reason": clean_reason, "summary": clean_summary}
        if not any(e.get("reason") == clean_reason and e.get("summary") == clean_summary for e in escalations):
            escalations.append(new_entry)

        merged_reasons = "; ".join(dict.fromkeys(e["reason"] for e in escalations if e.get("reason")))
        merged_summary = " | ".join(e["summary"] for e in escalations if e.get("summary"))

        brief = {
            "reason": merged_reasons or clean_reason,
            "summary": merged_summary or clean_summary,
            "escalations": escalations,
            "retailer_shop": (session or {}).get("shop_name") or "Walk-in Chemist",
            "contact_name": (session or {}).get("contact_name") or "",
            "drug_license_no": (session or {}).get("drug_license_no") or "",
            "drug_license_status": (session or {}).get("drug_license_status") or "",
            "caller_phone": (session or {}).get("retailer_phone") or (session or {}).get("caller_phone") or "Unknown",
            "language": (session or {}).get("language") or "unknown",
            "draft_order_id": draft_snapshot["order_id"] if draft_snapshot else (prev_brief.get("draft_order_id") if isinstance(prev_brief, dict) else None),
            "draft_total_inr": draft_snapshot["total_inr"] if draft_snapshot else (prev_brief.get("draft_total_inr") if isinstance(prev_brief, dict) else "₹0"),
            "draft_items": draft_snapshot["items"] if draft_snapshot else (prev_brief.get("draft_items") if isinstance(prev_brief, dict) else []),
        }

        await conn.execute(
            """
            UPDATE call_sessions
            SET status = 'handoff_requested',
                handoff_reason = %s,
                handoff_summary_json = %s
            WHERE id = %s
            """,
            (merged_reasons or clean_reason, Jsonb(brief), ctx.call_id),
        )

    await _record_event(
        ctx.pool,
        ctx.call_id,
        "human_handoff_requested",
        brief,
        severity="warning",
        trace_id=ctx.trace_id,
    )
    return {
        "ok": True,
        "handoff_status": "handoff_requested",
        "connected": False,
        "order_status": "human_review" if draft_snapshot else None,
        "brief": brief,
        "message": (
            "Escalation brief has been placed in the Pharmacist Review Queue. "
            "Do NOT claim a human pharmacist is connected yet—tell the caller you are connecting the pharmacist now and to hold."
        ),
    }


async def save_callback_request(
    ctx: ToolContext,
    preferred_time: str,
    reason: str,
) -> dict[str, Any]:
    """Save a callback request linked to the call session (deduplicating pending retries on the same reason)."""
    clean_time = preferred_time.strip() or "As soon as available"
    clean_reason = reason.strip() or "Follow-up requested"

    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        existing_cb = await (
            await conn.execute(
                """
                SELECT id, preferred_time, reason, status, created_at
                FROM callback_requests
                WHERE call_id = %s
                  AND LOWER(TRIM(reason)) = LOWER(TRIM(%s))
                  AND status = 'pending'
                ORDER BY id DESC
                LIMIT 1
                """,
                (ctx.call_id, clean_reason),
            )
        ).fetchone()

        await conn.execute(
            "UPDATE orders SET status = 'abandoned' WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation')",
            (ctx.call_id,),
        )
        await conn.execute(
            "UPDATE call_sessions SET status = 'callback_scheduled' WHERE id = %s",
            (ctx.call_id,),
        )

        if existing_cb:
            return {
                "ok": True,
                "deduplicated": True,
                "callback_id": existing_cb["id"],
                "preferred_time": existing_cb["preferred_time"],
                "reason": existing_cb["reason"],
                "status": existing_cb["status"],
            }

        session = await (
            await conn.execute("SELECT retailer_id FROM call_sessions WHERE id = %s", (ctx.call_id,))
        ).fetchone()
        order = await (
            await conn.execute(
                "SELECT id FROM orders WHERE call_id = %s ORDER BY id DESC LIMIT 1",
                (ctx.call_id,),
            )
        ).fetchone()
        cb = await (
            await conn.execute(
                """
                INSERT INTO callback_requests (call_id, retailer_id, order_id, preferred_time, reason, status)
                VALUES (%s, %s, %s, %s, %s, 'pending')
                RETURNING id, preferred_time, reason, status, created_at
                """,
                (
                    ctx.call_id,
                    (session or {}).get("retailer_id"),
                    order["id"] if order else None,
                    clean_time,
                    clean_reason,
                ),
            )
        ).fetchone()

    await _record_event(
        ctx.pool,
        ctx.call_id,
        "callback_saved",
        {"callback_id": cb["id"], "preferred_time": cb["preferred_time"], "reason": cb["reason"]},
        severity="info",
        trace_id=ctx.trace_id,
    )
    return {
        "ok": True,
        "deduplicated": False,
        "callback_id": cb["id"],
        "preferred_time": cb["preferred_time"],
        "reason": cb["reason"],
        "status": cb["status"],
    }


async def end_call_tool(ctx: ToolContext, reason: str = "Caller finished") -> dict[str, Any]:
    """Mark the call session completed and close any unconfirmed drafts as abandoned."""
    async with call_scoped_transaction(ctx.pool, ctx.call_id) as conn:
        await conn.execute(
            "UPDATE orders SET status = 'abandoned' WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation')",
            (ctx.call_id,),
        )
        await conn.execute(
            """
            UPDATE call_sessions
            SET status = 'completed',
                ended_at = COALESCE(ended_at, NOW())
            WHERE id = %s AND status IN ('active', 'in_progress', 'ringing')
            """,
            (ctx.call_id,),
        )
    await _record_event(
        ctx.pool,
        ctx.call_id,
        "call_ended_by_agent",
        {"reason": reason.strip() or "Caller finished"},
        severity="info",
        trace_id=ctx.trace_id,
    )
    return {
        "ok": True,
        "status": "completed",
        "reason": reason.strip() or "Caller finished",
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "identify_retailer",
            "description": "Look up a returning retailer (Telugu te-IN, Hindi hi-IN, or English en-IN profile) by phone number or shop name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "phone_or_shop_name": {
                        "type": "string",
                        "description": "Caller phone number or retail shop name.",
                    }
                },
                "required": ["phone_or_shop_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_last_confirmed_order",
            "description": "Read-only lookup of the returning retailer's last confirmed past order (never adds items into the active call cart automatically).",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_categories",
            "description": "List available wholesale product categories and active SKU counts when caller asks generally what products/categories exist.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_catalogue",
            "description": "Search active B2B Pharma SKUs by medicine name, molecule, brand, category, or Hindi/Telugu alias.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Include brand/molecule/strength when known (e.g., 'Dolo 650', 'Electral 21.8g', 'Dettol 125ml', 'paracetamol', 'ors').",
                    }
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_alternatives",
            "description": "Find in-stock OTC/Schedule K substitutes in the same category when stock is 0 or short (blocked on Schedule H/H1 under Rule 65(11-A)).",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Category name such as 'Fever & Pain' or 'Antiseptics & Wound Care'."},
                    "product_id": {"type": "integer", "description": "Optional unavailable product ID to exclude and infer category from."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_current_draft",
            "description": "Inspect the current active draft order items, authoritative unit prices, running total, and status.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_draft_item",
            "description": "Add a product or replace its exact quantity in the active draft order. Use quantity=0 to remove a single item.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "integer", "description": "Exact product_id from search_catalogue or find_alternatives."},
                    "quantity": {"type": "integer", "description": "Exact final quantity desired (0 removes the item)."},
                    "confirm_clear_all": {
                        "type": "boolean",
                        "description": "Set true ONLY if the caller explicitly confirmed clearing multiple items or emptying the entire cart.",
                    },
                },
                "required": ["product_id", "quantity"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_order_readback",
            "description": "Set the draft to awaiting_confirmation and get the authoritative itemized readback and INR total.",
            "parameters": {
                "type": "object",
                "properties": {
                    "delivery_note": {"type": "string", "description": "Optional delivery instructions from the caller."}
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "confirm_order",
            "description": "Atomically confirm the readback-verified order and decrement stock ONLY after explicit verbal customer confirmation. Idempotency key is generated server-side.",
            "parameters": {
                "type": "object",
                "properties": {
                    "explicit_customer_confirmed": {
                        "type": "boolean",
                        "description": "Must be true ONLY if the caller explicitly confirmed the readback order.",
                    },
                },
                "required": ["explicit_customer_confirmed"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_human_handoff",
            "description": "Escalate the call to the Pharmacist Review Queue with a structured compliance brief and move draft to human_review.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Short reason code/label (e.g., 'rx_schedule_h_handoff', 'drug_license_verification', 'customer_requested_pharmacist', 'price_dispute', 'dosage_advice_requested', 'repeated_stt_failure').",
                    },
                    "summary": {
                        "type": "string",
                        "description": "Concise escalation brief summarizing the medicine/compliance reason, chemist Form 20B/21B status, and requested quantities.",
                    },
                },
                "required": ["reason", "summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_callback_request",
            "description": "Save a callback request with preferred time and reason when the shopkeeper is unanswered or caller wants a callback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "preferred_time": {"type": "string", "description": "Requested callback time (e.g., 'in 30 minutes', '5 PM today')."},
                    "reason": {"type": "string", "description": "Short reason for the callback."},
                },
                "required": ["preferred_time", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "end_call",
            "description": "Hang up / disconnect the active call cleanly ONLY when the caller asks to cut/end the call or says goodbye after finishing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "Short reason (e.g., 'order_confirmed_goodbye', 'caller_requested_hangup')."}
                },
            },
        },
    },
]


async def dispatch_tool(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute one named tool safely with typed arguments."""
    if name == "identify_retailer":
        return await identify_retailer(ctx, str(arguments.get("phone_or_shop_name", "")))
    if name == "get_last_confirmed_order":
        return await get_last_confirmed_order(ctx)
    if name == "list_categories":
        return await list_categories(ctx)
    if name == "search_catalogue":
        return await search_catalogue(ctx, str(arguments.get("query", "")))
    if name == "find_alternatives":
        pid = arguments.get("product_id")
        return await find_alternatives(
            ctx,
            category=arguments.get("category"),
            product_id=int(pid) if pid is not None else None,
        )
    if name == "get_current_draft":
        return await get_current_draft(ctx)
    if name == "update_draft_item":
        return await update_draft_item(
            ctx,
            product_id=int(arguments["product_id"]),
            quantity=int(arguments["quantity"]),
            confirm_clear_all=bool(arguments.get("confirm_clear_all", False)),
        )
    if name == "prepare_order_readback":
        return await prepare_order_readback(ctx, delivery_note=str(arguments.get("delivery_note", "")))
    if name == "confirm_order":
        # Strip any LLM-supplied idempotency_key so confirmations strictly use server-generated call:order:version keys.
        return await confirm_order(
            ctx,
            explicit_customer_confirmed=bool(arguments.get("explicit_customer_confirmed", False)),
            idempotency_key=None,
        )
    if name == "request_human_handoff":
        return await request_human_handoff(
            ctx,
            reason=str(arguments.get("reason", "unresolved_issue")),
            summary=str(arguments.get("summary", "")),
        )
    if name == "save_callback_request":
        return await save_callback_request(
            ctx,
            preferred_time=str(arguments.get("preferred_time", "As soon as possible")),
            reason=str(arguments.get("reason", "Caller requested callback")),
        )
    if name == "end_call":
        return await end_call_tool(
            ctx,
            reason=str(arguments.get("reason", "Caller requested hangup")),
        )
    return {"ok": False, "error": "unknown_tool", "message": f"Tool '{name}' does not exist."}


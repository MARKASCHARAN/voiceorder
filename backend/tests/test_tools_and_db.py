"""Tests for authoritative PostgreSQL tools: search, draft edits, stock locking, and idempotency."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.agent.tools import (
    ToolContext,
    confirm_order,
    find_alternatives,
    get_current_draft,
    prepare_order_readback,
    search_catalogue,
    update_draft_item,
)


@pytest.mark.asyncio
async def test_ambiguous_search_returns_multiple_matches(db_pool, active_call_id):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)

    dolo_search = await search_catalogue(ctx, "paracetamol")
    assert dolo_search["ok"] is True
    assert dolo_search["is_ambiguous"] is True
    names = {m["name"] for m in dolo_search["matches"]}
    assert {"Dolo 650", "Crocin Advance"}.issubset(names)

    # Colloquial Hindi / Telugu aliases should also resolve clearly
    dolo_hi = await search_catalogue(ctx, "डोलो")
    assert any(m["name"] == "Dolo 650" for m in dolo_hi["matches"])

    dolo_te = await search_catalogue(ctx, "డోలో")
    assert any(m["name"] == "Dolo 650" for m in dolo_te["matches"])


@pytest.mark.asyncio
async def test_update_draft_replaces_quantity_without_duplicates_and_resets_status(db_pool, active_call_id):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)
    dolo = await search_catalogue(ctx, "Dolo 650")
    product_id = dolo["matches"][0]["product_id"]

    res1 = await update_draft_item(ctx, product_id=product_id, quantity=2)
    assert res1["ok"] is True
    assert res1["draft"]["items"][0]["quantity"] == 2

    readback = await prepare_order_readback(ctx, delivery_note="Morning van")
    assert readback["ok"] is True
    assert readback["draft"]["status"] == "awaiting_confirmation"

    # Updating quantity replaces row in place and resets status back to 'draft'
    res2 = await update_draft_item(ctx, product_id=product_id, quantity=5)
    assert res2["ok"] is True
    assert len(res2["draft"]["items"]) == 1
    assert res2["draft"]["items"][0]["quantity"] == 5
    assert res2["draft"]["status"] == "draft"

    # Quantity 0 removes item cleanly
    res3 = await update_draft_item(ctx, product_id=product_id, quantity=0)
    assert res3["ok"] is True
    assert len(res3["draft"]["items"]) == 0


@pytest.mark.asyncio
async def test_insufficient_stock_and_find_alternatives(db_pool, active_call_id):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)

    # Glucon-D Regular Refill has seeded stock=2
    glucon = await search_catalogue(ctx, "glucon d refill")
    glucon_id = glucon["matches"][0]["product_id"]
    too_many = await update_draft_item(ctx, product_id=glucon_id, quantity=5)
    assert too_many["ok"] is False
    assert too_many["error"] == "insufficient_stock"
    assert too_many["available_stock"] == 2

    # Dettol 125ml has seeded stock=0 -> suggests Savlon 100ml
    dettol = await search_catalogue(ctx, "dettol 125ml")
    dettol_id = dettol["matches"][0]["product_id"]
    oos = await update_draft_item(ctx, product_id=dettol_id, quantity=1)
    assert oos["ok"] is False
    assert oos["error"] == "out_of_stock"

    alts = await find_alternatives(ctx, product_id=dettol_id)
    assert alts["ok"] is True
    alt_names = [a["label"] for a in alts["alternatives"]]
    assert any("Savlon" in label for label in alt_names)


@pytest.mark.asyncio
async def test_concurrent_confirm_order_prevents_overselling_and_blocks_unconfirmed(db_pool):
    # Create two independent calls both trying to buy all 2 remaining units of Glucon-D Regular Refill
    async with db_pool.connection() as conn:
        sku = await (
            await conn.execute("SELECT id, stock FROM products WHERE name = 'Glucon-D Regular Refill'")
        ).fetchone()
        assert sku["stock"] == 2
        fortune_id = sku["id"]

        call1, call2 = uuid.uuid4(), uuid.uuid4()
        for cid in (call1, call2):
            await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (cid,))

    ctx1 = ToolContext(pool=db_pool, call_id=call1)
    ctx2 = ToolContext(pool=db_pool, call_id=call2)

    await update_draft_item(ctx1, fortune_id, 2)
    await update_draft_item(ctx2, fortune_id, 2)

    # Confirming BEFORE prepare_order_readback must be blocked
    blocked_draft = await confirm_order(ctx1, explicit_customer_confirmed=True, idempotency_key="early-key")
    assert blocked_draft["ok"] is False
    assert blocked_draft["error"] == "readback_required"

    await prepare_order_readback(ctx1)
    await prepare_order_readback(ctx2)

    # Confirming with explicit_customer_confirmed=False must be blocked
    blocked_unconfirmed = await confirm_order(ctx1, explicit_customer_confirmed=False, idempotency_key="unconf-key")
    assert blocked_unconfirmed["ok"] is False
    assert blocked_unconfirmed["error"] == "confirmation_required"

    # Concurrent confirmation race on stock=2
    r1, r2 = await asyncio.gather(
        confirm_order(ctx1, explicit_customer_confirmed=True, idempotency_key="race-key-1"),
        confirm_order(ctx2, explicit_customer_confirmed=True, idempotency_key="race-key-2"),
    )

    outcomes = [r1, r2]
    successes = [o for o in outcomes if o["ok"] is True]
    failures = [o for o in outcomes if o["ok"] is False]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0]["error"] == "insufficient_stock"

    async with db_pool.connection() as conn:
        updated = await (
            await conn.execute("SELECT stock FROM products WHERE id = %s", (fortune_id,))
        ).fetchone()
        assert updated["stock"] == 0


@pytest.mark.asyncio
async def test_idempotent_confirm_order_replay_does_not_double_decrement(db_pool, active_call_id):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)
    electral = await search_catalogue(ctx, "Electral 21.8g")
    pid = electral["matches"][0]["product_id"]
    initial_stock = electral["matches"][0]["stock"]

    await update_draft_item(ctx, pid, 3)
    await prepare_order_readback(ctx)

    first = await confirm_order(ctx, explicit_customer_confirmed=True, idempotency_key="idem-replay-1")
    assert first["ok"] is True
    assert first["idempotent_replay"] is False
    assert first["status"] == "confirmed"

    replay = await confirm_order(ctx, explicit_customer_confirmed=True, idempotency_key="idem-replay-1")
    assert replay["ok"] is True
    assert replay["idempotent_replay"] is True
    assert replay["order_id"] == first["order_id"]

    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT stock FROM products WHERE id = %s", (pid,))).fetchone()
        assert row["stock"] == initial_stock - 3
        draft_check = await get_current_draft(ctx)
        assert draft_check["status"] == "confirmed"


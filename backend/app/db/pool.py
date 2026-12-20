"""Database connection pool management and strict call-scoped RLS transactions."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def format_paise_inr(paise: int) -> str:
    """Format integer paise into a clean Indian Rupee display string."""
    rupees, rem = divmod(abs(int(paise)), 100)
    sign = "-" if paise < 0 else ""
    if rem == 0:
        return f"{sign}₹{rupees}"
    return f"{sign}₹{rupees}.{rem:02d}"


def create_db_pool(dsn: str, min_size: int = 2, max_size: int = 10) -> AsyncConnectionPool:
    """Create a psycopg AsyncConnectionPool compatible with LangGraph AsyncPostgresSaver."""
    return AsyncConnectionPool(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        open=False,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": 0,
        },
    )


@asynccontextmanager
async def call_scoped_transaction(
    pool: AsyncConnectionPool,
    call_id: uuid.UUID,
) -> AsyncIterator[AsyncConnection]:
    """Open an atomic transaction locked under non-privileged voiceorder_rls for a single call_id."""
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL ROLE voiceorder_rls")
            await conn.execute("SELECT set_config('app.scope', 'call', true)")
            await conn.execute("SELECT set_config('app.current_call_id', %s, true)", (str(call_id),))
            yield conn


@asynccontextmanager
async def dashboard_scoped_transaction(
    pool: AsyncConnectionPool,
) -> AsyncIterator[AsyncConnection]:
    """Open a dashboard-scoped read/ops transaction honoring RLS policy app.scope = 'dashboard'."""
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.scope', 'dashboard', true)")
            yield conn

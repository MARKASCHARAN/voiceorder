"""Shared pytest fixtures connecting to an isolated PostgreSQL test database."""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from app.config import Settings
from app.db.pool import create_db_pool
from app.db.schema import ensure_schema
from app.db.seed import seed_database

DEFAULT_ADMIN_URL = os.environ.get(
    "ADMIN_DATABASE_URL",
    "postgresql://voiceorder:voiceorder@localhost:5432/voiceorder",
)
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://voiceorder:voiceorder@localhost:5432/voiceorder_test",
)


def _ensure_test_database_exists() -> None:
    try:
        with psycopg.connect(DEFAULT_ADMIN_URL, autocommit=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = 'voiceorder_test'"
            ).fetchone()
            if not exists:
                conn.execute("CREATE DATABASE voiceorder_test")
    except Exception as exc:
        pytest.skip(f"PostgreSQL not reachable for integration tests: {exc}")


@pytest.fixture(scope="session")
def test_db_url() -> str:
    _ensure_test_database_exists()
    return TEST_DATABASE_URL


@pytest.fixture
async def db_pool(test_db_url: str):
    pool = create_db_pool(test_db_url, min_size=1, max_size=6)
    await pool.open()
    await ensure_schema(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "TRUNCATE TABLE call_events, callback_requests, order_items, orders, call_sessions, products, retailers RESTART IDENTITY CASCADE"
        )
    await seed_database(pool)
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
async def active_call_id(db_pool) -> uuid.UUID:
    call_id = uuid.uuid4()
    async with db_pool.connection() as conn:
        retailer = await (
            await conn.execute("SELECT id, phone, preferred_lang FROM retailers ORDER BY id LIMIT 1")
        ).fetchone()
        await conn.execute(
            """
            INSERT INTO call_sessions (id, retailer_id, caller_phone, language, status)
            VALUES (%s, %s, %s, %s, 'active')
            """,
            (call_id, retailer["id"], retailer["phone"], retailer["preferred_lang"]),
        )
    return call_id


@pytest.fixture
def test_settings(test_db_url: str) -> Settings:
    return Settings(
        database_url=test_db_url,
        groq_api_key="test-groq-key",
        gemini_api_key="test-gemini-key",
        sarvam_api_key="test-sarvam-key",
        llm_provider_order="groq,gemini,sarvam",
        phoenix_collector_endpoint="http://localhost:6006",
    )


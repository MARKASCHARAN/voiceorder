"""Unit tests for backend latency optimizations: keep-alive pooling, 429 cooldown parsing, caching, and thread offloading."""

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from openai import APIStatusError

from app.agent.llm_router import MultiProviderLLMRouter, _parse_duration_seconds, _parse_retry_after
from app.api.call_store import (
    get_agent_settings,
    invalidate_agent_settings_cache,
)
from app.config import Settings
from app.db.seed import get_stt_keyterms, invalidate_stt_keyterms_cache
from app.main import build_voice_http_client
from app.telephony.audio import pcm16_to_wav_bytes
from app.telephony.exotel_adapter import _ExotelLiveRunner
from app.voice.tts import TTSResult


def test_build_voice_http_client_uses_keepalive_limits_and_connect_timeout():
    settings = Settings(voice_http_timeout_seconds=18.0)
    client = build_voice_http_client(settings)
    try:
        assert client.timeout.read == 18.0
        assert client.timeout.connect == 5.0
        limits = client._transport._pool._max_keepalive_connections  # type: ignore[attr-defined]
        expiry = client._transport._pool._keepalive_expiry  # type: ignore[attr-defined]
        max_conn = client._transport._pool._max_connections  # type: ignore[attr-defined]
        assert max_conn == 40
        assert limits == 20
        assert expiry == 60.0
    finally:
        asyncio.run(client.aclose())


@pytest.mark.asyncio
async def test_llm_router_creates_pooled_clients_caps_timeout_and_closes():
    settings = Settings(
        groq_api_key="g-key",
        gemini_api_key="gem-key",
        sarvam_api_key="",
        llm_timeout_seconds=15.0,
        llm_provider_order="groq,gemini",
    )
    router = MultiProviderLLMRouter(settings)
    try:
        assert len(router._http_clients) == 2
        for hc in router._http_clients:
            assert hc.timeout.read == 8.0
            assert hc.timeout.connect == 4.0
            assert hc._transport._pool._keepalive_expiry == 60.0  # type: ignore[attr-defined]
            assert hc._transport._pool._max_keepalive_connections == 10  # type: ignore[attr-defined]
    finally:
        await router.aclose()
    assert router._http_clients == []


def test_parse_duration_and_groq_ratelimit_reset_headers():
    assert _parse_duration_seconds("45") == 45.0
    assert _parse_duration_seconds("6s") == 6.0
    assert _parse_duration_seconds("1m30s") == 90.0
    assert _parse_duration_seconds("500ms") == 0.5
    assert _parse_duration_seconds("") is None

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp_reset = httpx.Response(429, request=req, headers={"x-ratelimit-reset-requests": "1m12s"})
    err_reset = APIStatusError("Rate limit", response=resp_reset, body=None)
    assert _parse_retry_after(err_reset) == 72.0

    resp_retry = httpx.Response(
        429,
        request=req,
        headers={"retry-after": "12", "x-ratelimit-reset-requests": "90s"},
    )
    err_retry = APIStatusError("Rate limit", response=resp_retry, body=None)
    assert _parse_retry_after(err_retry) == 12.0

    resp_none = httpx.Response(429, request=req)
    err_none = APIStatusError("Rate limit", response=resp_none, body=None)
    assert _parse_retry_after(err_none, default_seconds=60.0) == 60.0


@pytest.mark.asyncio
async def test_agent_settings_and_keyterms_ttl_cache_and_invalidation():
    invalidate_agent_settings_cache()
    invalidate_stt_keyterms_cache()

    calls = {"settings": 0, "products": 0}

    class _FakeCursor:
        def __init__(self, row=None, rows=None):
            self._row = row
            self._rows = rows or []

        async def fetchone(self):
            return self._row

        async def fetchall(self):
            return self._rows

    class _FakeConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, sql, params=None):
            if "FROM agent_settings" in sql:
                calls["settings"] += 1
                return _FakeCursor(
                    row={
                        "default_language": "auto",
                        "language_mode": "auto_mirror",
                        "enabled_languages": ["te-IN", "hi-IN", "en-IN"],
                        "tts_provider": "sarvam",
                        "tts_speaker": "aparna_hi_customer",
                        "language_voices": {},
                        "cartesia_voices": {},
                        "custom_greetings": {},
                        "tts_pace": 1.0,
                        "after_hours_mode": False,
                        "voice_notes": "",
                        "custom_greeting": "",
                    }
                )
            calls["products"] += 1
            return _FakeCursor(rows=[{"name": "Dolo 650", "brand": "Micro Labs"}])

    class _FakePool:
        def connection(self):
            return _FakeConn()

    pool = _FakePool()
    try:
        s1 = await get_agent_settings(pool)
        s2 = await get_agent_settings(pool)
        assert s1 == s2
        assert calls["settings"] == 1

        invalidate_agent_settings_cache()
        await get_agent_settings(pool)
        assert calls["settings"] == 2

        k1 = await get_stt_keyterms(pool, limit=20)
        k2 = await get_stt_keyterms(pool, limit=20)
        assert k1 == k2
        assert "Dolo 650" in k1
        assert calls["products"] == 1

        invalidate_stt_keyterms_cache()
        await get_stt_keyterms(pool, limit=20)
        assert calls["products"] == 2
    finally:
        invalidate_agent_settings_cache()
        invalidate_stt_keyterms_cache()


@pytest.mark.asyncio
async def test_exotel_stream_tts_reply_offloads_decode_and_resample():
    import uuid

    # Build a small 24kHz WAV payload so resampling to 8kHz is triggered
    pcm_24k = b"\x00\x01" * 4800
    wav_24k = pcm16_to_wav_bytes(pcm_24k, sample_rate=24000)
    b64_wav = base64.b64encode(wav_24k).decode("ascii")

    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=Settings(cartesia_api_key="test-key"),
            voice_http_client=None,
        )
    )
    runner = _ExotelLiveRunner(
        websocket=SimpleNamespace(send_json=AsyncMock()),
        app=app,
        call_id=uuid.uuid4(),
        stream_sid="stream-1",
        call_sid="call-1",
        sample_rate=8000,
        caller_phone="+919848011111",
    )

    to_thread_calls = 0
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        nonlocal to_thread_calls
        to_thread_calls += 1
        return await real_to_thread(func, *args, **kwargs)

    fake_tts = TTSResult(
        ok=True,
        audio_base64=b64_wav,
        mime_type="audio/wav",
        tts_ms=120,
        provider="cartesia:sonic-3.6",
        language_code="en-IN",
    )

    with (
        patch("app.telephony.exotel_adapter.synthesize_speech", AsyncMock(return_value=fake_tts)),
        patch("app.telephony.exotel_adapter.asyncio.to_thread", side_effect=spy_to_thread),
        patch.object(runner, "_stream_pcm_chunks", AsyncMock()) as mock_stream,
    ):
        tts_ms = await runner.stream_tts_reply("Hello chemist", "en-IN")
        assert tts_ms == 120
        assert to_thread_calls == 1
        mock_stream.assert_awaited_once()
        sent_chunks = mock_stream.call_args[0][0]
        assert len(sent_chunks) > 0

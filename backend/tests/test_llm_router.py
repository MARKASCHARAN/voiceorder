"""Tests for MultiProviderLLMRouter failover, cooldowns, and provider payload constraints."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from openai import APIStatusError

from app.agent.llm_router import MultiProviderLLMRouter


class _FakeCompletions:
    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return await self._handler(**kwargs)


class _FakeClient:
    def __init__(self, handler):
        self.chat = SimpleNamespace(completions=_FakeCompletions(handler))


def _make_429_error(retry_after: str = "45") -> APIStatusError:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(429, request=req, headers={"retry-after": retry_after})
    return APIStatusError("Rate limit exceeded", response=resp, body=None)


def _make_success_response(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))],
        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
    )


@pytest.mark.asyncio
async def test_llm_router_fails_over_on_429_and_honors_cooldown(test_settings):
    groq_calls = 0
    gemini_calls = 0

    async def groq_handler(**kwargs):
        nonlocal groq_calls
        groq_calls += 1
        # Verify unsupported parameters and messages[].name are never sent to Groq
        assert "logprobs" not in kwargs
        assert "top_logprobs" not in kwargs
        assert "logit_bias" not in kwargs
        assert all("name" not in m for m in kwargs["messages"])
        raise _make_429_error("45")

    async def gemini_handler(**kwargs):
        nonlocal gemini_calls
        gemini_calls += 1
        raise RuntimeError("Simulated Gemini transient 503")

    async def sarvam_handler(**kwargs):
        return _make_success_response("नमस्ते! बताइए क्या ऑर्डर करना है?")

    router = MultiProviderLLMRouter(
        test_settings,
        clients={
            "groq": _FakeClient(groq_handler),
            "gemini": _FakeClient(gemini_handler),
            "sarvam": _FakeClient(sarvam_handler),
        },
    )

    # First turn: Groq 429 -> Gemini fails -> Sarvam succeeds
    res1 = await router.complete(
        call_id="call-failover-1",
        messages=[{"role": "user", "content": "Hello", "name": "should_strip"}],
    )
    assert res1.provider == "sarvam"
    assert len(res1.fallback_events) == 2
    assert res1.fallback_events[0]["provider"] == "groq"
    assert res1.fallback_events[0]["error_code"] == 429
    assert res1.fallback_events[0]["retry_after_s"] == 45.0
    assert res1.fallback_events[1]["provider"] == "gemini"
    assert groq_calls == 1
    assert gemini_calls == 1

    # Second turn: Groq must be skipped because its 45s cooldown is active!
    res2 = await router.complete(
        call_id="call-failover-1",
        messages=[{"role": "user", "content": "2 Surf Excel 1kg"}],
    )
    assert res2.provider == "sarvam"
    assert groq_calls == 1  # Groq was skipped due to cooldown
    assert gemini_calls == 2  # Gemini only had 1 failure (cooldown opens after 2 consecutive 5xx/errors)

    snapshot = {item["provider"]: item for item in router.get_health_snapshot()}
    assert snapshot["groq"]["state"] == "cooldown"
    assert snapshot["groq"]["cooldown_remaining_s"] > 0



@pytest.mark.asyncio
async def test_llm_router_cached_tokens_error_status_and_malformed_usage(test_settings):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import StatusCode
    from app.agent import llm_router as router_mod
    from app.config import Settings

    # Verify tightened default timeout in Settings (explicit field default, independent of .env)
    assert Settings.model_fields["llm_timeout_seconds"].default == 8.0

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    orig_tracer = router_mod.tracer
    router_mod.tracer = provider.get_tracer("test.llm_router")

    try:
        async def groq_malformed(**kwargs):
            bad_tc = SimpleNamespace(
                id="bad_1",
                function=SimpleNamespace(name="search_catalogue", arguments="{bad_json"),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[bad_tc]))],
                usage=SimpleNamespace(
                    prompt_tokens=1200,
                    completion_tokens=18,
                    total_tokens=1218,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=896),
                ),
            )

        async def gemini_cached_ok(**kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="OK", tool_calls=None))],
                usage=SimpleNamespace(
                    prompt_tokens=950,
                    completion_tokens=12,
                    total_tokens=962,
                    prompt_tokens_details={"cached_tokens": 512},
                ),
            )

        router = MultiProviderLLMRouter(
            test_settings,
            clients={
                "groq": _FakeClient(groq_malformed),
                "gemini": _FakeClient(gemini_cached_ok),
            },
        )
        res = await router.complete(
            call_id="call-cache-1",
            messages=[{"role": "user", "content": "Hello"}],
        )
        assert res.provider == "gemini"
        assert res.cached_tokens == 512
        assert res.fallback_events[0]["error_code"] == "malformed_output"

        spans = exporter.get_finished_spans()
        groq_span = next(s for s in spans if s.name == "llm.groq")
        gemini_span = next(s for s in spans if s.name == "llm.gemini")

        assert groq_span.status.status_code == StatusCode.ERROR
        assert groq_span.attributes["llm.token_count.prompt"] == 1200
        assert groq_span.attributes["llm.token_count.prompt_details.cache_read"] == 896
        assert gemini_span.attributes["llm.token_count.prompt_details.cache_read"] == 512
    finally:
        router_mod.tracer = orig_tracer

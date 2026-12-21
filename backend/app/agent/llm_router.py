"""Configurable Multi-Provider LLM Fallback Router (Groq -> Gemini -> Sarvam) with circuit breaker."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI
from opentelemetry.trace import StatusCode

from app.config import Settings
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, get_tracer

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.llm_router")


@dataclass
class ProviderConfig:
    name: str
    model: str
    base_url: str
    api_key: str
    temperature: float = 0.2
    max_tokens: int = 2048
    extra_headers: dict[str, str] = field(default_factory=dict)


@dataclass
class ProviderHealth:
    name: str
    model: str
    configured: bool
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    total_calls: int = 0
    total_failures: int = 0
    last_error_code: int | str | None = None
    last_error_message: str | None = None
    last_success_at: float | None = None

    def is_in_cooldown(self, now: float | None = None) -> bool:
        t = now if now is not None else time.monotonic()
        return self.cooldown_until > t

    def cooldown_remaining_s(self, now: float | None = None) -> int:
        t = now if now is not None else time.monotonic()
        return max(0, int(round(self.cooldown_until - t)))


@dataclass
class LLMCallResult:
    message: dict[str, Any]
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    fallback_events: list[dict[str, Any]]
    cached_tokens: int = 0


def _extract_usage_tokens(response: Any) -> tuple[int, int, int, int]:
    """Extract (prompt_tokens, completion_tokens, total_tokens, cached_tokens) safely."""
    usage = getattr(response, "usage", None)
    if not usage:
        return 0, 0, 0, 0

    if isinstance(usage, dict):
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        total = int(usage.get("total_tokens") or (prompt + completion))
        details = usage.get("prompt_tokens_details")
    else:
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        total = int(getattr(usage, "total_tokens", prompt + completion) or 0)
        details = getattr(usage, "prompt_tokens_details", None)
        if details is None:
            model_extra = getattr(usage, "model_extra", None) or {}
            details = model_extra.get("prompt_tokens_details")

    cached = 0
    if isinstance(details, dict):
        cached = int(details.get("cached_tokens") or 0)
    elif details is not None:
        cached = int(getattr(details, "cached_tokens", 0) or 0)
    return prompt, completion, total, cached


def _sanitize_messages(messages: list[dict[str, Any]], provider_name: str = "groq") -> list[dict[str, Any]]:
    """Normalize messages per provider (strip messages[].name; handle Gemini thought_signature)."""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role", "user")
        entry: dict[str, Any] = {"role": role}
        if msg.get("content") is not None:
            entry["content"] = msg["content"]
        elif role != "assistant":
            entry["content"] = ""

        if role == "assistant" and msg.get("tool_calls"):
            sanitized_tcs = []
            for tc in msg["tool_calls"]:
                tc_copy = {
                    "id": tc["id"],
                    "type": tc.get("type", "function"),
                    "function": tc["function"],
                }
                if provider_name == "gemini":
                    # Gemini 3/3.5 OpenAI-compat requires thought_signature on replayed tool_calls
                    tc_copy["extra_content"] = tc.get("extra_content") or {
                        "google": {"thought_signature": "skip_thought_signature_validator"}
                    }
                sanitized_tcs.append(tc_copy)
            entry["tool_calls"] = sanitized_tcs
            if "content" not in entry and provider_name != "gemini":
                entry["content"] = None
        if role == "tool" and msg.get("tool_call_id"):
            entry["tool_call_id"] = msg["tool_call_id"]
        cleaned.append(entry)
    return cleaned


_DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)")


def _parse_duration_seconds(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    try:
        val = float(text)
        return val if val > 0 else None
    except ValueError:
        pass
    matches = _DURATION_PART_RE.findall(text)
    if not matches:
        return None
    total = 0.0
    for amount_s, unit in matches:
        amount = float(amount_s)
        if unit == "ms":
            total += amount / 1000.0
        elif unit == "s":
            total += amount
        elif unit == "m":
            total += amount * 60.0
        elif unit == "h":
            total += amount * 3600.0
    return total if total > 0 else None


def _parse_retry_after(exc: APIStatusError, default_seconds: float = 60.0) -> float:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    for header_name in (
        "retry-after",
        "Retry-After",
        "x-ratelimit-reset-requests",
        "x-ratelimit-reset-tokens",
    ):
        parsed = _parse_duration_seconds(headers.get(header_name))
        if parsed is not None:
            return min(parsed, 300.0)
    return default_seconds


def _validate_and_extract_message(response: Any) -> dict[str, Any]:
    """Extract OpenAI chat message dict and verify any tool_call arguments are valid JSON."""
    choices = getattr(response, "choices", None)
    if not choices:
        raise ValueError("LLM returned empty choices")
    msg = choices[0].message
    out: dict[str, Any] = {
        "role": "assistant",
        "content": getattr(msg, "content", None),
    }
    raw_tool_calls = getattr(msg, "tool_calls", None)
    if raw_tool_calls:
        parsed_calls: list[dict[str, Any]] = []
        for idx, tc in enumerate(raw_tool_calls):
            fn = tc.function
            args_str = fn.arguments or "{}"
            try:
                json.loads(args_str)
            except json.JSONDecodeError as err:
                raise ValueError(f"Malformed JSON in tool_call[{idx}] ({fn.name}): {err}") from err
            tc_dict: dict[str, Any] = {
                "id": tc.id or f"call_{idx}",
                "type": "function",
                "function": {"name": fn.name, "arguments": args_str},
            }
            extra_content = getattr(tc, "extra_content", None) or (
                (getattr(tc, "model_extra", None) or {}).get("extra_content")
            )
            if extra_content:
                tc_dict["extra_content"] = extra_content
            parsed_calls.append(tc_dict)
        out["tool_calls"] = parsed_calls
    elif not out["content"]:
        raise ValueError("LLM returned empty assistant content and no tool_calls")
    return out


class MultiProviderLLMRouter:
    """Routes chat completions across Groq -> Gemini -> Sarvam with cooldowns and telemetry."""

    def __init__(
        self,
        settings: Settings,
        clients: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.provider_configs: dict[str, ProviderConfig] = {
            "groq": ProviderConfig(
                name="groq",
                model=settings.groq_model,
                base_url=settings.groq_base_url,
                api_key=settings.groq_api_key.strip(),
                temperature=0.2,
                max_tokens=1536,
            ),
            "gemini": ProviderConfig(
                name="gemini",
                model=settings.gemini_model,
                base_url=settings.gemini_base_url,
                api_key=settings.gemini_api_key.strip(),
                temperature=0.2,
                max_tokens=2048,
            ),
            "sarvam": ProviderConfig(
                name="sarvam",
                model=settings.sarvam_llm_model,
                base_url=settings.sarvam_llm_base_url,
                api_key=settings.sarvam_api_key.strip(),
                temperature=0.2,
                max_tokens=1536,
                extra_headers=(
                    {"api-subscription-key": settings.sarvam_api_key.strip()}
                    if settings.sarvam_api_key.strip()
                    else {}
                ),
            ),
        }

        self.health: dict[str, ProviderHealth] = {}
        self.clients: dict[str, Any] = clients or {}
        self._http_clients: list[httpx.AsyncClient] = []
        bounded_timeout = min(float(settings.llm_timeout_seconds), 8.0)
        for name, cfg in self.provider_configs.items():
            has_client = name in self.clients
            configured = bool(cfg.api_key or has_client)
            self.health[name] = ProviderHealth(name=name, model=cfg.model, configured=configured)
            if not has_client and cfg.api_key:
                http_client = httpx.AsyncClient(
                    timeout=httpx.Timeout(bounded_timeout, connect=min(4.0, bounded_timeout)),
                    limits=httpx.Limits(
                        max_connections=20,
                        max_keepalive_connections=10,
                        keepalive_expiry=60.0,
                    ),
                )
                self._http_clients.append(http_client)
                self.clients[name] = AsyncOpenAI(
                    api_key=cfg.api_key,
                    base_url=cfg.base_url,
                    timeout=bounded_timeout,
                    max_retries=0,
                    http_client=http_client,
                    default_headers=cfg.extra_headers or None,
                )

    async def aclose(self) -> None:
        """Close pooled HTTP clients owned by this router."""
        for client in self._http_clients:
            await client.aclose()
        self._http_clients.clear()

    def reset_provider_cooldown(self, provider_name: str | None = None) -> None:
        targets = [provider_name] if provider_name else list(self.health.keys())
        for name in targets:
            if name in self.health:
                self.health[name].cooldown_until = 0.0
                self.health[name].consecutive_failures = 0

    def get_health_snapshot(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        snapshot = []
        for name in self.settings.provider_order_list:
            h = self.health.get(name)
            if not h:
                continue
            cooldown_rem = h.cooldown_remaining_s(now)
            state = "unconfigured" if not h.configured else ("cooldown" if cooldown_rem > 0 else "healthy")
            snapshot.append(
                {
                    "provider": h.name,
                    "model": h.model,
                    "state": state,
                    "configured": h.configured,
                    "cooldown_remaining_s": cooldown_rem,
                    "consecutive_failures": h.consecutive_failures,
                    "total_calls": h.total_calls,
                    "total_failures": h.total_failures,
                    "last_error_code": h.last_error_code,
                    "last_error_message": h.last_error_message,
                }
            )
        return snapshot

    async def complete(
        self,
        *,
        call_id: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        force_groq_429: bool = False,
    ) -> LLMCallResult:
        """Try healthy configured providers in order, failing over immediately on 429/5xx/timeout/bad tool JSON."""
        order = [
            name
            for name in self.settings.provider_order_list
            if name in self.provider_configs and self.health[name].configured
        ]
        if not order:
            raise RuntimeError("No LLM providers are configured with an API key.")

        now = time.monotonic()
        # Try healthy providers first; if all configured providers are cooling down, try them as last resort
        healthy_first = [p for p in order if not self.health[p].is_in_cooldown(now)]
        candidates = healthy_first if healthy_first else order

        fallback_events: list[dict[str, Any]] = []
        previous_failed_provider: str | None = None
        last_exception: Exception | None = None

        for attempt_idx, provider_name in enumerate(candidates, start=1):
            cfg = self.provider_configs[provider_name]
            health = self.health[provider_name]
            health.total_calls += 1
            start_ts = time.perf_counter()

            with tracer.start_as_current_span(f"llm.{provider_name}") as span:
                span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.LLM.value)
                span.set_attribute(SpanAttributes.LLM_MODEL_NAME, cfg.model)
                span.set_attribute("llm.provider", provider_name)
                span.set_attribute("llm.model", cfg.model)
                span.set_attribute("llm.attempt", attempt_idx)
                span.set_attribute(SpanAttributes.SESSION_ID, call_id)
                if previous_failed_provider:
                    span.set_attribute("llm.fallback_from", previous_failed_provider)

                try:
                    if force_groq_429 and provider_name == "groq":
                        raise SimulatedRateLimitError("Simulated Groq HTTP 429 rate limit", retry_after=60.0)

                    client = self.clients[provider_name]
                    sanitized = _sanitize_messages(messages, provider_name=provider_name)
                    kwargs: dict[str, Any] = {
                        "model": cfg.model,
                        "messages": sanitized,
                        "temperature": cfg.temperature,
                        "max_tokens": cfg.max_tokens,
                    }
                    if provider_name == "groq" and "gpt-oss" in cfg.model.lower():
                        kwargs["reasoning_effort"] = "low"
                    if tools:
                        kwargs["tools"] = tools
                        kwargs["tool_choice"] = "auto"

                    try:
                        response = await client.chat.completions.create(**kwargs)
                    except APIStatusError as first_err:
                        err_text = str(first_err).lower()
                        is_harmony_tool_400 = (
                            provider_name == "groq"
                            and int(first_err.status_code) == 400
                            and (
                                "<|channel|>" in err_text
                                or "tool call validation failed" in err_text
                                or "tool_use_failed" in err_text
                            )
                        )
                        if not is_harmony_tool_400:
                            raise
                        logger.warning(
                            "groq_harmony_tool_400_retry",
                            call_id=call_id,
                            model=cfg.model,
                            error=str(first_err)[:220],
                        )
                        retry_kwargs = {
                            **kwargs,
                            "temperature": 0.0,
                        }
                        if tools:
                            retry_kwargs["parallel_tool_calls"] = False
                        response = await client.chat.completions.create(**retry_kwargs)
                    latency_ms = int((time.perf_counter() - start_ts) * 1000)

                    # Extract and record token counts (including cached prefix reads) BEFORE validating output,
                    # so malformed tool JSON still captures provider-billed usage on the OTel span.
                    prompt_tokens, completion_tokens, total_tokens, cached_tokens = _extract_usage_tokens(response)
                    span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_PROMPT, prompt_tokens)
                    span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_COMPLETION, completion_tokens)
                    span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_TOTAL, total_tokens)
                    span.set_attribute("llm.token_count.prompt_details.cache_read", cached_tokens)
                    span.set_attribute("llm.latency_ms", latency_ms)

                    extracted = _validate_and_extract_message(response)
                    span.set_attribute(
                        SpanAttributes.OUTPUT_VALUE,
                        extracted.get("content") or json.dumps(extracted.get("tool_calls", [])),
                    )

                    health.consecutive_failures = 0
                    health.last_success_at = time.monotonic()

                    logger.info(
                        "llm_completion_succeeded",
                        call_id=call_id,
                        provider=provider_name,
                        model=cfg.model,
                        attempt=attempt_idx,
                        fallback_from=previous_failed_provider,
                        latency_ms=latency_ms,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        cached_tokens=cached_tokens,
                    )

                    return LLMCallResult(
                        message=extracted,
                        provider=provider_name,
                        model=cfg.model,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        latency_ms=latency_ms,
                        fallback_events=fallback_events,
                        cached_tokens=cached_tokens,
                    )

                except Exception as exc:
                    latency_ms = int((time.perf_counter() - start_ts) * 1000)
                    last_exception = exc
                    error_code, retry_after_s, open_cooldown_s = self._classify_failure(exc, health)

                    health.total_failures += 1
                    health.consecutive_failures += 1
                    health.last_error_code = error_code
                    health.last_error_message = str(exc)[:300]
                    if open_cooldown_s > 0 and not (force_groq_429 and provider_name == "groq"):
                        health.cooldown_until = time.monotonic() + open_cooldown_s
                    elif force_groq_429 and provider_name == "groq":
                        # Mark simulated cooldown cleanly while demo flag is enabled
                        health.cooldown_until = time.monotonic() + retry_after_s

                    span.set_status(StatusCode.ERROR, str(exc)[:200])
                    span.set_attribute("llm.error_code", str(error_code))
                    span.set_attribute("llm.latency_ms", latency_ms)
                    if retry_after_s is not None:
                        span.set_attribute("llm.retry_after_s", retry_after_s)
                    span.add_event(
                        "llm_provider_failed",
                        {
                            "llm.provider": provider_name,
                            "llm.model": cfg.model,
                            "llm.attempt": attempt_idx,
                            "llm.error_code": str(error_code),
                            "llm.retry_after_s": retry_after_s or 0,
                            "llm.latency_ms": latency_ms,
                        },
                    )
                    span.record_exception(exc)

                    event_record = {
                        "provider": provider_name,
                        "model": cfg.model,
                        "attempt": attempt_idx,
                        "error_code": error_code,
                        "retry_after_s": retry_after_s,
                        "latency_ms": latency_ms,
                        "error": str(exc)[:250],
                        "simulated": bool(force_groq_429 and provider_name == "groq"),
                    }
                    fallback_events.append(event_record)
                    previous_failed_provider = provider_name

                    logger.warning(
                        "llm_provider_failover",
                        call_id=call_id,
                        provider=provider_name,
                        model=cfg.model,
                        attempt=attempt_idx,
                        error_type=type(exc).__name__,
                        error_code=error_code,
                        retry_after_s=retry_after_s,
                        latency_ms=latency_ms,
                    )

        raise AllProvidersFailedError(
            f"All LLM providers failed ({candidates}): {last_exception}",
            fallback_events=fallback_events,
        )

    def _classify_failure(
        self, exc: Exception, health: ProviderHealth
    ) -> tuple[int | str, float | None, float]:
        """Return (error_code, retry_after_s, cooldown_seconds)."""
        if isinstance(exc, SimulatedRateLimitError):
            return 429, exc.retry_after, exc.retry_after

        if isinstance(exc, APIStatusError):
            status = int(exc.status_code)
            if status == 429:
                ra = _parse_retry_after(exc, default_seconds=60.0)
                return 429, ra, ra
            if status in (500, 502, 503, 504):
                cooldown = 30.0 if health.consecutive_failures + 1 >= 2 else 0.0
                return status, None, cooldown
            return status, None, 0.0

        if isinstance(exc, (APITimeoutError, APIConnectionError)):
            cooldown = 30.0 if health.consecutive_failures + 1 >= 2 else 0.0
            return type(exc).__name__, None, cooldown

        if isinstance(exc, ValueError):
            return "malformed_output", None, 0.0

        return type(exc).__name__, None, 0.0


class SimulatedRateLimitError(Exception):
    def __init__(self, message: str, retry_after: float = 60.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AllProvidersFailedError(RuntimeError):
    def __init__(self, message: str, fallback_events: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.fallback_events = fallback_events


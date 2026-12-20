"""Cartesia Sonic TTS router (with browser speechSynthesis fallback when unavailable)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, get_tracer
from app.voice.cartesia import list_cartesia_voices, synthesize_cartesia_bytes

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.tts")

VALID_TTS_LANGS = {"te-IN", "hi-IN", "en-IN"}
_MARKDOWN_STRIP_RE = re.compile(r"[*_`#]+")
_BULLET_LINE_RE = re.compile(r"(?m)^\s*[-•]\s+")


def _clean_text_for_speech(text: str) -> str:
    """Strip markdown artifacts and convert bullet breaks into natural speech pauses."""
    cleaned = _BULLET_LINE_RE.sub("", text)
    cleaned = _MARKDOWN_STRIP_RE.sub("", cleaned)
    cleaned = re.sub(r"\s*\n+\s*", ", ", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _infer_tts_language(text: str, preferred_lang: str) -> str:
    if any("\u0c00" <= ch <= "\u0c7f" for ch in text):
        return "te-IN"
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "hi-IN"
    if preferred_lang in VALID_TTS_LANGS:
        return preferred_lang
    return "en-IN"


@dataclass
class TTSResult:
    ok: bool
    audio_base64: str | None
    mime_type: str
    tts_ms: int
    provider: str
    language_code: str
    error: str | None = None


async def synthesize_speech(
    *,
    text: str,
    preferred_lang: str,
    settings: Settings,
    call_id: str,
    speech_sample_rate: int = 22050,
    speaker_override: str | None = None,
    pace: float = 1.0,
    http_client: httpx.AsyncClient | None = None,
    tts_provider: str | None = None,
    cartesia_voice_id: str | None = None,
) -> TTSResult:
    """Synthesize speech exclusively via Cartesia Sonic TTS (falling back to browser synthesis on error)."""
    del speaker_override, tts_provider
    t0 = time.perf_counter()
    spoken_text = _clean_text_for_speech(text)
    lang_code = _infer_tts_language(spoken_text, preferred_lang)
    clamped_pace = max(0.5, min(2.0, float(pace or 1.0)))

    api_key = settings.cartesia_api_key.strip()
    if not api_key or not spoken_text:
        tts_ms = int((time.perf_counter() - t0) * 1000)
        with tracer.start_as_current_span("voice.tts") as span:
            span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
            span.set_attribute(SpanAttributes.SESSION_ID, call_id)
            span.set_attribute("tts.language_code", lang_code)
            span.set_attribute("tts.provider", "browser_speech_synthesis")
            span.set_attribute("tts_ms", tts_ms)
        return TTSResult(
            ok=False,
            audio_base64=None,
            mime_type="audio/wav",
            tts_ms=tts_ms,
            provider="browser_speech_synthesis",
            language_code=lang_code,
            error="CARTESIA_API_KEY not configured" if not api_key else "Empty text",
        )

    resolved_cartesia_voice = (cartesia_voice_id or settings.cartesia_default_voice_id or "").strip()
    if not resolved_cartesia_voice:
        catalog = await list_cartesia_voices(settings, http_client=http_client)
        rec = catalog.get("recommended_defaults") or {}
        resolved_cartesia_voice = (rec.get(lang_code) or rec.get("hi-IN") or "").strip()

    if not resolved_cartesia_voice:
        tts_ms = int((time.perf_counter() - t0) * 1000)
        logger.warning("cartesia_voice_missing", call_id=call_id, lang=lang_code)
        return TTSResult(
            ok=False,
            audio_base64=None,
            mime_type="audio/wav",
            tts_ms=tts_ms,
            provider="browser_speech_synthesis",
            language_code=lang_code,
            error="No Cartesia voice ID resolved for language",
        )

    c_b64, c_ms, c_err = await synthesize_cartesia_bytes(
        text=spoken_text,
        lang_code=lang_code,
        voice_id=resolved_cartesia_voice,
        settings=settings,
        call_id=call_id,
        speech_sample_rate=speech_sample_rate,
        pace=clamped_pace,
        http_client=http_client,
    )
    if c_b64:
        return TTSResult(
            ok=True,
            audio_base64=c_b64,
            mime_type="audio/wav",
            tts_ms=c_ms,
            provider=f"cartesia:{settings.cartesia_tts_model}",
            language_code=lang_code,
        )

    logger.warning(
        "cartesia_tts_unavailable",
        call_id=call_id,
        error=c_err,
        lang=lang_code,
    )
    return TTSResult(
        ok=False,
        audio_base64=None,
        mime_type="audio/wav",
        tts_ms=c_ms,
        provider="browser_speech_synthesis",
        language_code=lang_code,
        error=c_err or "Cartesia TTS synthesis failed",
    )


async def resolve_tts_routing(
    agent_cfg: dict[str, Any],
    lang_code: str | None,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, str | None]:
    """Resolve Cartesia TTS voice ID for a target language."""
    from app.api.call_store import resolve_cartesia_voice_for_lang

    target_lang = lang_code or agent_cfg.get("default_language") or "hi-IN"
    recommended_defaults: dict[str, str] | None = None
    if settings.cartesia_api_key.strip():
        saved_for_lang = (agent_cfg.get("cartesia_voices") or {}).get(target_lang)
        if not (isinstance(saved_for_lang, str) and saved_for_lang.strip()):
            catalog = await list_cartesia_voices(settings, http_client=http_client)
            recommended_defaults = catalog.get("recommended_defaults") or None

    cartesia_voice_id = resolve_cartesia_voice_for_lang(
        agent_cfg,
        target_lang,
        recommended_defaults=recommended_defaults,
        env_default=settings.cartesia_default_voice_id,
    )

    return {
        "tts_provider": "cartesia",
        "speaker_override": None,
        "cartesia_voice_id": cartesia_voice_id,
    }

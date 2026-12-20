"""Sarvam bulbul:v4-flash Text-to-Speech integration with dynamic speaker/pace and browser fallback."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, get_tracer

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.tts")

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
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
) -> TTSResult:
    """Synthesize speech via Sarvam bulbul:v4-flash; gracefully signal browser fallback if unavailable."""
    t0 = time.perf_counter()
    spoken_text = _clean_text_for_speech(text)
    lang_code = _infer_tts_language(spoken_text, preferred_lang)
    api_key = settings.sarvam_api_key.strip()
    clamped_pace = max(0.5, min(2.0, float(pace or 1.0)))

    with tracer.start_as_current_span("voice.tts") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, call_id)
        span.set_attribute("tts.model", settings.sarvam_tts_model)
        span.set_attribute("tts.language_code", lang_code)
        span.set_attribute(SpanAttributes.INPUT_VALUE, spoken_text[:1000])

        if not api_key or not spoken_text:
            tts_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("tts_ms", tts_ms)
            span.set_attribute("tts.provider", "browser_speech_synthesis")
            return TTSResult(
                ok=False,
                audio_base64=None,
                mime_type="audio/wav",
                tts_ms=tts_ms,
                provider="browser_speech_synthesis",
                language_code=lang_code,
                error="SARVAM_API_KEY not configured" if not api_key else "Empty text",
            )

        speaker = (speaker_override if speaker_override is not None else settings.sarvam_tts_speaker).strip()
        if settings.sarvam_tts_model == "bulbul:v3":
            payload: dict[str, Any] = {
                "inputs": [spoken_text[:1500]],
                "target_language_code": lang_code,
                "model": settings.sarvam_tts_model,
                "speaker": speaker or "shubh",
            }
        else:
            payload = {
                "text": spoken_text[:2500],
                "language_code": lang_code,
                "model": settings.sarvam_tts_model,
                "pace": clamped_pace,
                "speech_sample_rate": speech_sample_rate,
                "enable_preprocessing": True,
            }
            if speaker and "_" in speaker:
                payload["speaker"] = speaker
            elif speaker:
                logger.warning(
                    "ignoring_incompatible_v3_speaker_for_v4",
                    call_id=call_id,
                    speaker=speaker,
                    model=settings.sarvam_tts_model,
                )

        headers = {
            "api-subscription-key": api_key,
            "Content-Type": "application/json",
        }

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=settings.voice_http_timeout_seconds)

        try:
            resp = await client.post(SARVAM_TTS_URL, headers=headers, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                audios = data.get("audios") or []
                if audios:
                    tts_ms = int((time.perf_counter() - t0) * 1000)
                    span.set_attribute("tts_ms", tts_ms)
                    span.set_attribute("tts.provider", settings.sarvam_tts_model)
                    return TTSResult(
                        ok=True,
                        audio_base64=audios[0],
                        mime_type="audio/wav",
                        tts_ms=tts_ms,
                        provider=settings.sarvam_tts_model,
                        language_code=lang_code,
                    )

            err_msg = f"Sarvam TTS HTTP {resp.status_code}: {resp.text[:160]}"
            tts_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("tts_ms", tts_ms)
            span.set_attribute("tts.error", err_msg)
            logger.warning("sarvam_tts_fallback_to_browser", call_id=call_id, error=err_msg)
            return TTSResult(
                ok=False,
                audio_base64=None,
                mime_type="audio/wav",
                tts_ms=tts_ms,
                provider="browser_speech_synthesis",
                language_code=lang_code,
                error=err_msg,
            )
        except Exception as exc:
            tts_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("tts_ms", tts_ms)
            span.set_attribute("tts.error", str(exc))
            logger.warning("sarvam_tts_exception_fallback", call_id=call_id, error=str(exc))
            return TTSResult(
                ok=False,
                audio_base64=None,
                mime_type="audio/wav",
                tts_ms=tts_ms,
                provider="browser_speech_synthesis",
                language_code=lang_code,
                error=str(exc),
            )
        finally:
            if owns_client:
                await client.aclose()

"""Unified TTS router: Cartesia Sonic (primary when configured) -> Sarvam bulbul:v4-flash fallback -> browser fallback."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, get_tracer
from app.voice.cartesia import synthesize_cartesia_bytes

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
    tts_provider: str | None = None,
    cartesia_voice_id: str | None = None,
) -> TTSResult:
    """Synthesize speech via Cartesia Sonic (if selected/configured) with automatic Sarvam -> browser fallback."""
    t0 = time.perf_counter()
    spoken_text = _clean_text_for_speech(text)
    lang_code = _infer_tts_language(spoken_text, preferred_lang)
    clamped_pace = max(0.5, min(2.0, float(pace or 1.0)))

    requested_mode = (tts_provider or settings.tts_provider or "auto").strip().lower()
    if requested_mode not in ("auto", "cartesia", "sarvam"):
        requested_mode = "auto"

    resolved_cartesia_voice = (cartesia_voice_id or settings.cartesia_default_voice_id or "").strip()
    try_cartesia = (
        bool(spoken_text)
        and requested_mode in ("auto", "cartesia")
        and bool(settings.cartesia_api_key.strip())
        and bool(resolved_cartesia_voice)
    )

    if try_cartesia:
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
            "cartesia_tts_fallback_to_sarvam",
            call_id=call_id,
            error=c_err,
            lang=lang_code,
        )

    api_key = settings.sarvam_api_key.strip()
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


async def resolve_tts_routing(
    agent_cfg: dict[str, Any],
    lang_code: str | None,
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, str | None]:
    """Resolve effective TTS provider and voice IDs for a target language."""
    from app.api.call_store import resolve_cartesia_voice_for_lang, resolve_voice_for_lang
    from app.voice.cartesia import list_cartesia_voices

    target_lang = lang_code or agent_cfg.get("default_language") or "hi-IN"
    sarvam_speaker = resolve_voice_for_lang(agent_cfg, target_lang)

    raw_provider = str(agent_cfg.get("tts_provider") or settings.tts_provider or "auto").strip().lower()
    if raw_provider not in {"auto", "cartesia", "sarvam"}:
        raw_provider = "auto"

    recommended_defaults: dict[str, str] | None = None
    if raw_provider != "sarvam" and settings.cartesia_api_key.strip():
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
        "tts_provider": raw_provider,
        "speaker_override": sarvam_speaker,
        "cartesia_voice_id": cartesia_voice_id,
    }

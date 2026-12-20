"""Sarvam saaras:v4 Speech-to-Text integration with codemix, keyterms, and bounded retries."""

from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass

import httpx

from app.config import Settings
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, get_tracer

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.stt")

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"


def normalize_audio_mime(content_type: str | None, filename: str | None = None) -> tuple[str, str]:
    """Strip codec parameters (e.g. audio/webm;codecs=opus -> audio/webm) for Sarvam STT."""
    raw = (content_type or "").split(";")[0].strip().lower()
    ext = (filename or "").rsplit(".", 1)[-1].lower() if filename and "." in filename else ""
    if raw in ("video/webm", "audio/webm") or (not raw and ext == "webm"):
        clean_name = filename if (filename and filename.lower().endswith(".webm")) else "recording.webm"
        return "audio/webm", clean_name
    if raw in ("audio/mp4", "video/mp4", "audio/x-m4a", "audio/m4a") or (not raw and ext in ("mp4", "m4a")):
        clean_name = filename if (filename and filename.lower().endswith((".mp4", ".m4a"))) else "recording.mp4"
        return "audio/mp4", clean_name
    if raw in ("audio/ogg", "audio/opus") or (not raw and ext in ("ogg", "opus")):
        clean_name = filename if (filename and filename.lower().endswith((".ogg", ".opus"))) else "recording.ogg"
        return "audio/ogg", clean_name
    if raw in ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave") or (not raw and ext == "wav"):
        clean_name = filename if (filename and filename.lower().endswith(".wav")) else "recording.wav"
        return "audio/wav", clean_name
    if raw in ("audio/mpeg", "audio/mp3", "audio/mpeg3", "audio/x-mpeg-3", "audio/x-mp3"):
        return "audio/mpeg", filename or "recording.mp3"
    return raw or "audio/webm", filename or "recording.webm"


@dataclass
class STTResult:
    ok: bool
    transcript: str
    language_code: str
    stt_ms: int
    error: str | None = None


async def transcribe_audio(
    *,
    audio_bytes: bytes,
    filename: str,
    content_type: str,
    keyterms: list[str],
    settings: Settings,
    call_id: str,
    language_hint: str = "unknown",
    http_client: httpx.AsyncClient | None = None,
) -> STTResult:
    """Call Sarvam saaras:v4 REST STT with bounded jittered retries on transient failures."""
    t0 = time.perf_counter()
    api_key = settings.sarvam_api_key.strip()

    with tracer.start_as_current_span("voice.stt") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, call_id)
        span.set_attribute("stt.model", settings.sarvam_stt_model)
        span.set_attribute("stt.audio_bytes", len(audio_bytes))

        if not api_key:
            stt_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("stt_ms", stt_ms)
            span.set_attribute("stt.error", "missing_sarvam_api_key")
            return STTResult(
                ok=False,
                transcript="",
                language_code=language_hint,
                stt_ms=stt_ms,
                error="SARVAM_API_KEY is not configured; use the text input or add a Sarvam API key.",
            )

        if len(audio_bytes) < 200:
            stt_ms = int((time.perf_counter() - t0) * 1000)
            return STTResult(
                ok=False,
                transcript="",
                language_code=language_hint,
                stt_ms=stt_ms,
                error="Audio clip was too short or empty.",
            )

        limited_terms = keyterms[:50]
        form_data = {
            "model": settings.sarvam_stt_model,
            "mode": "codemix",
            "language_code": language_hint or "unknown",
            "keyterms": json.dumps(limited_terms, ensure_ascii=False),
        }
        headers = {"api-subscription-key": api_key}

        normalized_mime, clean_filename = normalize_audio_mime(content_type, filename)
        span.set_attribute("stt.content_type", normalized_mime)

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=settings.voice_http_timeout_seconds)
        last_err = "Speech recognition failed"
        retry_delays = [0.45, 1.1]

        try:
            for attempt in range(1, len(retry_delays) + 2):
                try:
                    files = {"file": (clean_filename, audio_bytes, normalized_mime)}
                    resp = await client.post(SARVAM_STT_URL, headers=headers, data=form_data, files=files)

                    if resp.status_code == 200:
                        payload = resp.json()
                        transcript = str(payload.get("transcript", "")).strip()
                        detected_lang = str(payload.get("language_code") or language_hint or "unknown")
                        stt_ms = int((time.perf_counter() - t0) * 1000)
                        span.set_attribute("stt_ms", stt_ms)
                        span.set_attribute("stt.language_code", detected_lang)
                        span.set_attribute(SpanAttributes.OUTPUT_VALUE, transcript)
                        if not transcript:
                            return STTResult(
                                ok=False,
                                transcript="",
                                language_code=detected_lang,
                                stt_ms=stt_ms,
                                error="No clear speech detected in audio.",
                            )
                        return STTResult(
                            ok=True,
                            transcript=transcript,
                            language_code=detected_lang,
                            stt_ms=stt_ms,
                        )

                    last_err = f"Sarvam STT HTTP {resp.status_code}: {resp.text[:160]}"
                    if resp.status_code not in (429, 500, 502, 503, 504):
                        break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_err = f"Sarvam STT network error: {exc}"

                if attempt <= len(retry_delays):
                    await asyncio.sleep(retry_delays[attempt - 1] + random.uniform(0.0, 0.15))

            stt_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("stt_ms", stt_ms)
            span.set_attribute("stt.error", last_err)
            logger.warning("sarvam_stt_failed", call_id=call_id, error=last_err, stt_ms=stt_ms)
            return STTResult(
                ok=False,
                transcript="",
                language_code=language_hint,
                stt_ms=stt_ms,
                error=last_err,
            )
        finally:
            if owns_client:
                await client.aclose()


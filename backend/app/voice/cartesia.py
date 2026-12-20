"""Cartesia Sonic TTS & dynamic Voice Library discovery (with Sarvam-compatible WAV/PCM output)."""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx

from app.config import Settings
from app.logging_setup import get_logger
from app.telemetry_otel import OpenInferenceSpanKindValues, SpanAttributes, get_tracer

logger = get_logger(__name__)
tracer = get_tracer("voiceorder.tts.cartesia")

CARTESIA_TTS_URL = "https://api.cartesia.ai/tts/bytes"
CARTESIA_VOICES_URL = "https://api.cartesia.ai/voices"
VOICE_CACHE_TTL_SECONDS = 600.0

_CARTESIA_LANG_MAP = {
    "te-IN": "te",
    "hi-IN": "hi",
    "en-IN": "en",
}

_PREFERRED_NAMES_BY_LANG = {
    "te-IN": ["sindhu", "shanti", "charan", "vidya", "bhavani", "ramya", "deepthi", "divya"],
    "hi-IN": ["rohan", "sagar", "charan", "shanti", "sindhu"],
    "en-IN": ["rohan", "sagar", "daniel", "archie", "jacqueline", "katie", "jameson", "cathy", "henry", "carson", "sebastian", "mariana"],
}

_ALL_FEATURED_INDIAN_NAMES = {
    name for names in _PREFERRED_NAMES_BY_LANG.values() for name in names
}

_VOICE_CACHE: dict[str, Any] = {
    "key_hash": "",
    "fetched_at": 0.0,
    "voices": [],
    "defaults": {},
    "error": None,
}


def clear_cartesia_voice_cache() -> None:
    _VOICE_CACHE["fetched_at"] = 0.0
    _VOICE_CACHE["voices"] = []
    _VOICE_CACHE["defaults"] = {}
    _VOICE_CACHE["error"] = None


def _normalize_cartesia_lang_tag(raw_lang: str | None) -> str:
    val = (raw_lang or "").strip().lower()
    if val.startswith("te"):
        return "te-IN"
    if val.startswith("hi"):
        return "hi-IN"
    if val.startswith("en"):
        return "en-IN"
    return "en-IN"


def _pick_recommended_defaults(voices: list[dict[str, Any]]) -> dict[str, str]:
    defaults: dict[str, str] = {}
    for lang_tag, pref_names in _PREFERRED_NAMES_BY_LANG.items():
        base = lang_tag.split("-")[0].lower()
        lang_pool = [v for v in voices if v.get("lang_tag") == lang_tag or str(v.get("language", "")).lower().startswith(base)]
        chosen: str | None = None
        for target_name in pref_names:
            for v in voices:
                v_name = str(v.get("name") or "").lower()
                if target_name in v_name and (v.get("lang_tag") == lang_tag or lang_tag != "te-IN" or "telugu" in str(v.get("description") or "").lower() or str(v.get("language") or "").lower().startswith("te")):
                    chosen = str(v["id"])
                    break
            if chosen:
                break
        if not chosen and lang_pool:
            chosen = str(lang_pool[0]["id"])
        if not chosen and voices:
            chosen = str(voices[0]["id"])
        if chosen:
            defaults[lang_tag] = chosen
    return defaults


def _filter_and_sort_voices(raw_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for v in raw_list:
        vid = str(v.get("id") or "").strip()
        if not vid or vid in seen_ids:
            continue
        name = str(v.get("name") or "Cartesia Voice").strip()
        raw_lang = str(v.get("language") or "en").strip()
        desc = str(v.get("description") or "").strip()
        lower_name = name.lower()
        is_target_lang = raw_lang.lower().startswith(("te", "hi", "en"))
        is_featured_name = any(fn in lower_name for fn in _ALL_FEATURED_INDIAN_NAMES)
        if not is_target_lang and not is_featured_name:
            continue

        seen_ids.add(vid)
        lang_tag = _normalize_cartesia_lang_tag(raw_lang)
        # Rank featured Voice Library personas and Telugu/Hindi voices at the top
        priority = 2
        if any(fn in lower_name for fn in _PREFERRED_NAMES_BY_LANG.get("te-IN", [])) and lang_tag == "te-IN":
            priority = 0
        elif is_featured_name or lang_tag in ("te-IN", "hi-IN"):
            priority = 1

        cleaned.append(
            {
                "id": vid,
                "name": name,
                "label": f"{name} ({lang_tag})" if desc == "" else f"{name} · {desc[:42]}",
                "description": desc,
                "language": raw_lang,
                "lang_tag": lang_tag,
                "gender": str(v.get("gender") or ""),
                "provider": "cartesia",
                "_priority": priority,
            }
        )

    cleaned.sort(key=lambda item: (item["_priority"], item["lang_tag"], item["name"].lower()))
    for item in cleaned:
        item.pop("_priority", None)
    return cleaned[:120]


async def list_cartesia_voices(
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch live Cartesia Voice Library voices matching te-IN/hi-IN/en-IN, cached in memory."""
    api_key = settings.cartesia_api_key.strip()
    if not api_key:
        return {
            "configured": False,
            "voices": [],
            "recommended_defaults": {},
            "cached": False,
            "error": None,
        }

    key_sig = f"{api_key[:6]}:{len(api_key)}"
    now = time.monotonic()
    if (
        not force_refresh
        and _VOICE_CACHE["key_hash"] == key_sig
        and _VOICE_CACHE["voices"]
        and (now - float(_VOICE_CACHE["fetched_at"])) < VOICE_CACHE_TTL_SECONDS
    ):
        return {
            "configured": True,
            "voices": _VOICE_CACHE["voices"],
            "recommended_defaults": _VOICE_CACHE["defaults"],
            "cached": True,
            "error": None,
        }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Cartesia-Version": settings.cartesia_api_version or "2026-08-14",
    }
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=settings.voice_http_timeout_seconds)
    try:
        resp = await client.get(CARTESIA_VOICES_URL, headers=headers, params={"limit": 100})
        if resp.status_code != 200:
            err = f"Cartesia /voices HTTP {resp.status_code}: {resp.text[:160]}"
            logger.warning("cartesia_voices_fetch_failed", error=err)
            return {
                "configured": True,
                "voices": _VOICE_CACHE["voices"] if _VOICE_CACHE["key_hash"] == key_sig else [],
                "recommended_defaults": _VOICE_CACHE["defaults"] if _VOICE_CACHE["key_hash"] == key_sig else {},
                "cached": False,
                "error": err,
            }

        payload = resp.json()
        raw_items = payload.get("data", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        voices = _filter_and_sort_voices(raw_items)
        defaults = _pick_recommended_defaults(voices)
        _VOICE_CACHE.update(
            {
                "key_hash": key_sig,
                "fetched_at": now,
                "voices": voices,
                "defaults": defaults,
                "error": None,
            }
        )
        return {
            "configured": True,
            "voices": voices,
            "recommended_defaults": defaults,
            "cached": False,
            "error": None,
        }
    except Exception as exc:
        err = f"Cartesia /voices error: {exc}"
        logger.warning("cartesia_voices_fetch_exception", error=err)
        return {
            "configured": True,
            "voices": _VOICE_CACHE["voices"] if _VOICE_CACHE["key_hash"] == key_sig else [],
            "recommended_defaults": _VOICE_CACHE["defaults"] if _VOICE_CACHE["key_hash"] == key_sig else {},
            "cached": False,
            "error": err,
        }
    finally:
        if owns_client:
            await client.aclose()


async def synthesize_cartesia_bytes(
    *,
    text: str,
    lang_code: str,
    voice_id: str,
    settings: Settings,
    call_id: str,
    speech_sample_rate: int = 24000,
    pace: float = 1.0,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[str | None, int, str | None]:
    """Call Cartesia /tts/bytes returning (base64_wav, latency_ms, error_msg)."""
    t0 = time.perf_counter()
    api_key = settings.cartesia_api_key.strip()
    if not api_key:
        return None, 0, "CARTESIA_API_KEY not configured"
    if not voice_id.strip():
        return None, 0, "No Cartesia voice_id resolved"

    cartesia_lang = _CARTESIA_LANG_MAP.get(lang_code, "en")
    clamped_speed = max(0.6, min(1.5, float(pace or 1.0)))
    target_rate = speech_sample_rate if speech_sample_rate in (8000, 16000, 22050, 24000, 44100) else 16000

    payload = {
        "model_id": settings.cartesia_tts_model or "sonic-3.6",
        "transcript": text[:2500],
        "voice": {"mode": "id", "id": voice_id.strip()},
        "language": cartesia_lang,
        "output_format": {
            "container": "wav",
            "encoding": "pcm_s16le",
            "sample_rate": target_rate,
        },
        "generation_config": {"speed": clamped_speed},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Cartesia-Version": settings.cartesia_api_version or "2026-08-14",
        "Content-Type": "application/json",
    }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=settings.voice_http_timeout_seconds)

    with tracer.start_as_current_span("voice.tts.cartesia") as span:
        span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, OpenInferenceSpanKindValues.CHAIN.value)
        span.set_attribute(SpanAttributes.SESSION_ID, call_id)
        span.set_attribute("tts.provider", "cartesia")
        span.set_attribute("tts.model", payload["model_id"])
        span.set_attribute("tts.voice_id", voice_id.strip())
        span.set_attribute("tts.language_code", cartesia_lang)
        span.set_attribute("tts.sample_rate", target_rate)

        try:
            resp = await client.post(CARTESIA_TTS_URL, headers=headers, json=payload)
            tts_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("tts_ms", tts_ms)
            if resp.status_code == 200 and resp.content:
                b64 = base64.b64encode(resp.content).decode("ascii")
                return b64, tts_ms, None

            err = f"Cartesia TTS HTTP {resp.status_code}: {resp.text[:160]}"
            span.set_attribute("tts.error", err)
            logger.warning("cartesia_tts_failed", call_id=call_id, error=err, tts_ms=tts_ms)
            return None, tts_ms, err
        except Exception as exc:
            tts_ms = int((time.perf_counter() - t0) * 1000)
            span.set_attribute("tts_ms", tts_ms)
            span.set_attribute("tts.error", str(exc))
            logger.warning("cartesia_tts_exception", call_id=call_id, error=str(exc), tts_ms=tts_ms)
            return None, tts_ms, str(exc)
        finally:
            if owns_client:
                await client.aclose()


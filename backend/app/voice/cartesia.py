"""Cartesia Sonic TTS & dynamic Voice Library discovery (Telugu, Hindi/Hinglish, and Indian English)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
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

_CARTESIA_LOCALE_MAP = {
    "te-IN": "te-IN",
    "hi-IN": "hi-IN",
    "en-IN": "en-IN",
}

# Verified Indian-accent English customer-support female UUIDs from Cartesia library
_EXTRA_INDIAN_ENGLISH_IDS = (
    "3b554273-4299-48b9-9aaf-eefd438e3941",  # Simi (Indian English Female)
    "ff1bb1a9-c582-4570-9670-5f46169d0fc8",  # Indian Customer Support Lady
)

_PREFERRED_NAMES_BY_LANG = {
    "te-IN": ["sindhu", "charan", "shanti", "vidya", "bhavani", "ramya", "deepthi", "divya", "pavan", "vikram", "sarika"],
    "hi-IN": ["rohan", "sagar", "kavita", "lavanya", "meera", "siya", "dev", "rahul", "kabir", "sana", "anika"],
    "en-IN": [
        "aarav",
        "simi",
        "indian customer support lady",
        "krishna",
        "kavita",
        "lavanya",
        "rahul",
        "dev",
        "sagar",
        "meera",
        "siya",
        "sindhu",
        "rohan",
    ],
}

_ALL_FEATURED_INDIAN_NAMES = {
    name for names in _PREFERRED_NAMES_BY_LANG.values() for name in names
}

_FOREIGN_ACCENT_MARKERS = (
    "american",
    "british",
    "australian",
    "irish",
    "scottish",
    "southern",
    "new york",
    "california",
    "texas",
    "midwest",
    "london",
    "yorkshire",
    "south african",
    "nigerian",
    "canadian",
)

_VOICE_CACHE: dict[str, Any] = {
    "key_hash": "",
    "fetched_at": 0.0,
    "voices": [],
    "voices_by_lang": {},
    "defaults": {},
    "error": None,
}


def clear_cartesia_voice_cache() -> None:
    _VOICE_CACHE["key_hash"] = ""
    _VOICE_CACHE["fetched_at"] = 0.0
    _VOICE_CACHE["voices"] = []
    _VOICE_CACHE["voices_by_lang"] = {}
    _VOICE_CACHE["defaults"] = {}
    _VOICE_CACHE["error"] = None


def _normalize_cartesia_lang_tag(raw_lang: str | None) -> str:
    val = (raw_lang or "").strip().lower()
    if val.startswith("te"):
        return "te-IN"
    if val.startswith("hi"):
        return "hi-IN"
    return "en-IN"


def _is_indian_english_candidate(v: dict[str, Any], source_query: str) -> bool:
    """Keep ONLY Indian-accent English / Indian bilingual voices; exclude US/UK/AU foreign voices."""
    raw_lang = str(v.get("language") or "").strip().lower()
    desc = str(v.get("description") or "").strip().lower()
    name = str(v.get("name") or "").strip().lower()
    combined = f"{name} {desc}"

    if raw_lang.startswith("en"):
        if any(m in desc for m in _FOREIGN_ACCENT_MARKERS) and "indian" not in combined:
            return False
        if "indian" in combined or "accented" in desc:
            return True
        if source_query in ("en-IN", "en-in-extra"):
            # Even inside en-IN / direct fetches, only trust Indian names/descriptions (avoid random US mocks)
            return "indian" in combined or "accented" in desc or any(fn in name for fn in _ALL_FEATURED_INDIAN_NAMES)
        return any(fn in name for fn in _PREFERRED_NAMES_BY_LANG["en-IN"])

    # Verified Indian Hindi/Telugu bilingual speakers work cleanly with locale='en-IN'
    if raw_lang.startswith(("hi", "te")):
        return name in {"kavita", "lavanya", "meera", "siya", "dev", "sagar", "rahul", "rohan", "sindhu", "charan", "shanti"}

    return False


def _normalize_voice_entry(v: dict[str, Any], source_query: str = "") -> dict[str, Any] | None:
    vid = str(v.get("id") or "").strip()
    if not vid:
        return None
    name = str(v.get("name") or "Cartesia Voice").strip()
    raw_lang = str(v.get("language") or "en").strip()
    desc = str(v.get("description") or "").strip()
    lower_name = name.lower()
    is_featured_name = any(fn in lower_name for fn in _ALL_FEATURED_INDIAN_NAMES)

    if raw_lang.lower().startswith("te"):
        lang_tag = "te-IN"
    elif raw_lang.lower().startswith("hi"):
        lang_tag = "hi-IN"
    elif raw_lang.lower().startswith("en") and _is_indian_english_candidate(v, source_query):
        lang_tag = "en-IN"
    else:
        return None

    return {
        "id": vid,
        "name": name,
        "label": f"{name} ({lang_tag})" if desc == "" else f"{name} · {desc[:42]}",
        "description": desc,
        "language": raw_lang,
        "lang_tag": lang_tag,
        "gender": str(v.get("gender") or ""),
        "is_featured": bool(v.get("is_featured")) or is_featured_name,
        "indian_en_capable": _is_indian_english_candidate(v, source_query),
        "provider": "cartesia",
    }


def _rank_voices_for_lang(pool: list[dict[str, Any]], lang_tag: str) -> list[dict[str, Any]]:
    pref_order = _PREFERRED_NAMES_BY_LANG.get(lang_tag, [])

    def _sort_key(item: dict[str, Any]) -> tuple[int, int, int, str]:
        lower = item["name"].lower()
        pref_idx = len(pref_order)
        for idx, pname in enumerate(pref_order):
            if pname in lower:
                pref_idx = idx
                break
        native_rank = 0 if item["lang_tag"] == lang_tag else 1
        feat_rank = 0 if item.get("is_featured") else 1
        return (native_rank, pref_idx, feat_rank, lower)

    return sorted(pool, key=_sort_key)


def _build_catalog_from_raw(
    raw_by_query: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, str]]:
    """Build combined voice list, per-language buckets (te-IN, hi-IN, en-IN Indian-only), and defaults."""
    by_id: dict[str, dict[str, Any]] = {}
    # Prefer direct en-IN / en-in-extra tags before generic queries if same ID appears twice
    ordered_queries = ["en-IN", "en-in-extra", "te", "hi"] + [
        k for k in raw_by_query.keys() if k not in ("en-IN", "en-in-extra", "te", "hi")
    ]
    for q_key in ordered_queries:
        for raw in raw_by_query.get(q_key, []):
            norm = _normalize_voice_entry(raw, source_query=q_key)
            if norm and norm["id"] not in by_id:
                by_id[norm["id"]] = norm

    all_normalized = list(by_id.values())
    voices_by_lang: dict[str, list[dict[str, Any]]] = {
        "te-IN": _rank_voices_for_lang([v for v in all_normalized if v["lang_tag"] == "te-IN"], "te-IN")[:80],
        "hi-IN": _rank_voices_for_lang([v for v in all_normalized if v["lang_tag"] == "hi-IN"], "hi-IN")[:80],
        "en-IN": _rank_voices_for_lang(
            [v for v in all_normalized if v["lang_tag"] == "en-IN" or v.get("indian_en_capable")],
            "en-IN",
        )[:80],
    }

    defaults: dict[str, str] = {}
    for lang_tag in ("te-IN", "hi-IN", "en-IN"):
        bucket = voices_by_lang.get(lang_tag) or []
        if bucket:
            defaults[lang_tag] = str(bucket[0]["id"])
        elif all_normalized:
            defaults[lang_tag] = str(all_normalized[0]["id"])

    combined: list[dict[str, Any]] = []
    seen_combined: set[str] = set()
    for lang_tag in ("te-IN", "hi-IN", "en-IN"):
        for v in voices_by_lang[lang_tag]:
            if v["id"] not in seen_combined:
                seen_combined.add(v["id"])
                combined.append({k: val for k, val in v.items() if k != "indian_en_capable"})

    sanitized_by_lang = {
        lang_tag: [{k: val for k, val in v.items() if k != "indian_en_capable"} for v in lst]
        for lang_tag, lst in voices_by_lang.items()
    }
    return combined[:240], sanitized_by_lang, defaults


async def list_cartesia_voices(
    settings: Settings,
    http_client: httpx.AsyncClient | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch live Cartesia Voice Library voices for te-IN, hi-IN, and en-IN (Indian English only)."""
    api_key = settings.cartesia_api_key.strip()
    if not api_key:
        return {
            "configured": False,
            "voices": [],
            "voices_by_lang": {"te-IN": [], "hi-IN": [], "en-IN": []},
            "recommended_defaults": {},
            "cached": False,
            "error": None,
        }

    key_sig = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    now = time.monotonic()
    if (
        not force_refresh
        and _VOICE_CACHE["key_hash"] == key_sig
        and _VOICE_CACHE["voices"]
        and _VOICE_CACHE["voices_by_lang"]
        and (now - float(_VOICE_CACHE["fetched_at"])) < VOICE_CACHE_TTL_SECONDS
    ):
        return {
            "configured": True,
            "voices": _VOICE_CACHE["voices"],
            "voices_by_lang": _VOICE_CACHE["voices_by_lang"],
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
        main_tasks = [
            client.get(CARTESIA_VOICES_URL, headers=headers, params={"limit": 100, "language": "te"}),
            client.get(CARTESIA_VOICES_URL, headers=headers, params={"limit": 100, "language": "hi"}),
            client.get(CARTESIA_VOICES_URL, headers=headers, params={"limit": 100, "language": "en-IN"}),
        ]
        extra_tasks = [
            client.get(f"{CARTESIA_VOICES_URL}/{vid}", headers=headers)
            for vid in _EXTRA_INDIAN_ENGLISH_IDS
        ]
        all_results = await asyncio.gather(*main_tasks, *extra_tasks, return_exceptions=True)
        main_responses = all_results[:3]
        extra_responses = all_results[3:]

        ok_main = [r for r in main_responses if isinstance(r, httpx.Response) and r.status_code == 200]
        if not ok_main:
            first_err = next((r for r in main_responses if isinstance(r, Exception)), None)
            if first_err is not None:
                raise first_err
            first_resp = next((r for r in main_responses if isinstance(r, httpx.Response)), None)
            err = f"Cartesia /voices HTTP {first_resp.status_code}: {first_resp.text[:120]}" if first_resp else "Cartesia /voices failed"
            logger.warning("cartesia_voices_fetch_failed", error=err)
            return {
                "configured": True,
                "voices": _VOICE_CACHE["voices"] if _VOICE_CACHE["key_hash"] == key_sig else [],
                "voices_by_lang": _VOICE_CACHE["voices_by_lang"] if _VOICE_CACHE["key_hash"] == key_sig else {"te-IN": [], "hi-IN": [], "en-IN": []},
                "recommended_defaults": _VOICE_CACHE["defaults"] if _VOICE_CACHE["key_hash"] == key_sig else {},
                "cached": False,
                "error": err,
            }

        raw_by_query: dict[str, list[dict[str, Any]]] = {}
        for q_lang, resp in zip(("te", "hi", "en-IN"), main_responses):
            if not isinstance(resp, httpx.Response) or resp.status_code != 200:
                continue
            payload = resp.json()
            raw_items = (
                payload.get("data", [])
                if isinstance(payload, dict)
                else (payload if isinstance(payload, list) else [])
            )
            raw_by_query[q_lang] = raw_items

        extra_items: list[dict[str, Any]] = []
        for eresp in extra_responses:
            if isinstance(eresp, httpx.Response) and eresp.status_code == 200:
                obj = eresp.json()
                if isinstance(obj, dict) and obj.get("id"):
                    extra_items.append(obj)
        if extra_items:
            raw_by_query["en-in-extra"] = extra_items

        voices, voices_by_lang, defaults = _build_catalog_from_raw(raw_by_query)
        _VOICE_CACHE.update(
            {
                "key_hash": key_sig,
                "fetched_at": now,
                "voices": voices,
                "voices_by_lang": voices_by_lang,
                "defaults": defaults,
                "error": None,
            }
        )
        return {
            "configured": True,
            "voices": voices,
            "voices_by_lang": voices_by_lang,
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
            "voices_by_lang": _VOICE_CACHE["voices_by_lang"] if _VOICE_CACHE["key_hash"] == key_sig else {"te-IN": [], "hi-IN": [], "en-IN": []},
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
    """Call Cartesia /tts/bytes using Indian locales (en-IN/hi-IN/te-IN) + en-IN normalization."""
    t0 = time.perf_counter()
    api_key = settings.cartesia_api_key.strip()
    if not api_key:
        return None, 0, "CARTESIA_API_KEY not configured"
    if not voice_id.strip():
        return None, 0, "No Cartesia voice_id resolved"

    # Cartesia API rejects sending 'language' and 'locale' together; use 'locale' + Indian normalization.
    cartesia_locale = _CARTESIA_LOCALE_MAP.get(lang_code, "en-IN")
    clamped_speed = max(0.6, min(1.5, float(pace or 1.0)))
    target_rate = speech_sample_rate if speech_sample_rate in (8000, 16000, 22050, 24000, 44100) else 16000

    payload = {
        "model_id": settings.cartesia_tts_model or "sonic-3.6",
        "transcript": text[:2500],
        "voice": {"mode": "id", "id": voice_id.strip()},
        "locale": cartesia_locale,
        "normalization": "en-IN",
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
        span.set_attribute("tts.locale", cartesia_locale)
        span.set_attribute("tts.normalization", "en-IN")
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

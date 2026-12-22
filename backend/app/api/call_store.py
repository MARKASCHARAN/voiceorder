"""Shared call session persistence, 3-language voice routing, and RLS-scoped snapshots."""

from __future__ import annotations

import copy
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from app.agent.tools import _fetch_order_snapshot
from app.db.pool import call_scoped_transaction, dashboard_scoped_transaction, format_paise_inr

_HINGLISH_WORDS = re.compile(
    r"\b(aur|chahiye|chahie|bhej|bhejo|bhi|daal|dal|dedo|ruko|hata|hatao|nikal|rakh|rakho|chalega|theek|thik|bilkul|abhi|sirf|bas|samajh|bolo|bolna|sun|suno|dawai|goli|goliya|kitna|kitne|kitni|kaunsa|kaunsi|haan|nahi|bhaiya|bhai|namak|cheeni|doodh|sabun|tel|patta|chota|bada|baat|karni|karna|mujhe|mera|aap|kya|hai|hain|batao|bata|dena|(?:kar|daal|dal|de|bhej|hata|nikal|rakh)\s?do)\b",
    re.IGNORECASE,
)
_TELUGU_LATIN_WORDS = re.compile(
    r"\b(kavali|pampandi|pampu|enti|anna|cheppandi|uppu|panchadara|paalu|sabbu|nune|ledhu|ledu|undi|unnayi|chalu)\b",
    re.IGNORECASE,
)
_HINDI_IN_TELUGU_SCRIPT = re.compile(
    r"(?:హిందీ|ఆతా|మేరా|సాత్|ముజే|ముఝే|చయే|చాహియే|ఆప్కే|పాస్|బతా|దేనా|క్యా|కిత్నా|కిత్నే|నహీ|భయ్యా|కరో|ఔర్|హై)"
)
_TELUGU_IN_DEVANAGARI_SCRIPT = re.compile(
    r"(?:कावालि|कावाली|पंपंडी|पम्पैंडे|चेप्पंडी|लेदु|उंदा|उन्नाया|मोत्तम)"
)

SUPPORTED_LANGUAGES = [
    {"code": "auto", "label": "Auto-Detect (Mirror Caller)"},
    {"code": "te-IN", "label": "Telugu (తెలుగు)"},
    {"code": "hi-IN", "label": "Hindi / Hinglish (हिन्दी)"},
    {"code": "en-IN", "label": "Indian English"},
]

ALLOWED_LANGUAGE_CODES = {"te-IN", "hi-IN", "en-IN"}

CURATED_BULBUL_V4_VOICES = [
    {"id": "kavitha_te_conversation", "label": "Kavitha — Telugu Conversational", "name": "Kavitha", "role": "Conversational", "description": "Telugu conversational female voice.", "lang": "te-IN"},
    {"id": "pooja_te_conversation", "label": "Pooja — Telugu Warm", "name": "Pooja", "role": "Conversational", "description": "Warm Telugu female voice.", "lang": "te-IN"},
    {"id": "tarun_te_narration", "label": "Tarun — Telugu Male", "name": "Tarun", "role": "Narration", "description": "Telugu male voice.", "lang": "te-IN"},
    {"id": "aparna_hi_customer", "label": "Aparna — Customer support", "name": "Aparna", "role": "Customer support", "description": "A professional, breathy and low female voice.", "lang": "hi-IN"},
    {"id": "chaitra_hi_customer", "label": "Chaitra — Customer support", "name": "Chaitra", "role": "Customer support", "description": "A warm and brisk female voice.", "lang": "hi-IN"},
    {"id": "sarika_hi_conversation", "label": "Sarika — Conversational", "name": "Sarika", "role": "Conversational", "description": "A friendly, low and soft-spoken female voice.", "lang": "hi-IN"},
    {"id": "amit_hi_conversational", "label": "Amit — Conversational", "name": "Amit", "role": "Conversational", "description": "A flowing male voice.", "lang": "hi-IN"},
    {"id": "ashutosh_hi_conversational", "label": "Ashutosh — Conversational", "name": "Ashutosh", "role": "Conversational", "description": "A brisk, flat and light male voice.", "lang": "hi-IN"},
    {"id": "sumit_hi_conversational", "label": "Sumit — Conversational", "name": "Sumit", "role": "Conversational", "description": "A friendly, high and hushed male voice.", "lang": "hi-IN"},
    {"id": "aayan_hi_conversational", "label": "Aayan — Conversational", "name": "Aayan", "role": "Conversational", "description": "A friendly, fast and expressive male voice.", "lang": "hi-IN"},
    {"id": "tarun_hi_sales", "label": "Tarun — Sales", "name": "Tarun", "role": "Sales", "description": "A confident, fast and expressive male voice.", "lang": "hi-IN"},
    {"id": "roopa_en_conversational", "label": "Roopa — Conversational", "name": "Roopa", "role": "Conversational", "description": "A friendly, expressive and full female voice.", "lang": "en-IN"},
    {"id": "simran_en_conversation", "label": "Simran — Conversational", "name": "Simran", "role": "Conversational", "description": "A friendly, low and expressive female voice.", "lang": "en-IN"},
    {"id": "deven_en_conversation", "label": "Deven — Conversational", "name": "Deven", "role": "Conversational", "description": "A very high, brisk and flat male voice.", "lang": "en-IN"},
    {"id": "zarina_en_conversation", "label": "Zarina — Conversational", "name": "Zarina", "role": "Conversational", "description": "A deep, full and flowing female voice.", "lang": "en-IN"},
]

ALLOWED_VOICE_IDS = {v["id"] for v in CURATED_BULBUL_V4_VOICES}
VOICES_BY_LANG = {
    lang: {v["id"] for v in CURATED_BULBUL_V4_VOICES if v["lang"] == lang}
    for lang in ALLOWED_LANGUAGE_CODES
}

DEFAULT_LANGUAGE_VOICES = {
    "te-IN": "kavitha_te_conversation",
    "hi-IN": "aparna_hi_customer",
    "en-IN": "roopa_en_conversational",
}

DEFAULT_AGENT_SETTINGS = {
    "default_language": "auto",
    "language_mode": "auto_mirror",
    "enabled_languages": ["te-IN", "hi-IN", "en-IN"],
    "tts_provider": "sarvam",
    "tts_speaker": "aparna_hi_customer",
    "language_voices": dict(DEFAULT_LANGUAGE_VOICES),
    "cartesia_voices": {},
    "custom_greetings": {},
    "tts_pace": 1.0,
    "after_hours_mode": False,
    "voice_notes": "",
    "custom_greeting": "",
}


def _normalize_cartesia_voices(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for lang, vid in raw.items():
            if lang in ALLOWED_LANGUAGE_CODES and isinstance(vid, str) and 0 < len(vid.strip()) <= 120:
                out[lang] = vid.strip()
    return out


def resolve_cartesia_voice_for_lang(
    agent_cfg: dict[str, Any],
    lang_code: str,
    recommended_defaults: dict[str, str] | None = None,
    env_default: str = "",
) -> str | None:
    """Pick saved per-language Cartesia Voice UUID, falling back to GET /voices defaults or env."""
    resolved = lang_code if lang_code in ALLOWED_LANGUAGE_CODES else "hi-IN"
    saved = (agent_cfg.get("cartesia_voices") or {}).get(resolved)
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    rec = (recommended_defaults or {}).get(resolved)
    if isinstance(rec, str) and rec.strip():
        return rec.strip()
    if env_default and env_default.strip():
        return env_default.strip()
    return None


def _normalize_language_voices(raw: Any) -> dict[str, str]:
    merged = dict(DEFAULT_LANGUAGE_VOICES)
    if isinstance(raw, dict):
        for lang, speaker in raw.items():
            if lang in ALLOWED_LANGUAGE_CODES and speaker in VOICES_BY_LANG.get(lang, set()):
                merged[lang] = speaker
    return merged


def _normalize_custom_greetings(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for lang, txt in raw.items():
            if lang in ALLOWED_LANGUAGE_CODES and isinstance(txt, str) and txt.strip():
                out[lang] = txt.strip()
    return out


def resolve_voice_for_lang(agent_cfg: dict[str, Any], lang_code: str) -> str:
    """Select the authentic bulbul:v4-flash persona mapped to lang_code (never mix English voice onto Telugu)."""
    resolved = lang_code if lang_code in ALLOWED_LANGUAGE_CODES else "hi-IN"
    lang_voices = agent_cfg.get("language_voices") or {}
    candidate = lang_voices.get(resolved)
    if candidate and candidate in VOICES_BY_LANG.get(resolved, set()):
        return candidate
    fallback_global = agent_cfg.get("tts_speaker")
    if fallback_global and fallback_global in VOICES_BY_LANG.get(resolved, set()):
        return fallback_global
    return DEFAULT_LANGUAGE_VOICES[resolved]


_AGENT_SETTINGS_CACHE_TTL_S = 60.0
_agent_settings_cache: dict[int, tuple[float, dict[str, Any]]] = {}


def invalidate_agent_settings_cache() -> None:
    """Clear the in-memory agent_settings read cache immediately after mutations."""
    _agent_settings_cache.clear()


async def get_agent_settings(pool: Any) -> dict[str, Any]:
    """Load persisted agent voice, language, personas, and greetings (with 60s in-memory TTL cache)."""
    pool_key = id(pool)
    cached = _agent_settings_cache.get(pool_key)
    now_mono = time.monotonic()
    if cached and now_mono < cached[0]:
        return copy.deepcopy(cached[1])

    try:
        async with pool.connection() as conn:
            row = await (
                await conn.execute(
                    """
                    SELECT default_language, language_mode, enabled_languages,
                           tts_provider, tts_speaker, language_voices, cartesia_voices,
                           custom_greetings, tts_pace, after_hours_mode, voice_notes, custom_greeting
                    FROM agent_settings WHERE id = 1
                    """
                )
            ).fetchone()
        if row:
            raw_enabled = row.get("enabled_languages") or ["te-IN", "hi-IN", "en-IN"]
            enabled = (
                [str(x) for x in raw_enabled if str(x) in ALLOWED_LANGUAGE_CODES]
                if isinstance(raw_enabled, list)
                else []
            )
            if not enabled:
                enabled = ["te-IN", "hi-IN", "en-IN"]
            def_lang = (
                row["default_language"]
                if row["default_language"] in {"auto", *ALLOWED_LANGUAGE_CODES}
                else "auto"
            )
            speaker = row["tts_speaker"] if row["tts_speaker"] in ALLOWED_VOICE_IDS else "aparna_hi_customer"
            provider_val = "sarvam"
            raw_mode = row["language_mode"] or "auto_mirror"
            if def_lang == "auto" and raw_mode == "fixed":
                raw_mode = "auto_mirror"
            result = {
                "default_language": def_lang,
                "language_mode": raw_mode,
                "enabled_languages": enabled,
                "tts_provider": provider_val,
                "tts_speaker": speaker,
                "language_voices": _normalize_language_voices(row.get("language_voices")),
                "cartesia_voices": _normalize_cartesia_voices(row.get("cartesia_voices")),
                "custom_greetings": _normalize_custom_greetings(row.get("custom_greetings")),
                "tts_pace": float(row["tts_pace"] or 1.0),
                "after_hours_mode": bool(row.get("after_hours_mode", False)),
                "voice_notes": row["voice_notes"] or "",
                "custom_greeting": row["custom_greeting"] or "",
            }
            _agent_settings_cache[pool_key] = (now_mono + _AGENT_SETTINGS_CACHE_TTL_S, copy.deepcopy(result))
            return result
    except Exception:
        pass
    return {
        **DEFAULT_AGENT_SETTINGS,
        "language_voices": dict(DEFAULT_LANGUAGE_VOICES),
        "cartesia_voices": {},
        "custom_greetings": {},
    }


async def update_agent_settings(
    pool: Any,
    *,
    default_language: str | None = None,
    language_mode: str | None = None,
    enabled_languages: list[str] | None = None,
    tts_provider: str | None = None,
    tts_speaker: str | None = None,
    language_voices: dict[str, str] | None = None,
    cartesia_voices: dict[str, str] | None = None,
    custom_greetings: dict[str, str] | None = None,
    tts_pace: float | None = None,
    after_hours_mode: bool | None = None,
    voice_notes: str | None = None,
    custom_greeting: str | None = None,
) -> dict[str, Any]:
    """Persist updated agent voice, 3-language settings, and per-language personas/greetings."""
    current = await get_agent_settings(pool)
    cleaned_enabled = current["enabled_languages"]
    if enabled_languages is not None:
        valid = [str(x).strip() for x in enabled_languages if str(x).strip() in ALLOWED_LANGUAGE_CODES]
        if valid:
            cleaned_enabled = list(dict.fromkeys(valid))

    candidate_def = (
        default_language if default_language is not None else current["default_language"]
    ).strip() or "auto"
    if candidate_def not in {"auto", *ALLOWED_LANGUAGE_CODES}:
        candidate_def = "auto"

    merged_voices = dict(current["language_voices"])
    if language_voices is not None:
        for lang, sp in language_voices.items():
            if lang in ALLOWED_LANGUAGE_CODES and sp in VOICES_BY_LANG.get(lang, set()):
                merged_voices[lang] = sp

    merged_cartesia = dict(current.get("cartesia_voices") or {})
    if cartesia_voices is not None:
        for lang, vid in cartesia_voices.items():
            if lang in ALLOWED_LANGUAGE_CODES:
                cleaned_vid = (vid or "").strip()
                if cleaned_vid:
                    merged_cartesia[lang] = cleaned_vid[:120]
                else:
                    merged_cartesia.pop(lang, None)

    merged_greetings = dict(current["custom_greetings"])
    if custom_greetings is not None:
        for lang, txt in custom_greetings.items():
            if lang in ALLOWED_LANGUAGE_CODES:
                cleaned_txt = (txt or "").strip()
                if cleaned_txt:
                    merged_greetings[lang] = cleaned_txt
                else:
                    merged_greetings.pop(lang, None)

    candidate_speaker = (
        tts_speaker if tts_speaker is not None else current["tts_speaker"]
    ).strip() or "aparna_hi_customer"
    if candidate_speaker not in ALLOWED_VOICE_IDS:
        candidate_speaker = "aparna_hi_customer"

    candidate_provider = "sarvam"
    candidate_mode = language_mode if language_mode in ("auto_mirror", "fixed") else current["language_mode"]
    if candidate_def == "auto" and candidate_mode == "fixed":
        candidate_mode = "auto_mirror"

    merged = {
        "default_language": candidate_def,
        "language_mode": candidate_mode,
        "enabled_languages": cleaned_enabled,
        "tts_provider": candidate_provider,
        "tts_speaker": candidate_speaker,
        "language_voices": _normalize_language_voices(merged_voices),
        "cartesia_voices": _normalize_cartesia_voices(merged_cartesia),
        "custom_greetings": _normalize_custom_greetings(merged_greetings),
        "tts_pace": max(0.5, min(2.0, float(tts_pace if tts_pace is not None else current["tts_pace"]))),
        "after_hours_mode": bool(after_hours_mode if after_hours_mode is not None else current.get("after_hours_mode", False)),
        "voice_notes": voice_notes if voice_notes is not None else current["voice_notes"],
        "custom_greeting": custom_greeting if custom_greeting is not None else current["custom_greeting"],
    }
    async with pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO agent_settings (
                id, default_language, language_mode, enabled_languages,
                tts_provider, tts_speaker, language_voices, cartesia_voices,
                custom_greetings, tts_pace, after_hours_mode, voice_notes, custom_greeting, updated_at
            )
            VALUES (
                1, %(default_language)s, %(language_mode)s, %(enabled_languages)s,
                %(tts_provider)s, %(tts_speaker)s, %(language_voices)s, %(cartesia_voices)s,
                %(custom_greetings)s, %(tts_pace)s, %(after_hours_mode)s, %(voice_notes)s, %(custom_greeting)s, NOW()
            )
            ON CONFLICT (id) DO UPDATE SET
                default_language = EXCLUDED.default_language,
                language_mode = EXCLUDED.language_mode,
                enabled_languages = EXCLUDED.enabled_languages,
                tts_provider = EXCLUDED.tts_provider,
                tts_speaker = EXCLUDED.tts_speaker,
                language_voices = EXCLUDED.language_voices,
                cartesia_voices = EXCLUDED.cartesia_voices,
                custom_greetings = EXCLUDED.custom_greetings,
                tts_pace = EXCLUDED.tts_pace,
                after_hours_mode = EXCLUDED.after_hours_mode,
                voice_notes = EXCLUDED.voice_notes,
                custom_greeting = EXCLUDED.custom_greeting,
                updated_at = NOW()
            """,
            {
                **merged,
                "enabled_languages": Jsonb(merged["enabled_languages"]),
                "language_voices": Jsonb(merged["language_voices"]),
                "cartesia_voices": Jsonb(merged["cartesia_voices"]),
                "custom_greetings": Jsonb(merged["custom_greetings"]),
            },
        )
    invalidate_agent_settings_cache()
    _agent_settings_cache[id(pool)] = (time.monotonic() + _AGENT_SETTINGS_CACHE_TTL_S, copy.deepcopy(merged))
    return merged


def resolve_stt_language_hint(
    agent_cfg: dict[str, Any],
    retailer_or_session_lang: str | None = None,
) -> str:
    """Choose Sarvam saaras:v4 language_code: always 'unknown' in multi-language auto_mirror mode."""
    del retailer_or_session_lang  # Keep retailer.preferred_lang only for initial greeting, never lock STT per turn
    default_lang = agent_cfg.get("default_language", "auto")
    lang_mode = agent_cfg.get("language_mode", "auto_mirror")
    enabled = [x for x in (agent_cfg.get("enabled_languages") or []) if x in ALLOWED_LANGUAGE_CODES]
    indic_enabled = [x for x in enabled if x != "en-IN"]

    if lang_mode == "fixed" and default_lang in ALLOWED_LANGUAGE_CODES:
        return default_lang
    if len(enabled) == 1:
        return enabled[0]
    if len(indic_enabled) == 1 and default_lang == "auto" and set(enabled) <= {indic_enabled[0], "en-IN"}:
        return indic_enabled[0]
    return "unknown"


def infer_text_language(text: str, fallback_lang: str = "hi-IN") -> str:
    """Detect Telugu, Hindi/Hinglish, or Indian English cleanly, including phonetic cross-script."""
    if len(_HINDI_IN_TELUGU_SCRIPT.findall(text)) >= 2:
        return "hi-IN"
    if _TELUGU_IN_DEVANAGARI_SCRIPT.search(text):
        return "te-IN"
    if any("\u0c00" <= ch <= "\u0c7f" for ch in text) or _TELUGU_LATIN_WORDS.search(text):
        return "te-IN"
    if any("\u0900" <= ch <= "\u097f" for ch in text) or _HINGLISH_WORDS.search(text):
        return "hi-IN"
    if text.strip():
        return "en-IN"
    return fallback_lang if fallback_lang in ALLOWED_LANGUAGE_CODES else "hi-IN"


async def get_last_confirmed_order_summary(pool: Any, retailer_id: int | None) -> str | None:
    """Read-only lookup of a retailer's latest confirmed order summary (never writes to current cart)."""
    if not retailer_id:
        return None
    try:
        async with dashboard_scoped_transaction(pool) as conn:
            order = await (
                await conn.execute(
                    """
                    SELECT id, total_paise FROM orders
                    WHERE retailer_id = %s AND status = 'confirmed'
                    ORDER BY confirmed_at DESC NULLS LAST, id DESC
                    LIMIT 1
                    """,
                    (retailer_id,),
                )
            ).fetchone()
            if not order:
                return None
            items = await (
                await conn.execute(
                    "SELECT product_label, quantity FROM order_items WHERE order_id = %s ORDER BY id ASC LIMIT 2",
                    (order["id"],),
                )
            ).fetchall()
        if not items:
            return None
        parts = [f"{it['quantity']} {it['product_label']}" for it in items]
        return ", ".join(parts)
    except Exception:
        return None


def greeting_for_retailer(
    retailer: dict[str, Any] | None,
    agent_cfg: dict[str, Any] | None = None,
    last_order_summary: str | None = None,
    direction: str = "inbound",
) -> tuple[str, str]:
    """Generate crisp, natural inbound/outbound wholesale greeting across Telugu, Hindi, or English."""
    cfg = agent_cfg or DEFAULT_AGENT_SETTINGS
    configured_lang = cfg.get("default_language", "auto")
    enabled = [x for x in (cfg.get("enabled_languages") or ["te-IN", "hi-IN", "en-IN"]) if x in ALLOWED_LANGUAGE_CODES]
    retailer_lang = (retailer or {}).get("preferred_lang")

    if configured_lang in ALLOWED_LANGUAGE_CODES:
        lang = configured_lang
    elif retailer_lang in enabled:
        lang = retailer_lang
    elif enabled:
        lang = "hi-IN" if "hi-IN" in enabled else enabled[0]
    else:
        lang = "hi-IN"

    per_lang_custom = (cfg.get("custom_greetings") or {}).get(lang, "").strip()
    if per_lang_custom:
        return per_lang_custom, lang
    custom = (cfg.get("custom_greeting") or "").strip()
    if custom:
        return custom, lang

    shop = (retailer or {}).get("shop_name", "").strip()
    contact = (retailer or {}).get("contact_name", "").strip()
    display_target = contact or shop
    is_outbound = direction == "outbound"

    if lang == "te-IN":
        if not display_target:
            return "నమస్కారం, VoiceOrder Pharma desk నుండి మాట్లాడుతున్నాను, కాల్ రికార్డ్ అవుతోంది. మీ medical shop పేరు చెబుతారా?", "te-IN"
        if is_outbound:
            return f"నమస్కారం! Pharma supply desk నుండి AI అసిస్టెంట్ మాట్లాడుతున్నాను, కాల్ రికార్డ్ అవుతోంది. {shop or display_target} కోసం ఈరోజు restock ఆర్డర్ చెబుతారా?", "te-IN"
        return f"నమస్కారం {display_target}, VoiceOrder Pharma desk — ఈ AI కాల్ రికార్డ్ అవుతోంది. ఈరోజు ఏ stock పంపాలి?", "te-IN"

    if lang == "hi-IN":
        if not display_target:
            return "नमस्ते, VoiceOrder Pharma desk से बात हो रही है, कॉल रिकॉर्ड हो रही है। आपकी medical shop का नाम बता देंगे?", "hi-IN"
        if is_outbound:
            return f"नमस्ते! Pharma supply desk से AI असिस्टेंट बोल रहा हूँ, कॉल रिकॉर्ड हो रही है। {shop or display_target} का आज का restock ऑर्डर नोट करवाएँगे?", "hi-IN"
        return f"नमस्ते {display_target}, VoiceOrder Pharma desk — यह AI कॉल रिकॉर्ड हो रही है। आज क्या stock भेजना है?", "hi-IN"

    # Indian English (en-IN)
    if not display_target:
        return "Hi, VoiceOrder Pharma desk here — this call is recorded. Which pharmacy am I speaking with?", "en-IN"
    if is_outbound:
        return f"Hi, calling from the pharma supply desk for {shop or display_target} — AI assistant, call is recorded. Ready with today's restock list?", "en-IN"
    return f"Hi {display_target}, VoiceOrder Pharma desk here — this call is recorded. What stock do you need today?", "en-IN"


def format_live_state_context_line(
    call_status: str | None,
    draft: dict[str, Any] | None,
) -> str:
    """Build compact authoritative 1-line Postgres call + cart snapshot for trailing turn context."""
    c_status = (call_status or "active").strip()
    d = draft or {}
    order_id = d.get("order_id")
    o_status = d.get("status") or "draft"
    items = d.get("items") or []
    total_inr = str(d.get("total_inr") or "₹0")
    if items:
        compact_items = ", ".join(
            f"{it['quantity']} × {it['product_label']} = {it.get('line_total_inr') or format_paise_inr(int(it.get('line_total_paise') or 0))}"
            for it in items
        )
        items_desc = f"{len(items)} ({compact_items})"
    else:
        items_desc = "0"
    return (
        f"Live DB State: call_status={c_status} | order_id={order_id if order_id is not None else 'none'} "
        f"| order_status={o_status} | items={items_desc} | total={total_inr}"
    )


async def load_live_state_context_line(
    pool: Any,
    call_id: uuid.UUID,
    order_id: int | None = None,
) -> str:
    """Fetch authoritative live call_status + active order snapshot from Postgres."""
    async with call_scoped_transaction(pool, call_id) as conn:
        sess = await (
            await conn.execute("SELECT status FROM call_sessions WHERE id = %s", (call_id,))
        ).fetchone()
        order = await (
            await conn.execute(
                """
                SELECT id FROM orders
                WHERE call_id = %s
                  AND (%s::bigint IS NULL OR id = %s)
                  AND status IN ('draft', 'awaiting_confirmation', 'human_review', 'confirmed')
                ORDER BY id DESC LIMIT 1
                """,
                (call_id, order_id, order_id),
            )
        ).fetchone()
        snapshot = await _fetch_order_snapshot(conn, order["id"], call_id=call_id) if order else None
    return format_live_state_context_line((sess or {}).get("status"), snapshot)


def build_agent_call_context(
    session: dict[str, Any],
    agent_cfg: dict[str, Any],
    turn_lang: str,
    draft: dict[str, Any] | None = None,
) -> str:
    """Build per-turn trusted runtime Call Context scoped to Telugu, Hindi/Hinglish, and English."""
    parts: list[str] = []
    if session.get("shop_name"):
        lic_no = session.get("drug_license_no") or "UNREGISTERED"
        lic_status = session.get("drug_license_status") or "PENDING"
        contact = session.get("contact_name") or ""
        contact_note = f" (contact: {contact})" if contact else ""
        parts.append(
            f"Identified chemist: {session['shop_name']}{contact_note}, phone {session.get('caller_phone')}, "
            f"Form 20B/21B DL={lic_no}, license_status={lic_status}."
        )
    else:
        parts.append("Caller is currently unidentified; ask for pharmacy name or registered phone if needed (syrups require verified Form 20B/21B).")

    parts.append(f"After-Hours Mode: {'True (pharmacist desk offline; OTC/Schedule K ordering active, Schedule H/H1 queued for morning review)' if agent_cfg.get('after_hours_mode') else 'False'}.")

    default_lang = agent_cfg.get("default_language", "auto")
    lang_mode = agent_cfg.get("language_mode", "auto_mirror")
    enabled = [x for x in (agent_cfg.get("enabled_languages") or ["te-IN", "hi-IN", "en-IN"]) if x in ALLOWED_LANGUAGE_CODES]
    if not enabled:
        enabled = ["te-IN", "hi-IN", "en-IN"]
    parts.append(f"Enabled Languages: {', '.join(enabled)}.")

    if lang_mode == "fixed" and default_lang in ALLOWED_LANGUAGE_CODES:
        parts.append(
            f"Language Mode: fixed. Target reply language: {default_lang}. ALWAYS reply in {default_lang}."
        )
    else:
        effective_turn_lang = turn_lang if turn_lang in enabled else enabled[0]
        parts.append(
            f"Language Mode: auto_mirror. Current caller utterance language detected: {effective_turn_lang}. "
            f"STRICTLY mirror this current turn's language ({effective_turn_lang}) unless the caller explicitly asked to switch/lock another language."
        )
    if draft is not None:
        parts.append(format_live_state_context_line(session.get("status"), draft))

    notes = (agent_cfg.get("voice_notes") or "").strip()
    if notes:
        parts.append(f"Custom Voice Notes from Wholesaler: {notes}")
    if session.get("last_confirmed_order"):
        parts.append(f"Previous confirmed order available via get_last_confirmed_order (read-only): {session['last_confirmed_order']}.")
    return " ".join(parts)


async def append_transcript_entries(
    pool: Any,
    call_id: uuid.UUID,
    entries: list[dict[str, Any]],
) -> None:
    """Append structured transcript entries atomically to call_sessions.transcript_json."""
    if not entries:
        return
    stamped = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for entry in entries:
        item = dict(entry)
        item.setdefault("created_at", now_iso)
        stamped.append(item)

    async with pool.connection() as conn:
        await conn.execute(
            """
            UPDATE call_sessions
            SET transcript_json = COALESCE(transcript_json, '[]'::jsonb) || %s::jsonb
            WHERE id = %s
            """,
            (Jsonb(stamped), call_id),
        )


async def abandon_open_drafts_for_call(pool: Any, call_id: uuid.UUID) -> int:
    """Transition any lingering draft/awaiting_confirmation order on this call to 'abandoned'."""
    async with call_scoped_transaction(pool, call_id) as conn:
        cur = await conn.execute(
            """
            UPDATE orders
            SET status = 'abandoned'
            WHERE call_id = %s AND status IN ('draft', 'awaiting_confirmation')
            RETURNING id
            """,
            (call_id,),
        )
        rows = await cur.fetchall()
    return len(rows)


async def load_call_bundle(pool: Any, call_id: uuid.UUID) -> dict[str, Any]:
    """Load call session snapshot and strictly RLS-scoped active order, callbacks, and events."""
    async with pool.connection() as conn:
        session = await (
            await conn.execute(
                """
                SELECT cs.*, r.shop_name, r.contact_name, r.phone AS retailer_phone,
                       r.preferred_lang, r.drug_license_no, r.drug_license_status, r.typical_items_note
                FROM call_sessions cs
                LEFT JOIN retailers r ON r.id = cs.retailer_id
                WHERE cs.id = %s
                """,
                (call_id,),
            )
        ).fetchone()
        if not session:
            raise HTTPException(status_code=404, detail="Call session not found")

        callbacks = await (
            await conn.execute(
                "SELECT * FROM callback_requests WHERE call_id = %s ORDER BY id DESC",
                (call_id,),
            )
        ).fetchall()

    async with call_scoped_transaction(pool, call_id) as conn:
        order = await (
            await conn.execute(
                "SELECT id FROM orders WHERE call_id = %s ORDER BY id DESC LIMIT 1",
                (call_id,),
            )
        ).fetchone()
        draft = await _fetch_order_snapshot(conn, order["id"], call_id=call_id) if order else None

        events = await (
            await conn.execute(
                "SELECT id, trace_id, event_type, severity, payload_json, created_at FROM call_events WHERE call_id = %s ORDER BY id ASC",
                (call_id,),
            )
        ).fetchall()

    last_confirmed_summary = await get_last_confirmed_order_summary(pool, session["retailer_id"])
    return {
        "session": {
            "id": str(session["id"]),
            "retailer_id": session["retailer_id"],
            "shop_name": session["shop_name"],
            "contact_name": session.get("contact_name") or "",
            "drug_license_no": session.get("drug_license_no") or "",
            "drug_license_status": session.get("drug_license_status") or "",
            "caller_phone": session["caller_phone"] or session["retailer_phone"],
            "last_confirmed_order": last_confirmed_summary,
            "direction": session.get("direction") or "web",
            "exotel_call_sid": session.get("exotel_call_sid"),
            "exotel_stream_sid": session.get("exotel_stream_sid"),
            "language": session["language"],
            "status": session["status"],
            "handoff_reason": session["handoff_reason"],
            "handoff_summary": session["handoff_summary_json"],
            "active_llm_provider": session["active_llm_provider"],
            "stt_failure_count": session["stt_failure_count"],
            "sim_flags": session["sim_flags_json"] or {},
            "transcript": session.get("transcript_json") or [],
            "started_at": session["started_at"].isoformat() if session["started_at"] else None,
            "ended_at": session["ended_at"].isoformat() if session["ended_at"] else None,
        },
        "draft": draft,
        "callbacks": [
            {
                "id": cb["id"],
                "preferred_time": cb["preferred_time"],
                "reason": cb["reason"],
                "status": cb["status"],
                "created_at": cb["created_at"].isoformat(),
            }
            for cb in callbacks
        ],
        "events": [
            {
                "id": ev["id"],
                "trace_id": ev["trace_id"],
                "event_type": ev["event_type"],
                "severity": ev["severity"],
                "payload": ev["payload_json"],
                "created_at": ev["created_at"].isoformat(),
            }
            for ev in events
        ],
    }

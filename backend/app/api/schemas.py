"""Pydantic v2 request and response schemas for VoiceOrder REST APIs."""

from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


class CreateCallRequest(BaseModel):
    retailer_id: int | None = None
    caller_phone: str | None = None
    language: str = "unknown"


class OutboundCallRequest(BaseModel):
    phone_number: str = Field(min_length=5, max_length=25)
    retailer_id: int | None = None
    caller_name: str | None = None


class TextTurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class SimulationFlagsRequest(BaseModel):
    force_groq_429: bool | None = None
    simulate_outage: bool | None = None
    simulate_unanswered: bool | None = None


class CallbackRequestCreate(BaseModel):
    preferred_time: str = Field(default="Within 30 minutes", max_length=120)
    reason: str = Field(default="Shopkeeper unanswered", max_length=500)


class HandoffActionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class DraftItemSetRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=0, le=500)
    confirm_clear_all: bool = False


class AgentSettingsUpdateRequest(BaseModel):
    default_language: str | None = Field(default=None, max_length=20)
    language_mode: str | None = Field(default=None, max_length=20)
    enabled_languages: list[str] | None = Field(default=None, max_length=6)
    tts_provider: str | None = Field(default=None, pattern=r"^(auto|sarvam|cartesia)$")
    tts_speaker: str | None = Field(default=None, max_length=80)
    language_voices: dict[str, str] | None = None
    cartesia_voices: dict[str, str] | None = None
    custom_greetings: dict[str, str] | None = None
    tts_pace: float | None = Field(default=None, ge=0.5, le=2.0)
    after_hours_mode: bool | None = None
    voice_notes: str | None = Field(default=None, max_length=1500)
    custom_greeting: str | None = Field(default=None, max_length=500)


class RetailerLanguageUpdateRequest(BaseModel):
    preferred_lang: str = Field(default="hi-IN", pattern=r"^(te-IN|hi-IN|en-IN)$")


class VoicePreviewRequest(BaseModel):
    language_code: str = Field(default="hi-IN", pattern=r"^(auto|te-IN|hi-IN|en-IN)$")
    tts_provider: str | None = Field(default=None, pattern=r"^(auto|sarvam|cartesia)$")
    tts_speaker: str | None = Field(default=None, max_length=80)
    cartesia_voice_id: str | None = Field(default=None, max_length=120)
    tts_pace: float = Field(default=1.0, ge=0.5, le=2.0)
    text: str | None = Field(default=None, max_length=400)


class TurnResponse(BaseModel):
    call_id: str
    user_text: str
    reply_text: str
    language_code: str
    active_provider: str
    active_model: str
    audio_base64: str | None = None
    tts_provider: str
    stt_ms: int = 0
    agent_ms: int = 0
    tts_ms: int = 0
    total_ms: int = 0
    trace_id: str | None = None
    tool_traces: list[dict[str, Any]] = Field(default_factory=list)
    fallback_events: list[dict[str, Any]] = Field(default_factory=list)
    session_status: str
    handoff_summary: dict[str, Any] | None = None
    draft: dict[str, Any] | None = None
    stt_escalated: bool = False


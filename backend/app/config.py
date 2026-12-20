"""Application settings loaded from environment variables."""

from functools import lru_cache
from urllib.parse import urlparse

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _is_configured(value: str) -> bool:
    cleaned = (value or "").strip()
    if not cleaned:
        return False
    markers = ("xxxxxxxx", "your-subdomain", "<", "changeme")
    return not any(m in cleaned.lower() for m in markers)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VoiceOrder"
    environment: str = "development"

    # PostgreSQL
    database_url: str = Field(
        default="postgresql://voiceorder:voiceorder@localhost:5432/voiceorder"
    )

    # Multi-provider LLM chain
    llm_provider_order: str = "groq,gemini,sarvam"

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    groq_base_url: str = "https://api.groq.com/openai/v1"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"

    sarvam_api_key: str = ""
    sarvam_llm_model: str = "sarvam-105b-conversations"
    sarvam_llm_base_url: str = "https://api.sarvam.ai/v1"

    # Voice pipeline (Sarvam STT + Cartesia / Sarvam TTS)
    sarvam_stt_model: str = "saaras:v4"
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_speaker: str = ""
    tts_provider: str = "auto"  # auto | cartesia | sarvam
    cartesia_api_key: str = ""
    cartesia_tts_model: str = "sonic-3.6"
    cartesia_api_version: str = "2026-08-14"
    cartesia_default_voice_id: str = ""

    # Exotel Telephony
    exotel_account_sid: str = ""
    exotel_api_key: str = ""
    exotel_api_token: str = ""
    exotel_subdomain: str = "api.exotel.com"
    exotel_exophone: str = ""
    exotel_phone_number: str = ""  # Optional alias from ProductX configs
    exotel_app_id: str = ""
    exotel_flow_url: str = ""
    exotel_sample_rate: int = 16000
    exotel_handoff_mode: str = "auto"  # auto | flow | bridge
    shopkeeper_phone: str = ""
    public_base_url: str = ""
    public_ws_url: str = ""

    # Observability
    phoenix_collector_endpoint: str = "http://localhost:6006"
    phoenix_project_name: str = "voiceorder"
    phoenix_public_url: str = "http://localhost:6006"

    # Guardrails & Rate limits
    llm_timeout_seconds: float = 8.0
    voice_http_timeout_seconds: float = 20.0
    max_tool_iterations_per_turn: int = 6
    max_tool_calls_per_call: int = 45
    rate_limit_per_ip_per_min: int = 120
    rate_limit_per_session_turns: int = 40
    db_pool_min_size: int = 2
    db_pool_max_size: int = 10

    # Lightweight security & CORS controls
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    webhook_shared_token: str = ""
    admin_api_key: str = ""

    @property
    def allowed_origins_list(self) -> list[str]:
        origins = [o.strip() for o in self.allowed_origins.split(",") if o.strip()]
        return origins or ["http://localhost:3000", "http://127.0.0.1:3000"]

    @property
    def provider_order_list(self) -> list[str]:
        return [
            p.strip().lower()
            for p in self.llm_provider_order.split(",")
            if p.strip()
        ]

    @property
    def resolved_exophone(self) -> str:
        return (self.exotel_exophone or self.exotel_phone_number).strip()

    @property
    def normalized_exotel_subdomain(self) -> str:
        cleaned = (self.exotel_subdomain or "api.exotel.com").strip()
        for prefix in ("https://", "http://"):
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix) :]
        return cleaned.strip("/") or "api.exotel.com"

    @property
    def resolved_public_base_url(self) -> str:
        raw = self.public_base_url.strip().rstrip("/")
        if not _is_configured(raw):
            return ""
        if raw.startswith("http://") or raw.startswith("https://"):
            return raw
        return f"https://{raw}"

    @property
    def resolved_public_ws_base(self) -> str:
        raw_ws = self.public_ws_url.strip().rstrip("/")
        if _is_configured(raw_ws):
            if raw_ws.startswith("https://"):
                raw_ws = "wss://" + raw_ws[len("https://") :]
            elif raw_ws.startswith("http://"):
                raw_ws = "ws://" + raw_ws[len("http://") :]
            elif not (raw_ws.startswith("wss://") or raw_ws.startswith("ws://")):
                raw_ws = f"wss://{raw_ws}"
            for suffix in ("/ws/exotel/stream", "/ws/exotel-stream", "/ws/telephony/exotel"):
                if raw_ws.endswith(suffix):
                    raw_ws = raw_ws[: -len(suffix)]
                    break
            return raw_ws.rstrip("/")
        http_base = self.resolved_public_base_url
        if not http_base:
            return ""
        parsed = urlparse(http_base)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        return f"{scheme}://{parsed.netloc}"

    @property
    def exotel_stream_wss_url(self) -> str:
        ws_base = self.resolved_public_ws_base
        if not ws_base:
            return ""
        rate = self.exotel_sample_rate if self.exotel_sample_rate in (8000, 16000, 24000) else 8000
        url = f"{ws_base}/ws/exotel/stream"
        return f"{url}?sample-rate={rate}" if rate != 8000 else url

    @property
    def exotel_passthru_url(self) -> str:
        base = self.resolved_public_base_url
        return f"{base}/api/telephony/exotel-passthru" if base else ""

    @property
    def exotel_status_callback_url(self) -> str:
        base = self.resolved_public_base_url
        return f"{base}/api/telephony/exotel-status" if base else ""

    @property
    def resolved_exotel_flow_url(self) -> str:
        if _is_configured(self.exotel_flow_url):
            return self.exotel_flow_url.strip()
        if _is_configured(self.exotel_account_sid) and _is_configured(self.exotel_app_id):
            return f"http://my.exotel.com/{self.exotel_account_sid.strip()}/exomml/start_voice/{self.exotel_app_id.strip()}"
        return ""

    @property
    def exotel_configured(self) -> bool:
        return (
            _is_configured(self.exotel_account_sid)
            and _is_configured(self.exotel_api_key)
            and _is_configured(self.exotel_api_token)
            and _is_configured(self.resolved_exophone)
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

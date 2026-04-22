"""
Centralised application settings loaded from environment variables.
All components import from here — never read os.environ directly.
"""
from functools import lru_cache
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Core
    app_env: str = "development"
    log_level: str = "INFO"
    secret_key: str = "change-me"

    # LLM
    anthropic_api_key: str
    llm_model: str = "claude-sonnet-4-20250514"
    llm_max_tokens: int = 1024

    # STT
    deepgram_api_key: str
    stt_model: str = "nova-2"
    stt_language: str = "multi"

    # TTS
    elevenlabs_api_key: str
    tts_voice_en: str = "EXAVITQu4vr4xnSDxMaL"
    tts_voice_hi: str = "pNInz6obpgDQGcFmaJgB"
    tts_voice_ta: str = "onwK4e9ZLuTAKqWW03F9"
    tts_model: str = "eleven_turbo_v2"

    # Telephony
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""
    twilio_webhook_base_url: str = "http://localhost:8000"

    # Database
    database_url: str = "postgresql://user:password@localhost:5432/voiceagent"

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    session_ttl_seconds: int = 3600
    patient_memory_ttl_seconds: int = 2592000

    # Celery
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"

    # Latency
    target_e2e_latency_ms: int = 450
    stt_timeout_ms: int = 200
    llm_timeout_ms: int = 180
    tts_timeout_ms: int = 60

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache()
def get_settings() -> Settings:
    return Settings()

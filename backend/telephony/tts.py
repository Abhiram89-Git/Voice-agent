"""
Text-to-Speech service using ElevenLabs Turbo v2.

ElevenLabs Turbo v2 is chosen for:
  - ~60ms first-chunk latency (vs ~300ms for standard)
  - High-quality multilingual synthesis
  - Streaming audio output (crucial for sub-450ms E2E)

For Hindi and Tamil we use voice IDs configured to use those languages.
The voice selection is language-driven, not hard-coded.

Output: μ-law 8kHz for Twilio compatibility.
"""
import asyncio
from typing import AsyncGenerator, Optional

import httpx

from backend.config import get_settings
from backend.utils.logger import get_logger

settings = get_settings()
log = get_logger(__name__)

# Turbo v2 streaming endpoint
_ELEVENLABS_STREAM_URL = (
    "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream"
)

VOICE_MAP = {
    "en": settings.tts_voice_en,
    "hi": settings.tts_voice_hi,
    "ta": settings.tts_voice_ta,
}


class TTSService:
    def __init__(self):
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            headers={"xi-api-key": settings.elevenlabs_api_key},
        )

    def _voice_for_language(self, language: str) -> str:
        return VOICE_MAP.get(language, VOICE_MAP["en"])

    async def synthesize_stream(
        self, text: str, language: str = "en"
    ) -> AsyncGenerator[bytes, None]:
        """
        Streams audio chunks as they arrive from ElevenLabs.
        Yields raw bytes (mp3 format from ElevenLabs).
        """
        voice_id = self._voice_for_language(language)
        url = _ELEVENLABS_STREAM_URL.format(voice_id=voice_id)

        payload = {
            "text": text,
            "model_id": settings.tts_model,  # eleven_turbo_v2
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.8,
                "style": 0.2,
                "use_speaker_boost": True,
            },
            "output_format": "ulaw_8000",  # Twilio compatible
        }

        try:
            async with self._client.stream("POST", url, json=payload) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    if chunk:
                        yield chunk
        except httpx.HTTPStatusError as e:
            log.error("tts_http_error", status=e.response.status_code, text=str(e))
        except Exception as e:
            log.error("tts_error", error=str(e))

    async def synthesize_full(self, text: str, language: str = "en") -> bytes:
        """Returns complete audio bytes (for non-streaming cases)."""
        chunks = []
        async for chunk in self.synthesize_stream(text, language):
            chunks.append(chunk)
        return b"".join(chunks)

    async def close(self):
        await self._client.aclose()


# Singleton
tts_service = TTSService()

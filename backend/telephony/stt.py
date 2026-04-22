from typing import Optional, Callable
from deepgram import DeepgramClient
from backend.config import get_settings
from backend.utils.logger import get_logger



settings = get_settings()
log = get_logger(__name__)


class STTService:
    def __init__(self):
        import os
        from dotenv import load_dotenv
        load_dotenv()
        api_key = settings.deepgram_api_key or os.environ.get("DEEPGRAM_API_KEY", "")
        self._client = DeepgramClient(api_key=api_key)
    async def create_live_session(
        self,
        on_transcript: Callable[[str, str, float], None],
        on_utterance_end: Optional[Callable] = None,
    ):
        connection = self._client.listen.asyncwebsocket.v("1")

        async def _on_message(self_conn, result, **kwargs):
            try:
                sentence = result.channel.alternatives[0].transcript
                if not sentence or not result.is_final:
                    return
                lang = getattr(result, "detected_language", None) or "en"
                confidence = result.channel.alternatives[0].confidence or 1.0
                await on_transcript(sentence, lang, confidence)
            except Exception as e:
                log.error("stt_message_error", error=str(e))

        async def _on_utterance_end(self_conn, utterance_end, **kwargs):
            if on_utterance_end:
                try:
                    await on_utterance_end()
                except Exception:
                    pass

        connection.on("Results", _on_message)
        connection.on("UtteranceEnd", _on_utterance_end)

        options = {
            "model": settings.stt_model,
            "language": "multi",
            "smart_format": True,
            "punctuate": True,
            "interim_results": False,
            "utterance_end_ms": "1000",
            "vad_events": True,
            "encoding": "mulaw",
            "sample_rate": 8000,
            "channels": 1,
        }

        started = await connection.start(options)
        if not started:
            raise RuntimeError("Failed to start Deepgram live session")

        log.info("deepgram_live_session_started")
        return connection

    async def transcribe_chunk(
        self, audio_bytes: bytes, encoding: str = "mulaw", sample_rate: int = 8000
    ) -> dict:
        try:
            payload = {"buffer": audio_bytes}
            options = {
                "model": settings.stt_model,
                "language": "multi",
                "smart_format": True,
                "punctuate": True,
                "detect_language": True,
            }
            response = await self._client.listen.asyncrest.v("1").transcribe_file(
                payload, options
            )
            result = response.results.channels[0].alternatives[0]
            lang = response.results.channels[0].detected_language or "en"
            return {"transcript": result.transcript, "language": lang, "confidence": result.confidence}
        except Exception as e:
            log.error("stt_parse_error", error=str(e))
            return {"transcript": "", "language": "en", "confidence": 0.0}


stt_service = STTService()
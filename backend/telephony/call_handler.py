"""
Twilio Media Stream WebSocket handler.

Flow:
  1. Twilio calls the webhook → returns TwiML that opens a media stream WS
  2. Twilio connects to /ws/call/{call_sid}
  3. We stream audio IN from Twilio, pipe to Deepgram STT
  4. On final transcript → VoiceAgent.process_turn()
  5. LLM response → ElevenLabs TTS → stream audio back to Twilio

Interrupt (barge-in) handling:
  - Twilio sends mark events to track playback position
  - If Deepgram detects speech while we're speaking, we send a clear event
    to Twilio to stop playback and start processing the new utterance

Reference: https://www.twilio.com/docs/voice/media-streams
"""
import asyncio
import base64
import json
import uuid
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from backend.agents.voice_agent import VoiceAgent
from backend.database import get_db
from backend.memory.manager import memory_manager
from backend.models import ConversationSession, Patient
from backend.telephony.stt import stt_service
from backend.telephony.tts import tts_service
from backend.utils.language import detect_language
from backend.utils.latency import LatencyTracker, TurnLatency, log_latency
from backend.utils.logger import get_logger
from sqlalchemy import select

log = get_logger(__name__)


class CallHandler:
    """Manages the lifecycle of a single inbound or outbound call."""

    def __init__(self, websocket: WebSocket, call_sid: str):
        self.ws = websocket
        self.call_sid = call_sid
        self.session_id = str(uuid.uuid4())
        self.patient_id: Optional[str] = None
        self.stream_sid: Optional[str] = None
        self._playing = False          # True while we're sending TTS audio
        self._interrupt_event = asyncio.Event()
        self._audio_buffer = bytearray()
        self._deepgram_conn = None
        self._tracker = LatencyTracker()

    async def run(self):
        """Main loop — receives Twilio messages and drives the pipeline."""
        log.info("call_started", call_sid=self.call_sid, session=self.session_id)

        # Resolve patient from Twilio call metadata (phone number lookup)
        async with get_db() as db:
            # Greet the patient
            await self._send_greeting(db)

        # Set up Deepgram live transcription
        self._deepgram_conn = await stt_service.create_live_session(
            on_transcript=self._on_transcript,
            on_utterance_end=self._on_utterance_end,
        )

        try:
            async for raw_message in self.ws.iter_text():
                await self._handle_twilio_message(raw_message)
        except WebSocketDisconnect:
            log.info("call_disconnected", call_sid=self.call_sid)
        finally:
            await self._cleanup()

    async def _handle_twilio_message(self, raw: str):
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return

        event = msg.get("event")

        if event == "connected":
            log.debug("twilio_connected")

        elif event == "start":
            self.stream_sid = msg["start"]["streamSid"]
            # Extract phone number for patient lookup
            phone = msg["start"].get("customParameters", {}).get("phone_number")
            if phone:
                await self._resolve_patient(phone)

        elif event == "media":
            # Decode μ-law audio payload
            payload = msg["media"]["payload"]
            audio = base64.b64decode(payload)
            self._tracker.mark("audio_received")
            # Forward to Deepgram
            if self._deepgram_conn:
                await self._deepgram_conn.send(audio)

        elif event == "mark":
            # Playback position marker — used for barge-in detection
            mark_name = msg["mark"]["name"]
            if mark_name == "tts_end":
                self._playing = False

        elif event == "stop":
            log.info("call_ended_by_twilio", call_sid=self.call_sid)

    async def _on_transcript(self, text: str, language: str, confidence: float):
        """Called by Deepgram when a final transcript is ready."""
        if not text.strip():
            return

        self._tracker.mark("stt_end")
        stt_ms = self._tracker.elapsed_ms("audio_received", "stt_end")

        log.info(
            "transcript",
            text=text,
            lang=language,
            confidence=confidence,
            stt_ms=stt_ms,
        )

        # Barge-in: if we're playing TTS, interrupt it
        if self._playing:
            await self._send_clear()
            self._playing = False
            log.info("barge_in_detected")

        # Process turn
        self._tracker.mark("llm_start")
        async with get_db() as db:
            agent = VoiceAgent(db, patient_id=self.patient_id)
            result = await agent.process_turn(
                session_id=self.session_id,
                transcript=text,
                deepgram_language=language,
            )
        self._tracker.mark("llm_end")
        llm_ms = self._tracker.elapsed_ms("llm_start", "llm_end")

        # TTS
        response_text = result["response_text"]
        detected_language = result["language"]

        self._tracker.mark("tts_start")
        await self._stream_tts(response_text, detected_language)
        self._tracker.mark("tts_end")
        tts_ms = self._tracker.elapsed_ms("tts_start", "tts_end")

        # Log full E2E
        turn_index = len(
            (await memory_manager.get_session(self.session_id)).get("history", [])
        )
        latency = TurnLatency(
            session_id=self.session_id,
            turn_index=turn_index,
            stt_ms=stt_ms,
            llm_ms=llm_ms,
            tts_ms=tts_ms,
        )
        log_latency(latency)

        # Update session latency metrics
        session = await memory_manager.get_session(self.session_id)
        metrics = session.get("latency_metrics", {})
        metrics[str(turn_index)] = latency.to_dict()
        session["latency_metrics"] = metrics
        await memory_manager.save_session(self.session_id, session)

        if result.get("session_ended"):
            await self._end_call()

    async def _on_utterance_end(self):
        log.debug("utterance_end")

    async def _stream_tts(self, text: str, language: str):
        """Streams TTS audio to Twilio in real-time."""
        self._playing = True
        chunk_count = 0

        async for audio_chunk in tts_service.synthesize_stream(text, language):
            encoded = base64.b64encode(audio_chunk).decode("utf-8")
            await self.ws.send_json({
                "event": "media",
                "streamSid": self.stream_sid,
                "media": {"payload": encoded},
            })
            chunk_count += 1

        # Send mark to detect when playback ends
        await self.ws.send_json({
            "event": "mark",
            "streamSid": self.stream_sid,
            "mark": {"name": "tts_end"},
        })

        log.debug("tts_streamed", chunks=chunk_count, language=language)

    async def _send_clear(self):
        """Sends a clear event to Twilio to stop current audio playback."""
        await self.ws.send_json({
            "event": "clear",
            "streamSid": self.stream_sid,
        })

    async def _send_greeting(self, db):
        """Sends an initial greeting when the call connects."""
        greeting = (
            "Hello! I'm Aarogya, your health assistant. "
            "I can help you book, reschedule, or cancel appointments. "
            "How can I help you today?"
        )
        # Save greeting to session
        await memory_manager.append_turn(self.session_id, "assistant", greeting)

    async def _resolve_patient(self, phone_number: str):
        """Looks up patient by phone number."""
        async with get_db() as db:
            result = await db.execute(
                select(Patient).where(Patient.phone_number == phone_number)
            )
            patient = result.scalar_one_or_none()
            if patient:
                self.patient_id = patient.id
                # Set language from patient preference
                lang = patient.preferred_language.value if patient.preferred_language else "en"
                await memory_manager.set_language(self.session_id, lang)
                log.info("patient_identified", patient_id=self.patient_id)

    async def _end_call(self):
        """Gracefully ends the call."""
        await self.ws.send_json({
            "event": "stop",
            "streamSid": self.stream_sid,
        })

    async def _cleanup(self):
        """Saves session to DB and updates patient memory."""
        if self._deepgram_conn:
            await self._deepgram_conn.finish()

        session_state = await memory_manager.get_session(self.session_id)

        if self.patient_id:
            history = session_state.get("history", [])
            summary = f"Session with {len(history)} turns. Intent: {session_state.get('current_intent', 'unknown')}"
            await memory_manager.update_patient_after_session(
                patient_id=self.patient_id,
                session_summary=summary,
                language=session_state.get("language"),
            )

        log.info(
            "call_cleanup_complete",
            session_id=self.session_id,
            turns=session_state.get("turn_count", 0),
        )

"""
Two-tier memory system backed by Redis.

Tier 1 — Session Memory (TTL: 1 hour)
    Key: session:{session_id}
    Stores: conversation history, detected language, current intent, pending
            confirmation state, partial entities gathered so far.

Tier 2 — Patient Long-Term Memory (TTL: 30 days)
    Key: patient:{patient_id}
    Stores: preferred language, appointment summary, key preferences, last
            interaction summary, total call count.

Design rationale
────────────────
• All reads/writes are O(1) hash operations — no list scans.
• LLM prompt injection pulls from both tiers via build_context_for_prompt().
• Session memory is written on every turn; patient memory is written at
  session end (and on language / preference changes).
• TTL resets on every write, so active sessions/patients never expire mid-use.
"""
import json
from datetime import datetime
from typing import Any, Optional

import redis.asyncio as aioredis

from backend.config import get_settings

settings = get_settings()


class MemoryManager:
    def __init__(self):
        self._client: Optional[aioredis.Redis] = None

    async def client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
            )
        return self._client

    # ─────────────────────────────────────────────────────────
    # Session Memory
    # ─────────────────────────────────────────────────────────

    async def get_session(self, session_id: str) -> dict:
        r = await self.client()
        raw = await r.get(f"session:{session_id}")
        if raw:
            return json.loads(raw)
        return {
            "session_id": session_id,
            "history": [],
            "language": "en",
            "current_intent": None,
            "entities": {},
            "pending_confirmation": None,
            "turn_count": 0,
            "started_at": datetime.utcnow().isoformat(),
        }

    async def save_session(self, session_id: str, state: dict) -> None:
        r = await self.client()
        state["updated_at"] = datetime.utcnow().isoformat()
        await r.set(
            f"session:{session_id}",
            json.dumps(state),
            ex=settings.session_ttl_seconds,
        )

    async def append_turn(
        self,
        session_id: str,
        role: str,
        content: str,
        latency_ms: Optional[float] = None,
    ) -> None:
        state = await self.get_session(session_id)
        turn = {
            "role": role,
            "content": content,
            "ts": datetime.utcnow().isoformat(),
        }
        if latency_ms is not None:
            turn["latency_ms"] = latency_ms
        state["history"].append(turn)
        state["turn_count"] = len(state["history"])
        await self.save_session(session_id, state)

    async def update_intent(self, session_id: str, intent: str, entities: dict) -> None:
        state = await self.get_session(session_id)
        state["current_intent"] = intent
        state["entities"].update(entities)
        await self.save_session(session_id, state)

    async def set_pending_confirmation(
        self, session_id: str, confirmation_payload: Optional[dict]
    ) -> None:
        state = await self.get_session(session_id)
        state["pending_confirmation"] = confirmation_payload
        await self.save_session(session_id, state)

    async def set_language(self, session_id: str, language: str) -> None:
        state = await self.get_session(session_id)
        state["language"] = language
        await self.save_session(session_id, state)

    # ─────────────────────────────────────────────────────────
    # Patient Long-Term Memory
    # ─────────────────────────────────────────────────────────

    async def get_patient_memory(self, patient_id: str) -> dict:
        r = await self.client()
        raw = await r.get(f"patient:{patient_id}")
        if raw:
            return json.loads(raw)
        return {
            "patient_id": patient_id,
            "preferred_language": "en",
            "name": None,
            "last_appointment": None,
            "appointment_history": [],
            "preferences": {},
            "total_calls": 0,
            "last_interaction_summary": None,
            "last_seen": None,
        }

    async def save_patient_memory(self, patient_id: str, memory: dict) -> None:
        r = await self.client()
        memory["updated_at"] = datetime.utcnow().isoformat()
        await r.set(
            f"patient:{patient_id}",
            json.dumps(memory),
            ex=settings.patient_memory_ttl_seconds,
        )

    async def update_patient_after_session(
        self,
        patient_id: str,
        session_summary: str,
        appointment_info: Optional[dict] = None,
        language: Optional[str] = None,
    ) -> None:
        memory = await self.get_patient_memory(patient_id)
        memory["total_calls"] = memory.get("total_calls", 0) + 1
        memory["last_seen"] = datetime.utcnow().isoformat()
        memory["last_interaction_summary"] = session_summary
        if language:
            memory["preferred_language"] = language
        if appointment_info:
            memory["last_appointment"] = appointment_info
            history = memory.get("appointment_history", [])
            history.append(appointment_info)
            memory["appointment_history"] = history[-10:]  # keep last 10
        await self.save_patient_memory(patient_id, memory)

    # ─────────────────────────────────────────────────────────
    # Prompt Context Builder
    # ─────────────────────────────────────────────────────────

    async def build_context_for_prompt(
        self, session_id: str, patient_id: Optional[str]
    ) -> str:
        """Returns a structured context block injected into the system prompt."""
        session = await self.get_session(session_id)

        lines = [
            "=== SESSION CONTEXT ===",
            f"Language: {session['language']}",
            f"Current intent: {session.get('current_intent', 'unknown')}",
            f"Entities gathered: {json.dumps(session.get('entities', {}))}",
        ]

        if session.get("pending_confirmation"):
            lines.append(
                f"Pending confirmation: {json.dumps(session['pending_confirmation'])}"
            )

        if patient_id:
            patient = await self.get_patient_memory(patient_id)
            lines += [
                "",
                "=== PATIENT HISTORY ===",
                f"Name: {patient.get('name', 'Unknown')}",
                f"Preferred language: {patient.get('preferred_language', 'en')}",
                f"Total past calls: {patient.get('total_calls', 0)}",
                f"Last appointment: {patient.get('last_appointment', 'None')}",
                f"Last interaction summary: {patient.get('last_interaction_summary', 'None')}",
            ]

        return "\n".join(lines)

    # ─────────────────────────────────────────────────────────
    # Health check
    # ─────────────────────────────────────────────────────────

    async def ping(self) -> bool:
        try:
            r = await self.client()
            return await r.ping()
        except Exception:
            return False


# Singleton
memory_manager = MemoryManager()

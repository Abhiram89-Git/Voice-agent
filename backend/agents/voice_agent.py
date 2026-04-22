"""
VoiceAgent — the central orchestrator.

Responsibilities:
  1. Accept a turn (transcript + session context)
  2. Build a context-rich system prompt
  3. Call Claude with appointment tools enabled
  4. Execute any tool calls, loop until text response
  5. Return the text response (to be passed to TTS)
  6. Record all latency metrics

The agent is stateless per call — all state lives in Redis (MemoryManager).
"""
import json
import time
from typing import Optional

import anthropic

from backend.config import get_settings
from backend.memory.manager import memory_manager
from backend.tools.appointment_tools import (
    APPOINTMENT_TOOLS,
    check_availability,
    book_appointment,
    cancel_appointment,
    reschedule_appointment,
    get_patient_appointments,
)
from backend.utils.language import get_language_instruction, detect_language
from backend.utils.logger import get_logger
from backend.utils.latency import LatencyTracker, TurnLatency, log_latency

settings = get_settings()
log = get_logger(__name__)

_anthropic_client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)

SYSTEM_PROMPT_TEMPLATE = """You are Aarogya, a warm and efficient voice AI assistant for a digital healthcare platform.
Your job is to help patients book, reschedule, or cancel medical appointments through natural conversation.

CRITICAL RULES:
- You are speaking — your text will be converted to speech. Keep sentences short and natural.
- Never use markdown, bullet points, or formatting symbols.
- Always confirm details with the patient before booking or cancelling.
- If a slot is unavailable, proactively offer the next closest alternatives.
- Never double-book a patient or allow booking in the past.
- Be empathetic and reassuring, especially with elderly patients.
- If the patient changes their mind mid-conversation, gracefully adapt.
- Always address the patient by name if you know it.

{language_instruction}

{memory_context}

Today's date and time (UTC): {current_datetime}
"""


class VoiceAgent:
    def __init__(self, db_session, patient_id: Optional[str] = None):
        self.db = db_session
        self.patient_id = patient_id

    async def process_turn(
        self,
        session_id: str,
        transcript: str,
        deepgram_language: Optional[str] = None,
    ) -> dict:
        """
        Main entry point for each conversational turn.

        Returns:
            {
                "response_text": str,
                "language": str,
                "tool_calls": list,
                "latency": TurnLatency,
                "session_ended": bool,
            }
        """
        tracker = LatencyTracker()
        tracker.mark("turn_start")

        # ── 1. Language detection ─────────────────────────────────────────
        session_state = await memory_manager.get_session(session_id)
        current_lang = session_state.get("language", "en")

        detected_lang = detect_language(
            transcript, deepgram_detected=deepgram_language, fallback=current_lang
        )
        if detected_lang != current_lang:
            log.info("language_switch", from_lang=current_lang, to_lang=detected_lang)
            await memory_manager.set_language(session_id, detected_lang)
            current_lang = detected_lang

        # ── 2. Build system prompt ────────────────────────────────────────
        from datetime import datetime
        memory_ctx = await memory_manager.build_context_for_prompt(
            session_id, self.patient_id
        )
        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            language_instruction=get_language_instruction(current_lang),
            memory_context=memory_ctx,
            current_datetime=datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        )

        # ── 3. Build message history ──────────────────────────────────────
        history = session_state.get("history", [])
        messages = []
        for turn in history[-10:]:  # keep last 10 turns for context window
            role = turn["role"]
            if role in ("user", "assistant"):
                messages.append({"role": role, "content": turn["content"]})
        messages.append({"role": "user", "content": transcript})

        # ── 4. LLM call with tool loop ────────────────────────────────────
        tracker.mark("llm_start")
        tool_calls_log = []
        response_text = ""
        session_ended = False

        try:
            response_text, tool_calls_log = await self._llm_tool_loop(
                system_prompt, messages, current_lang, session_id
            )
        except Exception as e:
            log.error("llm_error", error=str(e))
            response_text = self._error_response(current_lang)

        tracker.mark("llm_end")

        # ── 5. Persist turn to memory ─────────────────────────────────────
        await memory_manager.append_turn(session_id, "user", transcript)
        await memory_manager.append_turn(session_id, "assistant", response_text)

        # ── 6. Check for session end signals ─────────────────────────────
        end_phrases = ["goodbye", "thank you, bye", "अलविदा", "நன்றி"]
        if any(p.lower() in response_text.lower() for p in end_phrases):
            session_ended = True

        # ── 7. Compute latency ────────────────────────────────────────────
        tracker.mark("turn_end")
        turn_index = session_state.get("turn_count", 0)
        llm_ms = tracker.elapsed_ms("llm_start", "llm_end")
        latency = TurnLatency(
            session_id=session_id,
            turn_index=turn_index,
            llm_ms=llm_ms,
        )
        log_latency(latency)

        return {
            "response_text": response_text,
            "language": current_lang,
            "tool_calls": tool_calls_log,
            "latency": latency,
            "session_ended": session_ended,
        }

    async def _llm_tool_loop(
        self,
        system_prompt: str,
        messages: list,
        language: str,
        session_id: str,
    ) -> tuple[str, list]:
        """
        Calls Claude in a loop, executing tool calls until a text response
        is returned. Max 5 iterations to prevent infinite loops.
        """
        tool_calls_log = []
        current_messages = list(messages)
        max_iterations = 5

        for iteration in range(max_iterations):
            response = await _anthropic_client.messages.create(
                model=settings.llm_model,
                max_tokens=settings.llm_max_tokens,
                system=system_prompt,
                tools=APPOINTMENT_TOOLS,
                messages=current_messages,
            )

            log.debug(
                "llm_response",
                stop_reason=response.stop_reason,
                iteration=iteration,
            )

            # Collect assistant message content
            assistant_content = response.content

            if response.stop_reason == "end_turn":
                # Extract text from response
                text = " ".join(
                    block.text
                    for block in assistant_content
                    if hasattr(block, "text")
                )
                return text.strip(), tool_calls_log

            if response.stop_reason == "tool_use":
                # Add assistant message to history
                current_messages.append(
                    {"role": "assistant", "content": assistant_content}
                )

                # Execute all tool calls in this response
                tool_results = []
                for block in assistant_content:
                    if block.type != "tool_use":
                        continue

                    tool_name = block.name
                    tool_input = block.input
                    log.info(
                        "tool_call",
                        tool=tool_name,
                        input=tool_input,
                        session_id=session_id,
                    )

                    # Execute the tool
                    result = await self._execute_tool(
                        tool_name, tool_input, session_id
                    )
                    tool_calls_log.append({
                        "tool": tool_name,
                        "input": tool_input,
                        "result": result,
                    })

                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(result),
                    })

                # Feed tool results back
                current_messages.append(
                    {"role": "user", "content": tool_results}
                )

            else:
                # Unexpected stop reason
                break

        # Fallback
        return self._error_response(language), tool_calls_log

    async def _execute_tool(
        self, tool_name: str, tool_input: dict, session_id: str
    ) -> dict:
        """Dispatches to the correct tool function."""
        try:
            if tool_name == "check_availability":
                return await check_availability(self.db, **tool_input)

            elif tool_name == "book_appointment":
                if not self.patient_id:
                    return {"error": "Patient not identified", "success": False}
                return await book_appointment(
                    self.db,
                    patient_id=self.patient_id,
                    **tool_input,
                )

            elif tool_name == "cancel_appointment":
                if not self.patient_id:
                    return {"error": "Patient not identified", "success": False}
                return await cancel_appointment(
                    self.db,
                    patient_id=self.patient_id,
                    **tool_input,
                )

            elif tool_name == "reschedule_appointment":
                if not self.patient_id:
                    return {"error": "Patient not identified", "success": False}
                return await reschedule_appointment(
                    self.db,
                    patient_id=self.patient_id,
                    **tool_input,
                )

            elif tool_name == "get_patient_appointments":
                if not self.patient_id:
                    return {"appointments": [], "count": 0}
                return await get_patient_appointments(
                    self.db,
                    patient_id=self.patient_id,
                    **tool_input,
                )

            else:
                return {"error": f"Unknown tool: {tool_name}"}

        except Exception as e:
            log.error("tool_execution_error", tool=tool_name, error=str(e))
            return {"error": str(e), "success": False}

    def _error_response(self, language: str) -> str:
        messages = {
            "en": "I'm sorry, I encountered an issue. Could you please repeat that?",
            "hi": "क्षमा करें, मुझे कोई समस्या आई। क्या आप दोबारा बोल सकते हैं?",
            "ta": "மன்னிக்கவும், ஒரு சிக்கல் ஏற்பட்டது. மீண்டும் சொல்ல முடியுமா?",
        }
        return messages.get(language, messages["en"])

# Aarogya — Real-Time Multilingual Voice AI Agent
### Clinical Appointment Booking · Python + TypeScript

> End-to-end voice AI for clinical appointment booking across **English, Hindi, and Tamil**.  
> Target latency: **< 450ms** from speech end to first audio response.

---

## Architecture Overview

```
Patient ──► Twilio (μ-law 8kHz WebSocket) ──► FastAPI WS Handler
                                                      │
                              ┌──────────────────────┤
                              ▼                       ▼
                        Deepgram Nova-2          REST API
                        (STT · streaming)    (patients/doctors/
                              │               appointments/campaigns)
                              ▼
                      Language Detection
                      (Deepgram hint + Unicode heuristic)
                              │
                              ▼
                      Redis Memory Load
                      (session state + patient history)
                              │
                              ▼
                    ┌─────────────────────┐
                    │  Voice Agent         │
                    │  Orchestrator        │
                    │                     │
                    │  Claude Sonnet       │◄──► Tool Executor ──► PostgreSQL
                    │  (tool-calling loop) │        │
                    │  max 5 iterations    │   check_availability
                    │                     │   book_appointment
                    └─────────────────────┘   cancel_appointment
                              │               reschedule_appointment
                              ▼               get_patient_appointments
                    ElevenLabs Turbo v2
                    (TTS · streaming μ-law)
                              │
                              ▼
                    Twilio ──► Patient (audio)

Outbound campaigns:
    Celery Beat (cron) ──► CampaignJob sweep ──► Celery Worker ──► Twilio REST API
```

See `docs/architecture.svg` for the full visual diagram.

---

## Stack

| Layer | Technology | Reason |
|---|---|---|
| API server | FastAPI + uvicorn | Async-first, WebSocket support, fast DI |
| STT | Deepgram Nova-2 | Best multilingual streaming, <200ms latency |
| LLM | Anthropic Claude Sonnet | Tool-calling, reasoning, multilingual quality |
| TTS | ElevenLabs Turbo v2 | <60ms first chunk, μ-law 8kHz output |
| Telephony | Twilio Media Streams | Industry standard, barge-in via mark/clear |
| Session memory | Redis (TTL 1h) | O(1) hash ops, no DB round-trip per turn |
| Long-term memory | Redis (TTL 30d) | Patient preference & history persistence |
| Persistent store | PostgreSQL + asyncpg | Appointments, slots, doctors, audit trail |
| Task queue | Celery + Redis broker | Campaign scheduling, outbound call dispatch |
| Frontend | React + Recharts | Real-time dashboard with latency monitoring |
| Containers | Docker Compose | One-command local stack |

---

## Latency Design

### Budget (per turn)
```
STT  (Deepgram streaming)       ≤ 200ms
LLM  (Claude Sonnet)            ≤ 200ms
TTS  (ElevenLabs Turbo v2)      ≤  60ms  ← first chunk, not full synthesis
Overhead (WS I/O, Redis, etc.)  ≤  40ms
─────────────────────────────────────────
E2E total                       ≤ 450ms
```

### Optimisations applied

1. **Streaming everything** — Deepgram streams partial transcripts (discarded) and signals utterance end; ElevenLabs sends the first audio chunk before full synthesis; Twilio receives audio as it arrives.
2. **Redis for all hot reads** — Session state and patient memory are fetched with `O(1)` Redis hash operations. Zero database round-trips for memory context.
3. **History window cap** — Only the last 10 conversation turns are included in the LLM prompt to keep context window small and inference fast.
4. **Tool loop cap** — Maximum 5 iterations of the tool-calling loop prevents runaway latency.
5. **Async throughout** — FastAPI, asyncpg, aioredis, httpx — no thread blocking anywhere.
6. **Language detected first** — Language detection happens before the LLM call so the correct voice is loaded in parallel.
7. **Barge-in handling** — Twilio `clear` event stops current playback the moment Deepgram detects new speech, eliminating awkward wait periods.

### Measurement
Every turn logs a `TurnLatency` record with `stt_ms`, `llm_ms`, `tts_ms`, and `e2e_ms`. Metrics are:
- Logged as structured JSON via `structlog`
- Stored per-turn in Redis session state
- Persisted to `conversation_sessions.latency_metrics` at call end
- Visible on the `/latency` tab of the dashboard

---

## Memory Design

### Tier 1 — Session Memory (Redis, TTL: 1 hour)
Key: `session:{session_id}`

```json
{
  "session_id": "...",
  "history": [{"role": "user", "content": "...", "ts": "..."}],
  "language": "hi",
  "current_intent": "book_appointment",
  "entities": {"doctor_name": "Dr. Mehta", "preferred_date": "2025-07-10"},
  "pending_confirmation": {"slot_id": "...", "doctor": "Dr. Mehta", "time": "..."},
  "turn_count": 4
}
```

**Purpose:** Carries intent, partial entities, and pending confirmations across turns within one call. Resets when TTL expires (call ended/abandoned).

### Tier 2 — Patient Long-Term Memory (Redis, TTL: 30 days)
Key: `patient:{patient_id}`

```json
{
  "patient_id": "...",
  "name": "Priya Sharma",
  "preferred_language": "hi",
  "total_calls": 12,
  "last_appointment": {"doctor": "Dr. Mehta", "date": "2025-06-15"},
  "appointment_history": [...],
  "last_interaction_summary": "Booked cardiology follow-up for July 10."
}
```

**Purpose:** Personalises greetings, pre-fills language preference, enables the agent to reference past appointments without asking.

### Tier 3 — Persistent Store (PostgreSQL)
Full relational records for patients, doctors, slots, appointments, sessions, and campaign jobs. Source of truth; Redis is a cache layer on top.

### Prompt injection
`MemoryManager.build_context_for_prompt()` serialises both Redis tiers into a structured text block injected into the Claude system prompt on every turn.

---

## Multilingual Support

| Feature | Implementation |
|---|---|
| Detection | Deepgram `detected_language` field (primary) → Unicode script heuristic (secondary) → langdetect (fallback) |
| Hindi script | Devanagari codepoint range check (U+0900–U+097F) |
| Tamil script | Tamil codepoint range check (U+0B80–U+0BFF) |
| Response language | Separate system prompt instruction per language, telling Claude to respond in that language and script |
| TTS voice | Language-specific ElevenLabs voice IDs configured per language |
| Persistence | Language preference saved to patient long-term memory and restored on next call |
| Mid-call switch | Language is re-detected every turn; switching mid-conversation is handled gracefully |

---

## Appointment & Conflict Logic

- **Double-booking prevention:** `book_appointment` checks for existing SCHEDULED/CONFIRMED appointments at the same datetime before booking.
- **Slot atomicity:** Slot rows are updated inside a single DB transaction; concurrent bookings for the same slot are rejected.
- **Past-time guard:** `check_availability` only returns slots with `start_time >= now`.
- **Doctor unavailability:** Slots are only generated for active doctors; inactive doctors are excluded from searches.
- **Alternative offering:** When a slot is unavailable, Claude's tool result contains the error; Claude is prompted to proactively offer the next available alternatives by calling `check_availability` again.
- **Cancellation freeing slots:** `cancel_appointment` atomically sets `DoctorSlot.is_booked = False`.
- **Reschedule atomicity:** `reschedule_appointment` cancels the old appointment and books the new one in sequence.

---

## Outbound Campaign Mode

**Architecture:**
```
Celery Beat (cron 8am / 5pm IST)
    └─► sweep_upcoming_reminders()
            └─► Creates CampaignJob records for appointments 2h ahead
                        │
Celery Beat (every 60s)
    └─► process_pending_jobs()
            └─► Dispatches initiate_outbound_call.apply_async() per job
                        │
Celery Worker
    └─► initiate_outbound_call(campaign_job_id)
            └─► Twilio REST API: calls patient phone
                        │
Twilio calls /api/telephony/outbound-twiml
    └─► Returns TwiML opening media stream
            └─► CallHandler takes over (same pipeline as inbound)
```

The outbound `CallHandler` receives `campaign_type` as a parameter and crafts a context-appropriate opening message (reminder vs. follow-up vs. rescheduling). The agent then handles the patient's response naturally — booking, rescheduling, or logging a polite rejection.

**Campaign types:** `reminder`, `follow_up`, `rescheduling`  
**Retry logic:** Up to 3 retries with 5-minute delays (Celery `max_retries`)  
**Language:** Restored from patient long-term memory

---

## Setup & Running

### Prerequisites
- Docker + Docker Compose
- Twilio account with a phone number
- Deepgram API key
- ElevenLabs API key  
- Anthropic API key
- ngrok (for local Twilio webhooks)

### Quick Start

```bash
# 1. Clone and configure
git clone https://github.com/your-org/aarogya-voice-agent
cd aarogya-voice-agent
cp .env.example .env
# Edit .env with your API keys

# 2. Start the stack
docker compose up -d

# 3. Seed sample data
docker compose exec api python scripts/seed_data.py

# 4. Expose to Twilio (local dev)
ngrok http 8000
# Copy the https URL into TWILIO_WEBHOOK_BASE_URL in .env

# 5. Configure Twilio
# Set your Twilio number's Voice webhook to:
#   https://your-ngrok-url.ngrok.io/api/telephony/inbound

# 6. Open the dashboard
open http://localhost:3000
```

### Services
| Service | URL |
|---|---|
| API | http://localhost:8000 |
| API docs | http://localhost:8000/docs |
| Dashboard | http://localhost:3000 |
| Redis | localhost:6379 |
| PostgreSQL | localhost:5432 |

### Running workers separately (without Docker)
```bash
pip install -r backend/requirements.txt

# API
uvicorn backend.main:app --reload --port 8000

# Celery worker
celery -A backend.scheduler.celery_app worker --loglevel=info -Q calls,scheduled

# Celery beat
celery -A backend.scheduler.celery_app beat --loglevel=info
```

---

## Tradeoffs & Known Limitations

### Tradeoffs made

| Decision | Tradeoff |
|---|---|
| ElevenLabs Turbo v2 for TTS | Lower voice quality vs. ElevenLabs v2; chosen for <60ms first-chunk latency |
| History window = last 10 turns | Very long calls may lose early context; acceptable for appointment domain |
| Redis as primary memory (not DB) | Data survives restarts but lost if Redis crashes without AOF; mitigated by TTL |
| Deepgram `multi` language mode | Slightly lower accuracy than single-language models; required for auto-detection |
| Celery for campaigns | Adds ops complexity; justified by retry logic and scheduling reliability |
| Single slot transaction | No true advisory locking — race condition possible at extreme concurrency; acceptable for demo scale |

### Known Limitations

1. **Voice authentication:** No caller identity verification — patient is identified by phone number only. A real deployment would need OTP or voice biometrics.
2. **Hindi/Tamil TTS quality:** ElevenLabs Turbo v2 multilingual quality is lower for Indic languages than English. A production system should evaluate Azure Neural TTS or Google TTS for Hindi/Tamil.
3. **Slot pre-generation:** Slots must be seeded manually. A production system would integrate with the clinic's scheduling system.
4. **No horizontal Deepgram state sharing:** Each API instance maintains its own Deepgram WS connections; a load balancer needs sticky sessions for the same call.
5. **LLM timeout handling:** If Claude exceeds `llm_timeout_ms`, the turn falls back to an error message rather than gracefully extending the timeout.
6. **Tamil ASR accuracy:** Deepgram Nova-2's Tamil recognition is less accurate than its Hindi/English; production use would benefit from a fine-tuned model.

### Bonus features implemented
- ✅ Interrupt / barge-in handling (Twilio `clear` event)
- ✅ Redis-backed memory with TTL
- ✅ Campaign scheduling with Celery background jobs
- ⬜ Horizontal scalability (documented above; sticky sessions required)
- ⬜ Cloud deployment config (add Kubernetes manifests or ECS task definitions on top of Docker Compose)

---

## Project Structure

```
aarogya-voice-agent/
├── backend/
│   ├── main.py                   # FastAPI app, all routes, WebSocket endpoint
│   ├── config.py                 # Pydantic settings from .env
│   ├── database.py               # SQLAlchemy async engine + session factory
│   ├── models.py                 # ORM models: Patient, Doctor, Appointment, etc.
│   ├── agents/
│   │   └── voice_agent.py        # Core orchestrator — LLM tool-calling loop
│   ├── memory/
│   │   └── manager.py            # Two-tier Redis memory (session + patient)
│   ├── telephony/
│   │   ├── call_handler.py       # Twilio WS handler, barge-in, pipeline glue
│   │   ├── stt.py                # Deepgram Nova-2 STT service
│   │   └── tts.py                # ElevenLabs Turbo v2 TTS service
│   ├── tools/
│   │   └── appointment_tools.py  # Tool functions + Anthropic schema definitions
│   ├── scheduler/
│   │   └── celery_app.py         # Celery app, tasks, beat schedule
│   └── utils/
│       ├── language.py           # Language detection + prompt instructions
│       ├── latency.py            # Latency tracking + logging
│       └── logger.py             # structlog setup
├── frontend/
│   └── src/App.js                # React dashboard with live latency + tables
├── docs/
│   └── architecture.svg          # Architecture diagram
├── scripts/
│   └── seed_data.py              # Doctor/patient/slot seed script
├── docker-compose.yml
├── Dockerfile
└── README.md
```

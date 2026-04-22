"""
FastAPI application entry point.

Routes:
  GET  /health                          — liveness probe
  POST /api/telephony/inbound           — Twilio inbound TwiML
  POST /api/telephony/outbound-twiml    — Twilio outbound campaign TwiML
  POST /api/telephony/call-status       — Twilio call status callback
  WS   /ws/call/{call_sid}              — Twilio media stream WebSocket
  POST /api/appointments/               — REST: create appointment
  GET  /api/appointments/{patient_id}   — REST: list appointments
  POST /api/patients/                   — REST: create patient
  GET  /api/patients/{phone}            — REST: lookup patient
  POST /api/campaigns/                  — REST: schedule campaign job
  GET  /metrics                         — Prometheus metrics

Startup: initialise DB tables, check Redis connectivity.
"""
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from fastapi import (
    FastAPI, WebSocket, WebSocketDisconnect, Depends,
    HTTPException, Request, Response
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from backend.config import get_settings
from backend.database import init_db, get_db_dep
from backend.memory.manager import memory_manager
from backend.models import (
    Patient, Appointment, AppointmentStatus, CampaignJob,
    CampaignType, Language, Doctor, DoctorSlot
)
from backend.telephony.call_handler import CallHandler
from backend.utils.logger import get_logger, setup_logging

settings = get_settings()
log = get_logger(__name__)


# ─── Lifespan ────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    log.info("starting_voice_agent_api", env=settings.app_env)

    await init_db()
    log.info("database_initialised")

    redis_ok = await memory_manager.ping()
    log.info("redis_health", ok=redis_ok)

    yield

    log.info("shutting_down")


# ─── App ──────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Voice Agent API",
    description="Real-time multilingual voice AI for clinical appointment booking",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─── Health ──────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    redis_ok = await memory_manager.ping()
    return {
        "status": "ok",
        "redis": redis_ok,
        "timestamp": datetime.utcnow().isoformat(),
        "version": "1.0.0",
    }


# ─── Twilio Webhooks ─────────────────────────────────────────────────────────

@app.post("/api/telephony/inbound", response_class=PlainTextResponse)
async def inbound_twiml(request: Request):
    """
    Returns TwiML that instructs Twilio to open a media stream
    and connect it to our WebSocket endpoint.
    """
    form = await request.form()
    call_sid = form.get("CallSid", "unknown")
    from_number = form.get("From", "")

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="wss://{request.headers.get('host', 'localhost')}/ws/call/{call_sid}">
      <Parameter name="phone_number" value="{from_number}"/>
    </Stream>
  </Connect>
</Response>"""
    log.info("inbound_call", call_sid=call_sid, from_number=from_number)
    return PlainTextResponse(content=twiml, media_type="application/xml")


@app.post("/api/telephony/outbound-twiml", response_class=PlainTextResponse)
async def outbound_twiml(
    request: Request,
    campaign_job_id: Optional[str] = None,
    patient_id: Optional[str] = None,
    campaign_type: Optional[str] = None,
):
    """TwiML for outbound campaign calls."""
    call_sid = (await request.form()).get("CallSid", "unknown")

    twiml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="wss://{request.headers.get('host', 'localhost')}/ws/call/{call_sid}">
      <Parameter name="phone_number" value=""/>
      <Parameter name="patient_id" value="{patient_id or ''}"/>
      <Parameter name="campaign_job_id" value="{campaign_job_id or ''}"/>
      <Parameter name="campaign_type" value="{campaign_type or 'reminder'}"/>
    </Stream>
  </Connect>
</Response>"""
    return PlainTextResponse(content=twiml, media_type="application/xml")


@app.post("/api/telephony/call-status")
async def call_status_callback(request: Request):
    """Twilio call status webhook."""
    form = await request.form()
    log.info(
        "call_status",
        call_sid=form.get("CallSid"),
        status=form.get("CallStatus"),
        duration=form.get("CallDuration"),
    )
    return Response(status_code=204)


# ─── WebSocket — Twilio Media Stream ─────────────────────────────────────────

@app.websocket("/ws/call/{call_sid}")
async def websocket_call(websocket: WebSocket, call_sid: str):
    await websocket.accept()
    handler = CallHandler(websocket, call_sid)
    await handler.run()


# ─── Patient REST API ─────────────────────────────────────────────────────────

class PatientCreate(BaseModel):
    phone_number: str
    name: Optional[str] = None
    preferred_language: str = "en"
    date_of_birth: Optional[datetime] = None
    medical_notes: Optional[str] = None


@app.post("/api/patients/")
async def create_patient(
    body: PatientCreate, db: AsyncSession = Depends(get_db_dep)
):
    existing = await db.execute(
        select(Patient).where(Patient.phone_number == body.phone_number)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Phone number already registered")

    patient = Patient(
        phone_number=body.phone_number,
        name=body.name,
        preferred_language=Language(body.preferred_language),
        date_of_birth=body.date_of_birth,
        medical_notes=body.medical_notes,
    )
    db.add(patient)
    await db.flush()
    await db.refresh(patient)
    return {"id": patient.id, "name": patient.name, "phone": patient.phone_number}


@app.get("/api/patients/{phone_number}")
async def get_patient(phone_number: str, db: AsyncSession = Depends(get_db_dep)):
    result = await db.execute(
        select(Patient).where(Patient.phone_number == phone_number)
    )
    patient = result.scalar_one_or_none()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    return {
        "id": patient.id,
        "name": patient.name,
        "phone": patient.phone_number,
        "preferred_language": patient.preferred_language.value,
    }


# ─── Doctor REST API ──────────────────────────────────────────────────────────

class DoctorCreate(BaseModel):
    name: str
    specialisation: str
    consultation_duration_minutes: int = 30
    available_languages: list[str] = ["en"]


@app.post("/api/doctors/")
async def create_doctor(
    body: DoctorCreate, db: AsyncSession = Depends(get_db_dep)
):
    doctor = Doctor(**body.dict())
    db.add(doctor)
    await db.flush()
    await db.refresh(doctor)
    return {"id": doctor.id, "name": doctor.name, "specialisation": doctor.specialisation}


@app.get("/api/doctors/")
async def list_doctors(db: AsyncSession = Depends(get_db_dep)):
    result = await db.execute(select(Doctor).where(Doctor.is_active == True))
    doctors = result.scalars().all()
    return [
        {"id": d.id, "name": d.name, "specialisation": d.specialisation}
        for d in doctors
    ]


# ─── Slot seeding ────────────────────────────────────────────────────────────

class SeedSlotsRequest(BaseModel):
    doctor_id: str
    start_date: str   # YYYY-MM-DD
    end_date: str
    start_hour: int = 9
    end_hour: int = 17
    slot_duration_minutes: int = 30


@app.post("/api/doctors/seed-slots")
async def seed_slots(body: SeedSlotsRequest, db: AsyncSession = Depends(get_db_dep)):
    """Seeds time slots for a doctor over a date range."""
    from datetime import date, timedelta as td
    start = datetime.strptime(body.start_date, "%Y-%m-%d")
    end = datetime.strptime(body.end_date, "%Y-%m-%d")
    created = 0
    current = start
    while current <= end:
        if current.weekday() < 5:  # Mon–Fri
            slot_time = current.replace(hour=body.start_hour, minute=0)
            while slot_time.hour < body.end_hour:
                slot = DoctorSlot(
                    doctor_id=body.doctor_id,
                    start_time=slot_time,
                    end_time=slot_time + td(minutes=body.slot_duration_minutes),
                )
                db.add(slot)
                slot_time += td(minutes=body.slot_duration_minutes)
                created += 1
        current += td(days=1)
    return {"slots_created": created}


# ─── Appointment REST API ─────────────────────────────────────────────────────

@app.get("/api/appointments/{patient_id}")
async def list_appointments(
    patient_id: str, db: AsyncSession = Depends(get_db_dep)
):
    result = await db.execute(
        select(Appointment)
        .where(Appointment.patient_id == patient_id)
        .order_by(Appointment.scheduled_at.desc())
        .limit(20)
    )
    appointments = result.scalars().all()
    return [
        {
            "id": a.id,
            "scheduled_at": a.scheduled_at.isoformat(),
            "status": a.status.value,
            "doctor_id": a.doctor_id,
            "reason": a.reason,
        }
        for a in appointments
    ]


# ─── Campaign REST API ────────────────────────────────────────────────────────

class CampaignJobCreate(BaseModel):
    patient_id: str
    appointment_id: Optional[str] = None
    campaign_type: str = "reminder"
    scheduled_at: datetime


@app.post("/api/campaigns/")
async def create_campaign_job(
    body: CampaignJobCreate, db: AsyncSession = Depends(get_db_dep)
):
    job = CampaignJob(
        patient_id=body.patient_id,
        appointment_id=body.appointment_id,
        campaign_type=CampaignType(body.campaign_type),
        scheduled_at=body.scheduled_at,
    )
    db.add(job)
    await db.flush()
    await db.refresh(job)
    return {"id": job.id, "status": job.status.value, "scheduled_at": job.scheduled_at.isoformat()}


# ─── Session memory API (for dashboard) ──────────────────────────────────────

@app.get("/api/sessions/{session_id}/memory")
async def get_session_memory(session_id: str):
    state = await memory_manager.get_session(session_id)
    return state


@app.get("/api/patients/{patient_id}/memory")
async def get_patient_memory(patient_id: str):
    memory = await memory_manager.get_patient_memory(patient_id)
    return memory

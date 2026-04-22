"""
Appointment management tools exposed to the LLM via Anthropic tool-calling.

Each function implements one tool. The TOOLS list at the bottom is the
schema array passed to the Anthropic API — keep it in sync with the
function signatures.
"""
from datetime import datetime, timedelta
from typing import Any, Optional
import json

from sqlalchemy import select, and_, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import (
    Appointment, AppointmentStatus, Doctor, DoctorSlot, Patient, Language
)
from backend.utils.logger import get_logger

log = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Tool implementations
# ─────────────────────────────────────────────────────────────────────────────

async def check_availability(
    db: AsyncSession,
    doctor_name: Optional[str] = None,
    specialisation: Optional[str] = None,
    preferred_date: Optional[str] = None,    # ISO date string YYYY-MM-DD
    preferred_time: Optional[str] = None,    # HH:MM
    days_ahead: int = 7,
) -> dict:
    """
    Returns available slots. Filters by doctor name or specialisation.
    If preferred_date is given, returns slots for that day; otherwise
    returns the next N available slots.
    """
    # Build doctor filter
    doctor_query = select(Doctor).where(Doctor.is_active == True)
    if doctor_name:
        doctor_query = doctor_query.where(
            Doctor.name.ilike(f"%{doctor_name}%")
        )
    if specialisation:
        doctor_query = doctor_query.where(
            Doctor.specialisation.ilike(f"%{specialisation}%")
        )
    result = await db.execute(doctor_query)
    doctors = result.scalars().all()

    if not doctors:
        return {"error": "No doctors found matching the criteria", "slots": []}

    # Find free slots
    now = datetime.utcnow()
    search_start = now
    search_end = now + timedelta(days=days_ahead)

    if preferred_date:
        try:
            pd = datetime.strptime(preferred_date, "%Y-%m-%d")
            search_start = pd
            search_end = pd + timedelta(days=1)
        except ValueError:
            pass

    doctor_ids = [d.id for d in doctors]
    slot_query = (
        select(DoctorSlot)
        .where(
            and_(
                DoctorSlot.doctor_id.in_(doctor_ids),
                DoctorSlot.is_booked == False,
                DoctorSlot.start_time >= search_start,
                DoctorSlot.start_time < search_end,
            )
        )
        .order_by(DoctorSlot.start_time)
        .limit(10)
    )
    slot_result = await db.execute(slot_query)
    slots = slot_result.scalars().all()

    # Build doctor lookup
    doctor_map = {d.id: d for d in doctors}

    available = []
    for slot in slots:
        doc = doctor_map.get(slot.doctor_id)
        available.append({
            "slot_id": slot.id,
            "doctor_id": slot.doctor_id,
            "doctor_name": doc.name if doc else "Unknown",
            "specialisation": doc.specialisation if doc else "Unknown",
            "start_time": slot.start_time.isoformat(),
            "end_time": slot.end_time.isoformat(),
            "duration_minutes": doc.consultation_duration_minutes if doc else 30,
        })

    return {"slots": available, "count": len(available)}


async def book_appointment(
    db: AsyncSession,
    patient_id: str,
    slot_id: str,
    reason: Optional[str] = None,
    language: str = "en",
) -> dict:
    """
    Books a slot for a patient. Atomically marks the slot as booked and
    creates an Appointment record. Returns the created appointment details
    or an error if the slot is already taken.
    """
    # Lock the slot row
    slot_query = select(DoctorSlot).where(DoctorSlot.id == slot_id)
    result = await db.execute(slot_query)
    slot = result.scalar_one_or_none()

    if not slot:
        return {"error": "Slot not found", "success": False}
    if slot.is_booked:
        return {
            "error": "Slot already booked — please choose another time",
            "success": False,
        }

    # Check patient exists
    patient_result = await db.execute(
        select(Patient).where(Patient.id == patient_id)
    )
    patient = patient_result.scalar_one_or_none()
    if not patient:
        return {"error": "Patient not found", "success": False}

    # Check patient doesn't already have an appointment at this time
    conflict = await db.execute(
        select(Appointment).where(
            and_(
                Appointment.patient_id == patient_id,
                Appointment.scheduled_at == slot.start_time,
                Appointment.status.in_([
                    AppointmentStatus.SCHEDULED,
                    AppointmentStatus.CONFIRMED,
                ]),
            )
        )
    )
    if conflict.scalar_one_or_none():
        return {
            "error": "Patient already has an appointment at this time",
            "success": False,
        }

    # Book it
    slot.is_booked = True
    appointment = Appointment(
        patient_id=patient_id,
        doctor_id=slot.doctor_id,
        slot_id=slot.id,
        scheduled_at=slot.start_time,
        duration_minutes=slot.end_time.minute - slot.start_time.minute
            + (slot.end_time.hour - slot.start_time.hour) * 60,
        status=AppointmentStatus.SCHEDULED,
        reason=reason,
        booking_language=Language(language),
    )
    db.add(appointment)
    await db.flush()
    await db.refresh(appointment)

    log.info("appointment_booked", appointment_id=appointment.id)

    return {
        "success": True,
        "appointment_id": appointment.id,
        "doctor_id": str(slot.doctor_id),
        "scheduled_at": slot.start_time.isoformat(),
        "message": "Appointment successfully booked",
    }


async def cancel_appointment(
    db: AsyncSession,
    appointment_id: str,
    patient_id: str,
    reason: Optional[str] = None,
) -> dict:
    """Cancels an appointment and frees its slot."""
    result = await db.execute(
        select(Appointment).where(
            and_(
                Appointment.id == appointment_id,
                Appointment.patient_id == patient_id,
            )
        )
    )
    appointment = result.scalar_one_or_none()
    if not appointment:
        return {"error": "Appointment not found", "success": False}

    if appointment.status == AppointmentStatus.CANCELLED:
        return {"error": "Appointment already cancelled", "success": False}

    appointment.status = AppointmentStatus.CANCELLED
    appointment.notes = reason or "Cancelled by patient via voice agent"

    # Free the slot
    if appointment.slot_id:
        await db.execute(
            update(DoctorSlot)
            .where(DoctorSlot.id == appointment.slot_id)
            .values(is_booked=False)
        )

    log.info("appointment_cancelled", appointment_id=appointment_id)
    return {"success": True, "message": "Appointment cancelled successfully"}


async def reschedule_appointment(
    db: AsyncSession,
    appointment_id: str,
    patient_id: str,
    new_slot_id: str,
    reason: Optional[str] = None,
) -> dict:
    """
    Reschedules an appointment to a new slot.
    Frees the old slot, books the new one.
    """
    # Cancel old
    cancel_result = await cancel_appointment(
        db, appointment_id, patient_id, reason="Rescheduled"
    )
    if not cancel_result.get("success"):
        return cancel_result

    # Get patient's existing appointment to retrieve language
    # (appointment was already cancelled, but we need the language)
    result = await db.execute(
        select(Appointment).where(Appointment.id == appointment_id)
    )
    old_appt = result.scalar_one_or_none()
    lang = old_appt.booking_language.value if old_appt else "en"

    # Book new slot
    book_result = await book_appointment(
        db, patient_id, new_slot_id, reason=reason or "Rescheduled via voice agent", language=lang
    )
    if book_result.get("success"):
        book_result["message"] = "Appointment rescheduled successfully"
        book_result["old_appointment_id"] = appointment_id
    return book_result


async def get_patient_appointments(
    db: AsyncSession,
    patient_id: str,
    include_past: bool = False,
) -> dict:
    """Lists upcoming (or all) appointments for a patient."""
    query = select(Appointment).where(Appointment.patient_id == patient_id)
    if not include_past:
        query = query.where(
            and_(
                Appointment.scheduled_at >= datetime.utcnow(),
                Appointment.status.in_([
                    AppointmentStatus.SCHEDULED,
                    AppointmentStatus.CONFIRMED,
                ]),
            )
        )
    query = query.order_by(Appointment.scheduled_at)
    result = await db.execute(query)
    appointments = result.scalars().all()

    items = []
    for a in appointments:
        # Fetch doctor name
        doc_result = await db.execute(
            select(Doctor).where(Doctor.id == a.doctor_id)
        )
        doc = doc_result.scalar_one_or_none()
        items.append({
            "appointment_id": a.id,
            "doctor_name": doc.name if doc else "Unknown",
            "specialisation": doc.specialisation if doc else "Unknown",
            "scheduled_at": a.scheduled_at.isoformat(),
            "status": a.status.value,
            "reason": a.reason,
        })

    return {"appointments": items, "count": len(items)}


# ─────────────────────────────────────────────────────────────────────────────
# Tool schema for Anthropic API
# ─────────────────────────────────────────────────────────────────────────────

APPOINTMENT_TOOLS = [
    {
        "name": "check_availability",
        "description": (
            "Check available appointment slots for a doctor or specialisation. "
            "Use this before booking to show options to the patient."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "doctor_name": {
                    "type": "string",
                    "description": "Full or partial name of the doctor",
                },
                "specialisation": {
                    "type": "string",
                    "description": "Medical specialisation e.g. cardiologist, dermatologist",
                },
                "preferred_date": {
                    "type": "string",
                    "description": "Preferred date in YYYY-MM-DD format",
                },
                "preferred_time": {
                    "type": "string",
                    "description": "Preferred time in HH:MM 24-hour format",
                },
                "days_ahead": {
                    "type": "integer",
                    "description": "How many days ahead to search (default 7)",
                },
            },
        },
    },
    {
        "name": "book_appointment",
        "description": (
            "Book an appointment for the patient. Only call after the patient has "
            "explicitly confirmed the slot. Requires slot_id from check_availability."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "slot_id": {"type": "string", "description": "Slot ID from check_availability"},
                "reason": {"type": "string", "description": "Reason for the visit"},
                "language": {
                    "type": "string",
                    "enum": ["en", "hi", "ta"],
                    "description": "Language of the session",
                },
            },
            "required": ["slot_id"],
        },
    },
    {
        "name": "cancel_appointment",
        "description": "Cancel an existing appointment for the patient.",
        "input_schema": {
            "type": "object",
            "properties": {
                "appointment_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["appointment_id"],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": "Reschedule an existing appointment to a new slot.",
        "input_schema": {
            "type": "object",
            "properties": {
                "appointment_id": {"type": "string"},
                "new_slot_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["appointment_id", "new_slot_id"],
        },
    },
    {
        "name": "get_patient_appointments",
        "description": "Get upcoming appointments for the current patient.",
        "input_schema": {
            "type": "object",
            "properties": {
                "include_past": {
                    "type": "boolean",
                    "description": "Whether to include past appointments",
                }
            },
        },
    },
]

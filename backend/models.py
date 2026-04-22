"""
SQLAlchemy ORM models for the Voice Agent system.
Tables: patients, doctors, appointments, sessions, campaign_jobs
"""
from datetime import datetime
from typing import Optional
import uuid

from sqlalchemy import (
    Column, String, DateTime, Boolean, Integer,
    ForeignKey, Text, Enum as SAEnum, JSON, Float
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship
import enum

Base = declarative_base()


def gen_uuid():
    return str(uuid.uuid4())


# ─────────────────────────────────────────────────────────────────────────────
# Enums
# ─────────────────────────────────────────────────────────────────────────────

class Language(str, enum.Enum):
    ENGLISH = "en"
    HINDI = "hi"
    TAMIL = "ta"


class AppointmentStatus(str, enum.Enum):
    SCHEDULED = "scheduled"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    RESCHEDULED = "rescheduled"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


class CampaignJobStatus(str, enum.Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    PATIENT_REJECTED = "patient_rejected"


class CampaignType(str, enum.Enum):
    REMINDER = "reminder"
    FOLLOW_UP = "follow_up"
    RESCHEDULING = "rescheduling"


# ─────────────────────────────────────────────────────────────────────────────
# Models
# ─────────────────────────────────────────────────────────────────────────────

class Patient(Base):
    __tablename__ = "patients"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    phone_number = Column(String(20), unique=True, nullable=False, index=True)
    name = Column(String(200), nullable=True)
    preferred_language = Column(SAEnum(Language), default=Language.ENGLISH)
    date_of_birth = Column(DateTime, nullable=True)
    medical_notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    appointments = relationship("Appointment", back_populates="patient")
    sessions = relationship("ConversationSession", back_populates="patient")

    def __repr__(self):
        return f"<Patient {self.name} ({self.phone_number})>"


class Doctor(Base):
    __tablename__ = "doctors"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    name = Column(String(200), nullable=False)
    specialisation = Column(String(200), nullable=False)
    phone_number = Column(String(20), nullable=True)
    consultation_duration_minutes = Column(Integer, default=30)
    available_languages = Column(JSON, default=["en"])  # list of Language codes
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    appointments = relationship("Appointment", back_populates="doctor")
    slots = relationship("DoctorSlot", back_populates="doctor")

    def __repr__(self):
        return f"<Doctor {self.name} ({self.specialisation})>"


class DoctorSlot(Base):
    """Pre-generated availability slots for doctors."""
    __tablename__ = "doctor_slots"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    doctor_id = Column(UUID(as_uuid=False), ForeignKey("doctors.id"), nullable=False)
    start_time = Column(DateTime, nullable=False, index=True)
    end_time = Column(DateTime, nullable=False)
    is_booked = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    doctor = relationship("Doctor", back_populates="slots")
    appointment = relationship("Appointment", back_populates="slot", uselist=False)

    def __repr__(self):
        return f"<Slot {self.start_time} {'[BOOKED]' if self.is_booked else '[FREE]'}>"


class Appointment(Base):
    __tablename__ = "appointments"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    patient_id = Column(UUID(as_uuid=False), ForeignKey("patients.id"), nullable=False)
    doctor_id = Column(UUID(as_uuid=False), ForeignKey("doctors.id"), nullable=False)
    slot_id = Column(UUID(as_uuid=False), ForeignKey("doctor_slots.id"), nullable=True)
    scheduled_at = Column(DateTime, nullable=False)
    duration_minutes = Column(Integer, default=30)
    status = Column(SAEnum(AppointmentStatus), default=AppointmentStatus.SCHEDULED)
    reason = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    booking_language = Column(SAEnum(Language), default=Language.ENGLISH)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    patient = relationship("Patient", back_populates="appointments")
    doctor = relationship("Doctor", back_populates="appointments")
    slot = relationship("DoctorSlot", back_populates="appointment")

    def __repr__(self):
        return f"<Appointment {self.patient_id} @ {self.scheduled_at} [{self.status}]>"


class ConversationSession(Base):
    """Tracks each call/session for in-session memory and auditing."""
    __tablename__ = "conversation_sessions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    patient_id = Column(UUID(as_uuid=False), ForeignKey("patients.id"), nullable=True)
    call_sid = Column(String(100), nullable=True, index=True)  # Twilio call SID
    direction = Column(String(10), default="inbound")  # inbound | outbound
    language_detected = Column(SAEnum(Language), nullable=True)
    started_at = Column(DateTime, default=datetime.utcnow)
    ended_at = Column(DateTime, nullable=True)
    transcript = Column(JSON, default=list)        # list of {role, content, ts}
    tool_calls = Column(JSON, default=list)        # list of tool invocations
    latency_metrics = Column(JSON, default=dict)   # per-turn latency breakdowns
    outcome = Column(String(100), nullable=True)   # booked|cancelled|no_action
    error_log = Column(JSON, default=list)

    patient = relationship("Patient", back_populates="sessions")


class CampaignJob(Base):
    """Outbound campaign scheduling records."""
    __tablename__ = "campaign_jobs"

    id = Column(UUID(as_uuid=False), primary_key=True, default=gen_uuid)
    patient_id = Column(UUID(as_uuid=False), ForeignKey("patients.id"), nullable=False)
    appointment_id = Column(UUID(as_uuid=False), ForeignKey("appointments.id"), nullable=True)
    campaign_type = Column(SAEnum(CampaignType), nullable=False)
    status = Column(SAEnum(CampaignJobStatus), default=CampaignJobStatus.PENDING)
    scheduled_at = Column(DateTime, nullable=False)
    attempted_at = Column(DateTime, nullable=True)
    call_sid = Column(String(100), nullable=True)
    session_id = Column(UUID(as_uuid=False), ForeignKey("conversation_sessions.id"), nullable=True)
    retry_count = Column(Integer, default=0)
    max_retries = Column(Integer, default=3)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<CampaignJob {self.campaign_type} for {self.patient_id} @ {self.scheduled_at}>"

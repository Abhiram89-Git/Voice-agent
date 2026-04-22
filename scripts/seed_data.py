#!/usr/bin/env python3
"""
Seed script — populates the database with sample doctors, slots, and a
test patient so you can run a live demo immediately.

Usage:
    python scripts/seed_data.py
"""
import asyncio
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from datetime import datetime, timedelta
from backend.database import init_db, get_db
from backend.models import Doctor, DoctorSlot, Patient, Language


DOCTORS = [
    {"name": "Dr. Anjali Mehta", "specialisation": "Cardiologist",
     "available_languages": ["en", "hi"], "consultation_duration_minutes": 30},
    {"name": "Dr. Senthil Rao", "specialisation": "Dermatologist",
     "available_languages": ["en", "ta"], "consultation_duration_minutes": 20},
    {"name": "Dr. Pradeep Iyer", "specialisation": "General Physician",
     "available_languages": ["en", "hi", "ta"], "consultation_duration_minutes": 15},
    {"name": "Dr. Kavitha Nair", "specialisation": "Gynaecologist",
     "available_languages": ["en", "hi", "ta"], "consultation_duration_minutes": 30},
    {"name": "Dr. Ramesh Kumar", "specialisation": "Orthopaedic Surgeon",
     "available_languages": ["en", "ta"], "consultation_duration_minutes": 45},
]

PATIENTS = [
    {"phone_number": "+919876543210", "name": "Priya Sharma", "preferred_language": "hi"},
    {"phone_number": "+919876543211", "name": "Arjun Pillai", "preferred_language": "ta"},
    {"phone_number": "+919876543212", "name": "Sarah Johnson", "preferred_language": "en"},
]


async def seed():
    await init_db()

    async with get_db() as db:
        # ── Doctors ──────────────────────────────────────────────────────
        doctor_ids = []
        for d in DOCTORS:
            doctor = Doctor(**d)
            db.add(doctor)
            await db.flush()
            await db.refresh(doctor)
            doctor_ids.append(doctor.id)
            print(f"  ✓ Doctor: {doctor.name} ({doctor.specialisation})")

        # ── Slots — next 14 days, Mon–Fri, 9am–5pm ────────────────────────
        slot_count = 0
        for doc_id in doctor_ids:
            for day_offset in range(14):
                day = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
                day += timedelta(days=day_offset + 1)
                if day.weekday() >= 5:
                    continue
                t = day.replace(hour=9)
                while t.hour < 17:
                    slot = DoctorSlot(
                        doctor_id=doc_id,
                        start_time=t,
                        end_time=t + timedelta(minutes=30),
                    )
                    db.add(slot)
                    t += timedelta(minutes=30)
                    slot_count += 1

        print(f"  ✓ Created {slot_count} availability slots")

        # ── Patients ─────────────────────────────────────────────────────
        for p in PATIENTS:
            patient = Patient(
                phone_number=p["phone_number"],
                name=p["name"],
                preferred_language=Language(p["preferred_language"]),
            )
            db.add(patient)
            await db.flush()
            print(f"  ✓ Patient: {patient.name} ({patient.phone_number})")

    print("\n✅ Seed complete.")


if __name__ == "__main__":
    asyncio.run(seed())

"""
Celery application and outbound campaign tasks.

Celery is used for:
  1. Scheduling and dispatching outbound campaign calls (reminders, follow-ups)
  2. Retrying failed call attempts with exponential backoff
  3. Batch-processing upcoming appointment reminders (daily sweep)

Workers are started with:
    celery -A backend.scheduler.celery_app worker --loglevel=info
    celery -A backend.scheduler.celery_app beat --loglevel=info
"""
from datetime import datetime, timedelta
from typing import Optional

from celery import Celery
from celery.schedules import crontab

from backend.config import get_settings

settings = get_settings()

# ─── Celery App ──────────────────────────────────────────────────────────────

celery_app = Celery(
    "voice_agent",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Asia/Kolkata",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_routes={
        "backend.scheduler.tasks.initiate_outbound_call": {"queue": "calls"},
        "backend.scheduler.tasks.sweep_upcoming_reminders": {"queue": "scheduled"},
    },
)

# ─── Periodic Tasks (Beat) ────────────────────────────────────────────────────

celery_app.conf.beat_schedule = {
    "sweep-reminders-morning": {
        "task": "backend.scheduler.tasks.sweep_upcoming_reminders",
        "schedule": crontab(hour=8, minute=0),
        "args": (24,),  # look-ahead hours
    },
    "sweep-reminders-evening": {
        "task": "backend.scheduler.tasks.sweep_upcoming_reminders",
        "schedule": crontab(hour=17, minute=0),
        "args": (24,),
    },
    "process-pending-campaign-jobs": {
        "task": "backend.scheduler.tasks.process_pending_jobs",
        "schedule": 60.0,  # every 60 seconds
    },
}


# ─── Tasks ───────────────────────────────────────────────────────────────────

@celery_app.task(
    bind=True,
    max_retries=3,
    default_retry_delay=300,  # 5 minutes
    name="backend.scheduler.tasks.initiate_outbound_call",
)
def initiate_outbound_call(self, campaign_job_id: str):
    """
    Initiates an outbound Twilio call for a campaign job.
    Uses Twilio's REST API to start the call. Twilio then connects to
    our /api/telephony/outbound-webhook which returns TwiML to open a
    media stream, which the CallHandler then takes over.
    """
    import asyncio
    from twilio.rest import Client

    loop = asyncio.new_event_loop()
    try:
        result = loop.run_until_complete(_do_outbound_call(campaign_job_id))
        return result
    except Exception as exc:
        raise self.retry(exc=exc)
    finally:
        loop.close()


async def _do_outbound_call(campaign_job_id: str) -> dict:
    from backend.database import get_db
    from backend.models import CampaignJob, CampaignJobStatus, Patient, Appointment
    from sqlalchemy import select
    from twilio.rest import Client
    from backend.utils.logger import get_logger

    log = get_logger(__name__)

    async with get_db() as db:
        result = await db.execute(
            select(CampaignJob).where(CampaignJob.id == campaign_job_id)
        )
        job = result.scalar_one_or_none()
        if not job:
            return {"error": "Job not found"}

        # Get patient phone
        patient_result = await db.execute(
            select(Patient).where(Patient.id == job.patient_id)
        )
        patient = patient_result.scalar_one_or_none()
        if not patient:
            job.status = CampaignJobStatus.FAILED
            return {"error": "Patient not found"}

        # Mark in progress
        job.status = CampaignJobStatus.IN_PROGRESS
        job.attempted_at = datetime.utcnow()

    # Make the Twilio call
    twilio_client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
    call = twilio_client.calls.create(
        to=patient.phone_number,
        from_=settings.twilio_phone_number,
        url=f"{settings.twilio_webhook_base_url}/api/telephony/outbound-twiml"
            f"?campaign_job_id={campaign_job_id}"
            f"&patient_id={patient.id}"
            f"&campaign_type={job.campaign_type.value}",
        status_callback=f"{settings.twilio_webhook_base_url}/api/telephony/call-status",
        status_callback_event=["completed", "failed", "no-answer"],
    )

    log.info("outbound_call_initiated", call_sid=call.sid, patient=str(patient.id))

    async with get_db() as db:
        result = await db.execute(
            select(CampaignJob).where(CampaignJob.id == campaign_job_id)
        )
        job = result.scalar_one_or_none()
        if job:
            job.call_sid = call.sid

    return {"call_sid": call.sid, "status": "initiated"}


@celery_app.task(name="backend.scheduler.tasks.sweep_upcoming_reminders")
def sweep_upcoming_reminders(look_ahead_hours: int = 24):
    """
    Scans for appointments in the next look_ahead_hours and creates
    CampaignJob records for reminders if not already scheduled.
    """
    import asyncio
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_sweep(look_ahead_hours))
    finally:
        loop.close()


async def _sweep(look_ahead_hours: int) -> dict:
    from backend.database import get_db
    from backend.models import (
        Appointment, AppointmentStatus, CampaignJob, CampaignType, CampaignJobStatus
    )
    from sqlalchemy import select, and_

    now = datetime.utcnow()
    window_end = now + timedelta(hours=look_ahead_hours)
    created = 0

    async with get_db() as db:
        result = await db.execute(
            select(Appointment).where(
                and_(
                    Appointment.scheduled_at.between(now, window_end),
                    Appointment.status == AppointmentStatus.SCHEDULED,
                )
            )
        )
        appointments = result.scalars().all()

        for appt in appointments:
            # Check if reminder already scheduled
            existing = await db.execute(
                select(CampaignJob).where(
                    and_(
                        CampaignJob.appointment_id == appt.id,
                        CampaignJob.campaign_type == CampaignType.REMINDER,
                        CampaignJob.status.in_([
                            CampaignJobStatus.PENDING,
                            CampaignJobStatus.IN_PROGRESS,
                        ]),
                    )
                )
            )
            if existing.scalar_one_or_none():
                continue

            # Schedule reminder 2 hours before appointment
            remind_at = appt.scheduled_at - timedelta(hours=2)
            if remind_at < now:
                remind_at = now + timedelta(minutes=5)

            job = CampaignJob(
                patient_id=appt.patient_id,
                appointment_id=appt.id,
                campaign_type=CampaignType.REMINDER,
                scheduled_at=remind_at,
            )
            db.add(job)
            created += 1

    return {"reminders_scheduled": created}


@celery_app.task(name="backend.scheduler.tasks.process_pending_jobs")
def process_pending_jobs():
    """
    Processes all CampaignJobs whose scheduled_at has passed.
    Dispatches initiate_outbound_call for each.
    """
    import asyncio
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_process_jobs())
    finally:
        loop.close()


async def _process_jobs() -> dict:
    from backend.database import get_db
    from backend.models import CampaignJob, CampaignJobStatus
    from sqlalchemy import select, and_

    dispatched = 0
    async with get_db() as db:
        result = await db.execute(
            select(CampaignJob).where(
                and_(
                    CampaignJob.status == CampaignJobStatus.PENDING,
                    CampaignJob.scheduled_at <= datetime.utcnow(),
                    CampaignJob.retry_count < CampaignJob.max_retries,
                )
            ).limit(20)
        )
        jobs = result.scalars().all()

        for job in jobs:
            initiate_outbound_call.apply_async(
                args=[str(job.id)],
                queue="calls",
            )
            dispatched += 1

    return {"dispatched": dispatched}

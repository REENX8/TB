"""Treatment-course helpers: progress, phase, streak and follow-up milestones.

Everything here is derived from the dose schedule and the patient's start
date, so no extra bookkeeping is required from staff.
"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import case as sa_case
from sqlalchemy import func

from tb.extensions import db
from tb.models import MedicationDose, Patient
from tb.regimen import (
    DEFAULT_INTENSIVE_DAYS,
    PHASE_CONTINUATION,
    PHASE_INTENSIVE,
    PHASE_LABELS,
)
from tb.time_utils import today_th

# Sputum follow-up point of the Thai NTP first-line course, expressed as
# days from the treatment start date (the month-2 check follows the end of
# the intensive phase, so it is derived from intensive_days instead).
SPUTUM_MONTH_5_DAY = 150
# A milestone is surfaced this many days before it comes due.
MILESTONE_LOOKAHEAD_DAYS = 7


def _scheduled_dose_filter(patient_id: int):
    return (
        MedicationDose.patient_id == patient_id,
        MedicationDose.medications_json != '{}',
    )


def get_treatment_progress(patient: Patient, today: date | None = None) -> dict:
    """Return day-of-course, days remaining and current phase for a patient."""
    today = today or today_th()
    row = db.session.query(
        func.count(MedicationDose.id).label("total"),
        func.max(MedicationDose.date).label("end_date"),
        func.sum(
            sa_case((MedicationDose.date <= today, 1), else_=0)
        ).label("elapsed"),
    ).filter(*_scheduled_dose_filter(patient.id)).one()

    total = row.total or 0
    elapsed = min(row.elapsed or 0, total)
    end_date = row.end_date
    days_left = max(total - elapsed, 0)
    pct = round(elapsed / total * 100, 1) if total else 0

    phase, phase_end_date = current_phase(patient, today)
    days_to_phase_change = (
        (phase_end_date - today).days + 1
        if phase == PHASE_INTENSIVE and phase_end_date else None
    )

    return {
        "total_days": total,
        "day_number": elapsed,
        "days_left": days_left,
        "pct": pct,
        "end_date": end_date,
        "phase": phase,
        "phase_label": PHASE_LABELS.get(phase, ""),
        "phase_end_date": phase_end_date,
        "days_to_phase_change": days_to_phase_change,
    }


def current_phase(patient: Patient, today: date | None = None) -> tuple[str | None, date | None]:
    """Return (phase key, last day of the intensive phase).

    Patients whose schedule was not built in phases return (None, None) —
    the UI then simply does not show a phase.
    """
    if not patient.intensive_days:
        return None, None
    today = today or today_th()
    phase_end = patient.start_date + timedelta(days=patient.intensive_days - 1)
    phase = PHASE_INTENSIVE if today <= phase_end else PHASE_CONTINUATION
    return phase, phase_end


def get_current_streak(patient: Patient, today: date | None = None) -> int:
    """Consecutive scheduled days taken, counting back from today.

    Today is skipped while it is still pending so an unconfirmed dose does
    not zero out the streak before the day is over.
    """
    today = today or today_th()
    rows = (
        db.session.query(MedicationDose.date, MedicationDose.taken)
        .filter(*_scheduled_dose_filter(patient.id))
        .filter(MedicationDose.date <= today)
        .order_by(MedicationDose.date.desc())
        .limit(400)
        .all()
    )
    streak = 0
    for index, row in enumerate(rows):
        if row.taken:
            streak += 1
            continue
        if index == 0 and row.date == today:
            # Today is not confirmed yet — keep counting earlier days.
            continue
        break
    return streak


def get_milestones(patient: Patient, today: date | None = None) -> list[dict]:
    """Sputum follow-up and end-of-treatment checkpoints for a patient."""
    today = today or today_th()
    end_date = db.session.query(func.max(MedicationDose.date)).filter(
        *_scheduled_dose_filter(patient.id)
    ).scalar()
    return _milestone_points(patient, end_date, today)


def get_due_milestones_bulk(
    patients: list[Patient], today: date | None = None
) -> dict[int, list[dict]]:
    """Due-soon milestones per patient id, using a single schedule query."""
    today = today or today_th()
    patient_ids = [p.id for p in patients]
    if not patient_ids:
        return {}
    end_dates = dict(
        db.session.query(
            MedicationDose.patient_id, func.max(MedicationDose.date)
        )
        .filter(
            MedicationDose.patient_id.in_(patient_ids),
            MedicationDose.medications_json != '{}',
        )
        .group_by(MedicationDose.patient_id)
        .all()
    )
    return {
        p.id: [
            m for m in _milestone_points(p, end_dates.get(p.id), today)
            if m["due_soon"]
        ]
        for p in patients
    }


def _milestone_points(patient: Patient, end_date, today: date) -> list[dict]:
    intensive_days = patient.intensive_days or DEFAULT_INTENSIVE_DAYS
    points = [
        (
            patient.start_date + timedelta(days=intensive_days - 1),
            "ตรวจเสมหะ AFB เมื่อครบระยะเข้มข้น (เดือนที่ 2)",
        ),
        (
            patient.start_date + timedelta(days=SPUTUM_MONTH_5_DAY - 1),
            "ตรวจเสมหะ AFB เดือนที่ 5",
        ),
    ]
    if end_date:
        points.append((end_date, "ตรวจเสมหะเมื่อจบการรักษา + สรุปผลการรักษา"))

    milestones = []
    for due_date, label in points:
        days_until = (due_date - today).days
        milestones.append({
            "date": due_date,
            "label": label,
            "days_until": days_until,
            "due_soon": 0 <= days_until <= MILESTONE_LOOKAHEAD_DAYS,
            "overdue": days_until < 0,
        })
    return milestones


def get_upcoming_milestones(patient: Patient, today: date | None = None) -> list[dict]:
    """Only the milestones a pharmacist should act on right now."""
    return [m for m in get_milestones(patient, today) if m["due_soon"]]

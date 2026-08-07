"""Daily summary for pharmacists — callable by a scheduler or by hand.

A clinic can point a cron job (Render Cron Job, cron-job.org, ...) at
``/tasks/daily-digest?key=<TASK_TOKEN>`` once a morning and every registered
pharmacist gets a LINE message with the day's worklist. Admins can also fire
it from the dashboard button.
"""
from __future__ import annotations

import hmac
from datetime import date

from flask import Blueprint, abort, current_app, flash, redirect, request, session, url_for

from tb.adherence import get_adherence_stats_bulk, get_at_risk_patients
from tb.audit import log_audit
from tb.constants import THAI_MONTHS
from tb.extensions import csrf
from tb.line_service import line_enabled, push_text
from tb.models import LineRecipient, MedicationDose, Patient, SymptomReport
from tb.time_utils import today_th
from tb.treatment import get_upcoming_milestones

bp = Blueprint("tasks", __name__, url_prefix="/tasks")

MAX_NAMES_PER_LINE = 8


def _names(patients) -> str:
    shown = [p.name for p in patients[:MAX_NAMES_PER_LINE]]
    extra = len(patients) - len(shown)
    text = ", ".join(shown)
    return f"{text} และอีก {extra} ราย" if extra > 0 else text


def build_daily_summary(today: date | None = None) -> dict:
    """Collect everything the clinic needs to act on today."""
    today = today or today_th()
    patients = Patient.query.filter_by(archived=False).order_by(Patient.id).all()
    patient_ids = [p.id for p in patients]

    today_doses = {}
    if patient_ids:
        today_doses = {
            d.patient_id: d
            for d in MedicationDose.query.filter(
                MedicationDose.patient_id.in_(patient_ids),
                MedicationDose.date == today,
            ).all()
        }
    missed_today = [
        p for p in patients
        if p.id in today_doses
        and not today_doses[p.id].taken
        and today_doses[p.id].medications
    ]

    stats_map = get_adherence_stats_bulk(patient_ids, today)
    at_risk = [entry["patient"] for entry in get_at_risk_patients(patients, stats_map, today)]

    appointments_today = [p for p in patients if p.next_appointment == today]
    appointments_overdue = [
        p for p in patients
        if p.next_appointment and p.next_appointment < today and not p.outcome
    ]

    milestone_rows = []
    for patient in patients:
        for milestone in get_upcoming_milestones(patient, today):
            milestone_rows.append({"patient": patient, "milestone": milestone})

    waiting_symptoms = SymptomReport.query.filter(
        SymptomReport.status == "new"
    ).count()
    severe_waiting = _count_severe_waiting()

    return {
        "date": today,
        "total_patients": len(patients),
        "missed_today": missed_today,
        "at_risk": at_risk,
        "appointments_today": appointments_today,
        "appointments_overdue": appointments_overdue,
        "milestones": milestone_rows,
        "waiting_symptoms": waiting_symptoms,
        "severe_waiting": severe_waiting,
    }


def _count_severe_waiting() -> int:
    from tb.constants import SYMPTOM_CATEGORIES

    severe_keys = [k for k, v in SYMPTOM_CATEGORIES.items() if v["severe"]]
    if not severe_keys:
        return 0
    return SymptomReport.query.filter(
        SymptomReport.status == "new",
        SymptomReport.category.in_(severe_keys),
    ).count()


def format_digest(summary: dict) -> str:
    """Render the summary as a LINE-friendly Thai message."""
    day = summary["date"]
    lines = [
        f"📋 สรุปงานประจำวัน {day.day} {THAI_MONTHS[day.month]} {day.year}",
        f"ผู้ป่วยที่กำลังรักษา {summary['total_patients']} ราย",
        "",
    ]
    if summary["missed_today"]:
        lines.append(
            f"💊 ยังไม่ยืนยันกินยาวันนี้ {len(summary['missed_today'])} ราย: "
            f"{_names(summary['missed_today'])}"
        )
    else:
        lines.append("💊 ยืนยันกินยาครบทุกรายแล้ว")
    if summary["at_risk"]:
        lines.append(
            f"⚠️ เสี่ยงขาดยา {len(summary['at_risk'])} ราย: {_names(summary['at_risk'])}"
        )
    if summary["appointments_today"]:
        lines.append(
            f"📅 นัดวันนี้ {len(summary['appointments_today'])} ราย: "
            f"{_names(summary['appointments_today'])}"
        )
    if summary["appointments_overdue"]:
        lines.append(
            f"🔔 เลยนัดแล้ว {len(summary['appointments_overdue'])} ราย: "
            f"{_names(summary['appointments_overdue'])}"
        )
    if summary["milestones"]:
        detail = ", ".join(
            f"{row['patient'].name} ({row['milestone']['label']})"
            for row in summary["milestones"][:MAX_NAMES_PER_LINE]
        )
        lines.append(f"🧪 ครบกำหนดตรวจติดตาม {len(summary['milestones'])} ราย: {detail}")
    if summary["waiting_symptoms"]:
        severe = (
            f" (รุนแรง {summary['severe_waiting']} เรื่อง)"
            if summary["severe_waiting"] else ""
        )
        lines.append(f"🩺 แจ้งอาการรอตอบ {summary['waiting_symptoms']} เรื่อง{severe}")
    return "\n".join(lines)


def send_daily_digest(summary: dict) -> int:
    """Push the digest to registered pharmacists; returns recipient count."""
    if not line_enabled():
        return 0
    recipients = [
        r.line_user_id for r in LineRecipient.query.filter_by(is_active=True).all()
    ]
    if not recipients:
        return 0
    push_text(recipients, format_digest(summary))
    return len(recipients)


def _token_authorised() -> bool:
    token = current_app.config.get("TASK_TOKEN", "") or ""
    provided = request.args.get("key") or request.headers.get("X-Task-Token") or ""
    return bool(token) and hmac.compare_digest(token, provided)


@bp.route("/daily-digest", methods=["GET", "POST"])
@csrf.exempt
def daily_digest():
    """Send the digest. Authorised by TASK_TOKEN or an admin session."""
    is_admin = (
        session.get("staff_logged_in") and session.get("staff_role", "admin") == "admin"
    )
    if not (is_admin or _token_authorised()):
        abort(403)

    summary = build_daily_summary()
    sent = send_daily_digest(summary)
    log_audit("DAILY_DIGEST", detail=f"ส่งสรุปประจำวันให้ {sent} บัญชี LINE")

    if is_admin and request.method == "POST":
        if sent:
            flash(f"ส่งสรุปประจำวันเข้า LINE ให้เภสัชกร {sent} บัญชีแล้ว", "success")
        elif not line_enabled():
            flash("ยังไม่ได้ตั้งค่า LINE — ไม่ได้ส่งสรุป", "warning")
        else:
            flash("ยังไม่มีเภสัชกรลงทะเบียนรับแจ้งเตือนใน LINE", "warning")
        return redirect(url_for("dashboard"))

    return {
        "ok": True,
        "date": summary["date"].isoformat(),
        "recipients": sent,
        "missed_today": len(summary["missed_today"]),
        "at_risk": len(summary["at_risk"]),
        "appointments_today": len(summary["appointments_today"]),
        "waiting_symptoms": summary["waiting_symptoms"],
    }

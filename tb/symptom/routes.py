"""Staff-side symptom report review routes."""
from __future__ import annotations

from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from tb.audit import log_audit
from tb.clinical import COMORBIDITY_OPTIONS
from tb.constants import (
    SYMPTOM_CATEGORIES,
    SYMPTOM_QUICK_REPLIES,
    SYMPTOM_SLA_HOURS,
    SYMPTOM_STATUS_LABELS,
)
from tb.extensions import db
from tb.line_service import notify_reply_sent
from tb.models import Patient, SymptomReport
from tb.security import role_required, safe_back_url, staff_required
from tb.time_utils import TZ_THAI

bp = Blueprint("symptom", __name__, url_prefix="/symptoms")

SEVERE_CATEGORIES = [k for k, v in SYMPTOM_CATEGORIES.items() if v["severe"]]


def quick_replies_for(category: str) -> list[str]:
    """Reply templates offered for a category, specific ones first."""
    return SYMPTOM_QUICK_REPLIES.get(category, []) + SYMPTOM_QUICK_REPLIES["_common"]


def waiting_hours(report: SymptomReport, now: datetime | None = None) -> int:
    """Whole hours a report has been waiting for a pharmacist reply."""
    if report.status != "new":
        return 0
    now = now or datetime.now(TZ_THAI).replace(tzinfo=None)
    return max(int((now - report.reported_at).total_seconds() // 3600), 0)


@bp.route("/")
@staff_required
def list_symptoms():
    status = request.args.get("status", "")
    severe_only = request.args.get("severe") == "1"
    patient_id = request.args.get("patient_id", type=int)

    query = SymptomReport.query
    if status in SYMPTOM_STATUS_LABELS:
        query = query.filter(SymptomReport.status == status)
    else:
        status = ""
        query = query.filter(SymptomReport.status.in_(["new", "replied"]))
    if severe_only and SEVERE_CATEGORIES:
        query = query.filter(SymptomReport.category.in_(SEVERE_CATEGORIES))
    if patient_id:
        query = query.filter(SymptomReport.patient_id == patient_id)

    page = request.args.get("page", 1, type=int)
    pagination = query.order_by(SymptomReport.reported_at.desc()).paginate(
        page=page, per_page=50, error_out=False
    )
    now = datetime.now(TZ_THAI).replace(tzinfo=None)
    rows = [
        {
            "report": report,
            "waiting_hours": waiting_hours(report, now),
            "quick_replies": quick_replies_for(report.category),
        }
        for report in pagination.items
    ]
    return render_template(
        "symptoms.html",
        pagination=pagination,
        rows=rows,
        status=status,
        severe_only=severe_only,
        patient=db.session.get(Patient, patient_id) if patient_id else None,
        symptom_categories=SYMPTOM_CATEGORIES,
        status_labels=SYMPTOM_STATUS_LABELS,
        comorbidity_options=COMORBIDITY_OPTIONS,
        sla_hours=SYMPTOM_SLA_HOURS,
    )


@bp.route("/<int:id>/reply", methods=["POST"])
@role_required("admin", "pharmacist")
def reply_symptom(id: int):
    report = db.get_or_404(SymptomReport, id)
    reply = request.form.get("reply", "").strip()
    if not reply:
        flash("กรุณากรอกข้อความตอบกลับ", "danger")
        return redirect(url_for("symptom.list_symptoms"))
    report.pharmacist_reply = reply
    report.replied_by = session.get("staff_user", "system")
    report.replied_at = datetime.now(TZ_THAI).replace(tzinfo=None)
    # A fresh reply has not reached the patient until they open their page.
    report.reply_seen_at = None
    report.status = "resolved" if request.form.get("resolve") == "on" else "replied"
    db.session.commit()
    log_audit(
        "REPLY_SYMPTOM", patient=report.patient,
        detail=f"report_id={report.id}",
    )
    # Keep pharmacists watching LINE in sync with replies typed in the web UI.
    notify_reply_sent(report, session.get("staff_user", "เจ้าหน้าที่"))
    flash(
        "ตอบกลับและปิดเรื่องเรียบร้อย — ผู้ป่วยจะเห็นคำตอบเมื่อสแกน QR ครั้งถัดไป"
        if report.status == "resolved"
        else "ตอบกลับเรียบร้อย — ผู้ป่วยจะเห็นคำตอบเมื่อสแกน QR ครั้งถัดไป",
        "success",
    )
    return redirect(safe_back_url("symptom.list_symptoms"))


@bp.route("/<int:id>/resolve", methods=["POST"])
@staff_required
def resolve_symptom(id: int):
    report = db.get_or_404(SymptomReport, id)
    report.status = "resolved"
    db.session.commit()
    log_audit(
        "RESOLVE_SYMPTOM", patient=report.patient,
        detail=f"report_id={report.id}",
    )
    flash("ปิดเรื่องการแจ้งอาการเรียบร้อย", "success")
    return redirect(safe_back_url("symptom.list_symptoms"))

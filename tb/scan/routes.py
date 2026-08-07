"""QR code and patient scan routes."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from io import BytesIO

from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from tb.adherence import get_adherence_stats
from tb.audit import log_audit
from tb.constants import SYMPTOM_CATEGORIES, SYMPTOM_SEVERE_WARNING
from tb.extensions import csrf, db
from tb.line_service import allocate_ticket_code, notify_new_symptom
from tb.models import MedicationDose, Patient, SymptomReport
from tb.qr_utils import create_qr_code
from tb.security import is_rate_limited, staff_required
from tb.time_utils import TZ_THAI, today_th
from tb.treatment import get_current_streak, get_treatment_progress

bp = Blueprint("scan", __name__)

SCAN_RATE_LIMIT = 30  # requests per IP
SCAN_RATE_WINDOW = 60  # seconds
MAX_SYMPTOM_REPORTS_PER_DAY = 3
SYMPTOM_DETAIL_MAX_LENGTH = 500
# How far back a patient may confirm a dose they forgot to tick off.
CATCHUP_MAX_DAYS = 3
# Pharmacist replies stay on the patient's page for this long.
REPLY_VISIBLE_DAYS = 14


def build_auto_response(category: str) -> str:
    """Render the stored Thai guidance snapshot for a symptom category."""
    info = SYMPTOM_CATEGORIES[category]
    if info["severe"]:
        return f"{SYMPTOM_SEVERE_WARNING}\n{info['advice']}"
    return info["advice"]


@bp.route("/qr/patient/<int:patient_id>.png")
@staff_required
def qr_code_patient(patient_id: int):
    patient = db.get_or_404(Patient, patient_id)
    scan_url = url_for("scan_patient", token=patient.scan_token, _external=True)
    img_bytes = create_qr_code(scan_url)
    return send_file(
        BytesIO(img_bytes),
        mimetype="image/png",
        as_attachment=False,
        download_name=f"qr_patient_{patient.id}.png",
    )


@bp.route("/qr_page/<int:patient_id>")
@staff_required
def qr_code_page(patient_id: int):
    patient = db.get_or_404(Patient, patient_id)
    return render_template("qr.html", patient=patient)


@bp.route("/scan/<token>", methods=["GET", "POST"])
@csrf.exempt
def scan_patient(token: str):
    """Mobile page opened when patient scans their QR code."""
    if is_rate_limited(
        f"scan:{request.remote_addr}", SCAN_RATE_LIMIT, SCAN_RATE_WINDOW
    ):
        return "คำขอมากเกินไป กรุณารอสักครู่", 429

    patient = Patient.query.filter_by(scan_token=token).first_or_404()
    today = today_th()

    today_dose = MedicationDose.query.filter_by(
        patient_id=patient.id, date=today
    ).first()

    if request.method == "POST" and today_dose and not today_dose.taken:
        cooldown_key = f"scan_last_{token}"
        last_ts = session.get(cooldown_key, 0)
        now_ts = datetime.now(TZ_THAI).timestamp()
        if now_ts - last_ts >= 30 and _confirm_dose(today_dose, "patient"):
            session[cooldown_key] = now_ts
        return redirect(url_for("scan_patient", token=token))

    stats = get_adherence_stats(patient)

    recent_cutoff = datetime.combine(today - timedelta(days=REPLY_VISIBLE_DAYS), time.min)
    recent_reports = (
        SymptomReport.query
        .filter(
            SymptomReport.patient_id == patient.id,
            SymptomReport.reported_at >= recent_cutoff,
        )
        .order_by(SymptomReport.reported_at.desc())
        .limit(5)
        .all()
    )
    new_replies = [r for r in recent_reports if r.pharmacist_reply and not r.reply_seen_at]
    _mark_replies_seen(new_replies)

    return render_template(
        "scan.html",
        patient=patient,
        today_dose=today_dose,
        today=today,
        stats=stats,
        recent_reports=recent_reports,
        new_replies=new_replies,
        missed_doses=get_catchup_doses(patient, today),
        progress=get_treatment_progress(patient, today),
        streak=get_current_streak(patient, today),
        days_to_appointment=(
            (patient.next_appointment - today).days
            if patient.next_appointment else None
        ),
        symptom_categories=SYMPTOM_CATEGORIES,
    )


def _confirm_dose(dose: MedicationDose, source: str) -> bool:
    """Atomically mark a dose taken; returns False if it was already taken.

    The conditional UPDATE means concurrent confirms cannot double-mark or
    overwrite the original taken_time.
    """
    updated = db.session.query(MedicationDose).filter(
        MedicationDose.id == dose.id,
        MedicationDose.taken == False,  # noqa: E712
    ).update(
        {
            "taken": True,
            "taken_time": datetime.now(TZ_THAI).replace(tzinfo=None),
            "taken_source": source,
        },
        synchronize_session=False,
    )
    db.session.commit()
    return bool(updated)


def _mark_replies_seen(reports: list[SymptomReport]) -> None:
    """Record that the patient has now seen these pharmacist replies."""
    if not reports:
        return
    now = datetime.now(TZ_THAI).replace(tzinfo=None)
    for report in reports:
        report.reply_seen_at = now
    db.session.commit()


def get_catchup_doses(patient: Patient, today) -> list[MedicationDose]:
    """Recent missed doses the patient may still confirm, newest first."""
    earliest = today - timedelta(days=CATCHUP_MAX_DAYS)
    doses = (
        MedicationDose.query
        .filter(
            MedicationDose.patient_id == patient.id,
            MedicationDose.date >= earliest,
            MedicationDose.date < today,
            MedicationDose.taken == False,  # noqa: E712
            MedicationDose.medications_json != '{}',
        )
        .order_by(MedicationDose.date.desc())
        .all()
    )
    return doses


# CSRF-exempt for the same reason as scan_patient: the 43-character token in
# the URL is the shared secret, and the confirmable window is 3 days.
@bp.route("/scan/<token>/catchup", methods=["POST"])
@csrf.exempt
def scan_catchup(token: str):
    """Let a patient tick off a dose they took but forgot to confirm."""
    if is_rate_limited(
        f"scan:{request.remote_addr}", SCAN_RATE_LIMIT, SCAN_RATE_WINDOW
    ):
        return "คำขอมากเกินไป กรุณารอสักครู่", 429

    patient = Patient.query.filter_by(scan_token=token).first_or_404()
    today = today_th()

    try:
        target = datetime.strptime(
            request.form.get("date", "").strip(), "%Y-%m-%d"
        ).date()
    except ValueError:
        flash("วันที่ไม่ถูกต้อง", "danger")
        return redirect(url_for("scan_patient", token=token))

    dose = next(
        (d for d in get_catchup_doses(patient, today) if d.date == target), None
    )
    if dose is None:
        flash(
            f"ยืนยันย้อนหลังได้เฉพาะ {CATCHUP_MAX_DAYS} วันล่าสุดที่ยังไม่ได้ยืนยัน "
            "หากเลยกว่านั้นกรุณาแจ้งเจ้าหน้าที่",
            "warning",
        )
        return redirect(url_for("scan_patient", token=token))

    if _confirm_dose(dose, "patient_late"):
        log_audit(
            "CATCHUP_DOSE", patient=patient,
            detail=f"ผู้ป่วยยืนยันย้อนหลังวันที่ {target}",
        )
        flash(
            f"บันทึกการกินยาย้อนหลังวันที่ {target.strftime('%d/%m/%Y')} เรียบร้อย",
            "success",
        )
    return redirect(url_for("scan_patient", token=token))


@bp.route("/scan/<token>/manifest.webmanifest")
def scan_manifest(token: str):
    """Web app manifest so a patient can add their page to the home screen."""
    patient = Patient.query.filter_by(scan_token=token).first_or_404()
    manifest = {
        "name": f"ยาวัณโรค — {patient.name}",
        "short_name": "ยาวัณโรค",
        "start_url": url_for("scan_patient", token=token),
        "scope": url_for("scan_patient", token=token),
        "display": "standalone",
        "background_color": "#e3f2fd",
        "theme_color": "#0d6efd",
        "lang": "th",
        "icons": [
            {
                "src": url_for("static", filename="icons/app-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": url_for("static", filename="icons/app-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
        ],
    }
    return jsonify(manifest)


# CSRF-exempt like scan_patient: the unguessable token in the URL is the
# auth secret, and the daily report cap bounds any forged submissions.
@bp.route("/scan/<token>/report", methods=["POST"])
@csrf.exempt
def scan_report(token: str):
    if is_rate_limited(
        f"scan:{request.remote_addr}", SCAN_RATE_LIMIT, SCAN_RATE_WINDOW
    ):
        return "คำขอมากเกินไป กรุณารอสักครู่", 429

    patient = Patient.query.filter_by(scan_token=token).first_or_404()
    today = today_th()

    category = request.form.get("category", "")
    if category not in SYMPTOM_CATEGORIES:
        flash("กรุณาเลือกอาการที่ต้องการแจ้ง", "danger")
        return redirect(url_for("scan_patient", token=token))

    today_start = datetime.combine(today, time.min)
    reports_today = SymptomReport.query.filter(
        SymptomReport.patient_id == patient.id,
        SymptomReport.reported_at >= today_start,
    ).count()
    if reports_today >= MAX_SYMPTOM_REPORTS_PER_DAY:
        flash(
            f"ส่งรายงานได้สูงสุด {MAX_SYMPTOM_REPORTS_PER_DAY} ครั้งต่อวัน "
            "หากอาการรุนแรงกรุณาติดต่อคลินิกโดยตรง",
            "warning",
        )
        return redirect(url_for("scan_patient", token=token))

    detail = request.form.get("detail", "").strip()[:SYMPTOM_DETAIL_MAX_LENGTH]
    report = SymptomReport(
        patient_id=patient.id,
        reported_at=datetime.now(TZ_THAI).replace(tzinfo=None),
        category=category,
        detail=detail or None,
        auto_response=build_auto_response(category),
        ticket_code=allocate_ticket_code(),
    )
    db.session.add(report)
    db.session.commit()
    log_audit(
        "SYMPTOM_REPORT", patient=patient,
        detail=SYMPTOM_CATEGORIES[category]["label"],
    )
    # Best-effort LINE alert to registered pharmacists (no-op if disabled).
    notify_new_symptom(report)
    flash("บันทึกการแจ้งอาการแล้ว กรุณาอ่านคำแนะนำเบื้องต้นด้านล่าง", "success")
    return redirect(url_for("scan_patient", token=token))

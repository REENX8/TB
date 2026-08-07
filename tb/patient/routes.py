"""Patient management and dose schedule routes."""
from __future__ import annotations

import csv
import json
from calendar import monthrange
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO

from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from tb.adherence import get_adherence_stats, get_adherence_stats_bulk
from tb.audit import log_audit
from tb.clinical import COMORBIDITY_OPTIONS, get_clinical_alerts, normalize_comorbidities
from tb.constants import DOSE_SOURCE_LABELS, OUTCOME_LABELS
from tb.extensions import db
from tb.models import MedicationDose, Patient
from tb.qr_utils import make_patient_token
from tb.regimen import (
    DEFAULT_INTENSIVE_DAYS,
    PHASE_CONTINUATION,
    calculate_regimen,
    parse_drug_form,
)
from tb.schedule import build_calendar, generate_schedule
from tb.security import staff_required
from tb.time_utils import safe_year_month, today_th
from tb.treatment import (
    current_phase,
    get_current_streak,
    get_milestones,
    get_treatment_progress,
)

bp = Blueprint("patient", __name__)

ALLERGIES_MAX_LENGTH = 500


def parse_optional_date(value: str | None):
    """Parse an ISO date from a form field; None when blank or malformed."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


@bp.route("/")
@staff_required
def index():
    today = today_th()
    patients = Patient.query.filter_by(archived=False).order_by(Patient.id).all()
    patient_ids = [p.id for p in patients]
    stats_map = get_adherence_stats_bulk(patient_ids, today)
    today_doses = {}
    if patient_ids:
        today_doses = {
            d.patient_id: d for d in MedicationDose.query.filter(
                MedicationDose.patient_id.in_(patient_ids),
                MedicationDose.date == today,
            ).all()
        }
    patient_stats = [
        {"patient": p, "stats": stats_map[p.id], "today_dose": today_doses.get(p.id)}
        for p in patients
    ]
    archived_patients = Patient.query.filter_by(archived=True).order_by(Patient.id).all()
    return render_template(
        "index.html",
        patient_stats=patient_stats,
        archived_patients=archived_patients,
    )


@bp.route("/patient/new", methods=["GET", "POST"])
@staff_required
def new_patient():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        hn = request.form.get("hn", "").strip()
        age = request.form.get("age", "0").strip()
        tb_no = request.form.get("tb_no", "").strip()
        weight = request.form.get("weight", "0").strip()
        tb_type = request.form.get("tb_type", "").strip()
        start_date_str = request.form.get("start_date", "").strip()
        days_str = request.form.get("days_of_medication", "180").strip()
        use_custom = request.form.get("custom_regimen") == "on"

        phone = request.form.get("phone", "").strip()
        if not all([name, hn, age, tb_no, weight, tb_type, start_date_str]):
            flash("กรุณากรอกข้อมูลให้ครบทุกช่อง", "danger")
            return render_template("create_patient.html", **_patient_form_context())
        try:
            start_date_obj = datetime.strptime(start_date_str, "%Y-%m-%d").date()
        except ValueError:
            flash("รูปแบบวันที่ไม่ถูกต้อง", "danger")
            return render_template("create_patient.html", **_patient_form_context())
        try:
            age_val = int(age)
            weight_val = float(weight)
            if weight_val <= 0:
                raise ValueError
            days_of_medication = int(days_str)
        except ValueError:
            flash("ค่าตัวเลขไม่ถูกต้อง", "danger")
            return render_template("create_patient.html", **_patient_form_context())

        intensive_days = _parse_intensive_days(request.form, days_of_medication)

        patient = Patient(
            name=name, hn=hn, age=age_val, tb_no=tb_no,
            weight=weight_val, tb_type=tb_type,
            start_date=start_date_obj, custom_regimen=use_custom,
            phone=phone or None,
            intensive_days=intensive_days,
            allergies=request.form.get("allergies", "").strip()[:ALLERGIES_MAX_LENGTH] or None,
            comorbidities=normalize_comorbidities(request.form.getlist("comorbidities")),
            next_appointment=parse_optional_date(request.form.get("next_appointment")),
        )
        db.session.add(patient)
        db.session.commit()
        patient.scan_token = make_patient_token(patient.id)
        db.session.commit()

        if use_custom:
            custom = parse_drug_form(
                request.form.getlist("drug_name"),
                request.form.getlist("drug_count"),
            )
            if not custom:
                flash("กรุณาระบุยาอย่างน้อย 1 รายการ", "danger")
                db.session.delete(patient)
                db.session.commit()
                return render_template("create_patient.html", **_patient_form_context())
            generate_schedule(
                patient, days_of_medication, regimen=custom,
                intensive_days=intensive_days,
            )
        else:
            generate_schedule(
                patient, days_of_medication, intensive_days=intensive_days,
            )

        log_audit("NEW_PATIENT", patient=patient,
                  detail=f"HN: {patient.hn}, weight: {patient.weight} kg")
        flash("เพิ่มผู้ป่วยสำเร็จ", "success")
        return redirect(url_for("view_patient", id=patient.id))
    return render_template("create_patient.html", **_patient_form_context())


def _patient_form_context() -> dict:
    return {
        "comorbidity_options": COMORBIDITY_OPTIONS,
        "default_intensive_days": DEFAULT_INTENSIVE_DAYS,
    }


def _parse_intensive_days(form, total_days: int) -> int | None:
    """Read the optional 2HRZE/4HR split; None keeps one regimen throughout."""
    if form.get("phased_regimen") != "on":
        return None
    try:
        value = int(form.get("intensive_days", DEFAULT_INTENSIVE_DAYS))
    except (TypeError, ValueError):
        return DEFAULT_INTENSIVE_DAYS
    if not 0 < value < total_days:
        return None
    return value


@bp.route("/patient/<int:id>")
@staff_required
def view_patient(id: int):
    patient = db.get_or_404(Patient, id)
    today = today_th()

    cal_year, cal_month = safe_year_month(
        request.args.get("year"), request.args.get("month"), today
    )

    calendar = build_calendar(patient, cal_year, cal_month)

    if cal_month == 1:
        prev_year, prev_month = cal_year - 1, 12
    else:
        prev_year, prev_month = cal_year, cal_month - 1
    if cal_month == 12:
        next_year, next_month = cal_year + 1, 1
    else:
        next_year, next_month = cal_year, cal_month + 1

    filter_start = request.args.get("from")
    filter_end = request.args.get("to")
    query = MedicationDose.query.filter_by(patient_id=patient.id)

    if filter_start:
        try:
            fs = datetime.strptime(filter_start, "%Y-%m-%d").date()
            query = query.filter(MedicationDose.date >= fs)
        except ValueError:
            pass
    if filter_end:
        try:
            fe = datetime.strptime(filter_end, "%Y-%m-%d").date()
            query = query.filter(MedicationDose.date <= fe)
        except ValueError:
            pass

    page = request.args.get("page", 1, type=int)
    per_page = 30
    pagination = query.order_by(MedicationDose.date).paginate(
        page=page, per_page=per_page, error_out=False
    )
    doses = pagination.items

    today_dose = MedicationDose.query.filter_by(
        patient_id=patient.id, date=today
    ).first()

    stats = get_adherence_stats(patient)

    current_regimen = (
        today_dose.medications if today_dose else calculate_regimen(patient.weight)
    )

    return render_template(
        "patient.html",
        patient=patient, doses=doses, pagination=pagination,
        calendar=calendar, calendar_year=cal_year, calendar_month=cal_month,
        prev_year=prev_year, prev_month=prev_month,
        next_year=next_year, next_month=next_month,
        today_dose=today_dose, today=today, stats=stats,
        filter_start=filter_start or None, filter_end=filter_end or None,
        outcome_labels=OUTCOME_LABELS,
        progress=get_treatment_progress(patient, today),
        streak=get_current_streak(patient, today),
        milestones=get_milestones(patient, today),
        clinical_alerts=get_clinical_alerts(patient, current_regimen),
        comorbidity_options=COMORBIDITY_OPTIONS,
    )


@bp.route("/patient/<int:id>/appointment", methods=["POST"])
@staff_required
def set_appointment(id: int):
    """Quick-set the next clinic visit from the patient page."""
    patient = db.get_or_404(Patient, id)
    raw = request.form.get("next_appointment", "").strip()
    appointment = parse_optional_date(raw)
    if raw and appointment is None:
        flash("รูปแบบวันที่นัดไม่ถูกต้อง", "danger")
        return redirect(url_for("view_patient", id=id))

    patient.next_appointment = appointment
    db.session.commit()
    log_audit(
        "SET_APPOINTMENT", patient=patient,
        detail=f"นัดครั้งถัดไป {appointment}" if appointment else "ล้างวันนัด",
    )
    flash(
        f"บันทึกวันนัดครั้งถัดไป {appointment.strftime('%d/%m/%Y')} เรียบร้อย"
        if appointment else "ล้างวันนัดเรียบร้อย",
        "success",
    )
    return redirect(url_for("view_patient", id=id))


@bp.route("/patient/<int:id>/edit", methods=["GET", "POST"])
@staff_required
def edit_patient(id: int):
    patient = db.get_or_404(Patient, id)
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        hn = request.form.get("hn", "").strip()
        tb_no = request.form.get("tb_no", "").strip()
        tb_type = request.form.get("tb_type", "").strip()
        try:
            age_val = int(request.form.get("age", "0"))
        except ValueError:
            flash("ค่าตัวเลขไม่ถูกต้อง", "danger")
            return render_template("edit_patient.html", patient=patient)
        phone = request.form.get("phone", "").strip()
        notes = request.form.get("notes", "").strip()
        if not all([name, hn, tb_no, tb_type]):
            flash("กรุณากรอกข้อมูลให้ครบ", "danger")
            return render_template(
                "edit_patient.html", patient=patient,
                outcome_labels=OUTCOME_LABELS,
                comorbidity_options=COMORBIDITY_OPTIONS,
            )
        patient.name = name
        patient.hn = hn
        patient.tb_no = tb_no
        patient.tb_type = tb_type
        patient.age = age_val
        patient.phone = phone or None
        patient.notes = notes or None
        patient.allergies = (
            request.form.get("allergies", "").strip()[:ALLERGIES_MAX_LENGTH] or None
        )
        patient.comorbidities = normalize_comorbidities(
            request.form.getlist("comorbidities")
        )
        patient.next_appointment = parse_optional_date(
            request.form.get("next_appointment")
        )
        outcome = request.form.get("outcome", "").strip()
        patient.outcome = outcome if outcome in OUTCOME_LABELS else ""
        db.session.commit()
        log_audit(
            "EDIT_PATIENT", patient=patient,
            detail=f"name={name}, HN={hn}, outcome={patient.outcome}",
        )
        flash("แก้ไขข้อมูลผู้ป่วยเรียบร้อย", "success")
        return redirect(url_for("view_patient", id=id))
    return render_template(
        "edit_patient.html", patient=patient, outcome_labels=OUTCOME_LABELS,
        comorbidity_options=COMORBIDITY_OPTIONS,
    )


@bp.route("/patient/<int:id>/archive", methods=["POST"])
@staff_required
def archive_patient(id: int):
    patient = db.get_or_404(Patient, id)
    patient.archived = True
    db.session.commit()
    log_audit("ARCHIVE", patient=patient)
    flash(
        f"เก็บประวัติผู้ป่วย {patient.name} เรียบร้อย (ยังสามารถคืนสถานะได้)",
        "info",
    )
    return redirect(url_for("index"))


@bp.route("/patient/<int:id>/restore", methods=["POST"])
@staff_required
def restore_patient(id: int):
    patient = db.get_or_404(Patient, id)
    patient.archived = False
    db.session.commit()
    log_audit("RESTORE", patient=patient)
    flash(f"คืนสถานะผู้ป่วย {patient.name} เรียบร้อย", "success")
    return redirect(url_for("index"))


@bp.route("/patient/<int:id>/delete", methods=["POST"])
@staff_required
def delete_patient(id: int):
    patient = db.get_or_404(Patient, id)
    name = patient.name
    log_audit("DELETE", detail=f"ลบผู้ป่วย {name} (HN: {patient.hn}) ถาวร")
    MedicationDose.query.filter_by(patient_id=id).delete()
    db.session.delete(patient)
    db.session.commit()
    flash(f"ลบข้อมูลผู้ป่วย {name} ถาวรเรียบร้อย", "success")
    return redirect(url_for("index"))


@bp.route("/patient/<int:id>/extend", methods=["GET", "POST"])
@staff_required
def extend_schedule(id: int):
    patient = db.get_or_404(Patient, id)

    last_dose = MedicationDose.query.filter_by(
        patient_id=patient.id
    ).order_by(MedicationDose.date.desc()).first()
    last_date = last_dose.date if last_dose else patient.start_date
    current_meds = (
        last_dose.medications if last_dose else calculate_regimen(patient.weight)
    )

    if request.method == "POST":
        action = request.form.get("action")

        if action == "add_days":
            extra_days_str = request.form.get("extra_days", "15").strip()
            try:
                extra_days = int(extra_days_str)
            except ValueError:
                flash("จำนวนวันไม่ถูกต้อง", "danger")
                return redirect(url_for("extend_schedule", id=id))

            use_custom = request.form.get("use_custom_meds") == "on"
            if use_custom:
                regimen = parse_drug_form(
                    request.form.getlist("drug_name"),
                    request.form.getlist("drug_count"),
                )
                if not regimen:
                    regimen = current_meds
            else:
                regimen = current_meds

            start = last_date + timedelta(days=1)
            meds_json = json.dumps(regimen)
            rows = [
                {
                    "patient_id": patient.id,
                    "date": start + timedelta(days=i),
                    "medications_json": meds_json,
                    "taken": False,
                    "taken_time": None,
                }
                for i in range(extra_days)
            ]
            db.session.execute(MedicationDose.__table__.insert(), rows)
            db.session.commit()
            log_audit(
                "EXTEND_SCHEDULE", patient=patient,
                detail=f"เพิ่ม {extra_days} วัน ตั้งแต่ {start}",
            )
            flash(f"เพิ่ม {extra_days} วัน (ตั้งแต่ {start.strftime('%Y-%m-%d')})", "success")

        elif action == "remove_days":
            remove_days_str = request.form.get("remove_days", "1").strip()
            try:
                remove_days = int(remove_days_str)
                if remove_days < 1:
                    raise ValueError
            except ValueError:
                flash("จำนวนวันไม่ถูกต้อง", "danger")
                return redirect(url_for("extend_schedule", id=id))

            future_untaken = (
                MedicationDose.query
                .filter_by(patient_id=patient.id, taken=False)
                .filter(MedicationDose.date >= today_th())
                .order_by(MedicationDose.date.desc())
                .limit(remove_days)
                .all()
            )
            if not future_untaken:
                flash(
                    "ไม่มีวันที่สามารถลดได้ (ต้องเป็นวันที่ยังไม่ได้กินและยังไม่ถึง)",
                    "warning",
                )
                return redirect(url_for("extend_schedule", id=id))
            actual = len(future_untaken)
            for dose in future_untaken:
                db.session.delete(dose)
            db.session.commit()
            log_audit(
                "REMOVE_DAYS", patient=patient,
                detail=f"ลด {actual} วันออกจากตาราง",
            )
            flash(f"ลด {actual} วันออกจากตารางยาแล้ว", "success")

        elif action == "update_future":
            regimen = parse_drug_form(
                request.form.getlist("drug_name"),
                request.form.getlist("drug_count"),
            )
            if regimen:
                today = today_th()
                updated = db.session.execute(
                    MedicationDose.__table__.update()
                    .where(MedicationDose.__table__.c.patient_id == patient.id)
                    .where(MedicationDose.__table__.c.date >= today)
                    .where(MedicationDose.__table__.c.taken == False)
                    .values(medications_json=json.dumps(regimen))
                )
                db.session.commit()
                log_audit(
                    "UPDATE_FUTURE", patient=patient,
                    detail=f"อัปเดตยา {updated.rowcount} วัน: {regimen}",
                )
                flash(f"อัปเดตยาสำหรับ {updated.rowcount} วันที่เหลือ", "success")
            else:
                flash("กรุณาระบุยาอย่างน้อย 1 รายการ", "danger")

        elif action == "stop_future":
            today = today_th()
            updated = db.session.execute(
                MedicationDose.__table__.update()
                .where(MedicationDose.__table__.c.patient_id == patient.id)
                .where(MedicationDose.__table__.c.date >= today)
                .where(MedicationDose.__table__.c.taken == False)
                .values(medications_json=json.dumps({}))
            )
            db.session.commit()
            log_audit(
                "STOP_FUTURE", patient=patient,
                detail=f"หยุดยา {updated.rowcount} วันที่เหลือ",
            )
            flash(f"หยุดยาสำหรับ {updated.rowcount} วันที่เหลือ", "success")

        return redirect(url_for("view_patient", id=id))

    removable_days = MedicationDose.query.filter_by(
        patient_id=patient.id, taken=False
    ).filter(MedicationDose.date >= today_th()).count()

    return render_template(
        "extend_schedule.html",
        patient=patient,
        last_date=last_date,
        current_meds=current_meds,
        removable_days=removable_days,
    )


def _rewrite_future_doses(patient: Patient, today: date) -> None:
    """Recalculate untaken future doses for the patient's current weight.

    Phase-aware: days still inside the intensive phase keep the four-drug
    regimen while later days keep the continuation regimen, so recalculating
    a weight never silently re-adds PZA/EMB to the continuation phase.
    """
    intensive = calculate_regimen(patient.weight)
    base = (
        MedicationDose.__table__.update()
        .where(MedicationDose.__table__.c.patient_id == patient.id)
        .where(MedicationDose.__table__.c.date >= today)
        .where(MedicationDose.__table__.c.taken == False)
    )
    _phase, phase_end = current_phase(patient, today)
    if phase_end is None:
        db.session.execute(base.values(medications_json=json.dumps(intensive)))
        return

    continuation = calculate_regimen(patient.weight, phase=PHASE_CONTINUATION)
    if phase_end >= today:
        db.session.execute(
            base.where(MedicationDose.__table__.c.date <= phase_end)
            .values(medications_json=json.dumps(intensive))
        )
    db.session.execute(
        base.where(MedicationDose.__table__.c.date > phase_end)
        .values(medications_json=json.dumps(continuation))
    )


@bp.route("/patient/<int:id>/update_weight", methods=["POST"])
@staff_required
def update_weight(id: int):
    patient = db.get_or_404(Patient, id)
    try:
        new_weight = float(request.form.get("weight", "").strip())
        if new_weight <= 0:
            raise ValueError
    except ValueError:
        flash("น้ำหนักไม่ถูกต้อง", "danger")
        return redirect(url_for("view_patient", id=id))

    patient.weight = new_weight
    db.session.commit()

    if not patient.custom_regimen:
        today = today_th()
        _rewrite_future_doses(patient, today)
        db.session.commit()
        log_audit(
            "UPDATE_WEIGHT", patient=patient,
            detail=f"น้ำหนักใหม่ {new_weight} kg, คำนวณยาใหม่",
        )
        flash(f"อัปเดตน้ำหนัก {new_weight} kg และคำนวณยาใหม่เรียบร้อย", "success")
    else:
        log_audit(
            "UPDATE_WEIGHT", patient=patient,
            detail=f"น้ำหนักใหม่ {new_weight} kg (custom regimen)",
        )
        flash(f"อัปเดตน้ำหนัก {new_weight} kg (สูตรยาเฉพาะไม่เปลี่ยนแปลง)", "info")

    return redirect(url_for("view_patient", id=id))


@bp.route("/patient/<int:id>/export_csv")
@staff_required
def export_csv(id: int):
    patient = db.get_or_404(Patient, id)
    doses = MedicationDose.query.filter_by(patient_id=id).order_by(MedicationDose.date).all()
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        ["วันที่", "รายการยา", "สถานะ", "เวลาที่กิน", "ยืนยันโดย"]
    )
    for dose in doses:
        meds_str = ", ".join(f"{k}: {v}" for k, v in dose.medications.items())
        status = "กินแล้ว" if dose.taken else "ยังไม่ได้กิน"
        taken_time = dose.taken_time.strftime("%Y-%m-%d %H:%M") if dose.taken_time else ""
        source = DOSE_SOURCE_LABELS.get(dose.taken_source, "") if dose.taken else ""
        if dose.taken and dose.taken_by:
            source = f"{source} ({dose.taken_by})" if source else dose.taken_by
        writer.writerow(
            [dose.date.strftime("%Y-%m-%d"), meds_str, status, taken_time, source]
        )
    output.seek(0)
    filename = f"patient_{patient.hn}_{today_th()}.csv"
    return send_file(
        BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype="text/csv",
        as_attachment=True,
        download_name=filename,
    )


@bp.route("/patient/<int:id>/print")
@staff_required
def print_schedule(id: int):
    patient = db.get_or_404(Patient, id)
    today = today_th()
    year, month = safe_year_month(
        request.args.get("year"), request.args.get("month"), today
    )
    _, last_day = monthrange(year, month)
    doses = MedicationDose.query.filter(
        MedicationDose.patient_id == id,
        MedicationDose.date >= date(year, month, 1),
        MedicationDose.date <= date(year, month, last_day),
    ).order_by(MedicationDose.date).all()
    all_drugs = list(dict.fromkeys(k for d in doses for k in d.medications))
    prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    return render_template(
        "print_schedule.html",
        patient=patient, doses=doses, all_drugs=all_drugs,
        year=year, month=month, today=today,
        prev_year=prev_year, prev_month=prev_month,
        next_year=next_year, next_month=next_month,
    )


@bp.route("/patient/<int:id>/regenerate_token", methods=["POST"])
@staff_required
def regenerate_token(id: int):
    patient = db.get_or_404(Patient, id)
    patient.scan_token = make_patient_token()
    db.session.commit()
    log_audit("REGEN_TOKEN", patient=patient)
    flash("สร้าง QR Code ใหม่เรียบร้อย — QR เก่าจะใช้ไม่ได้แล้ว", "success")
    return redirect(url_for("qr_code_page", patient_id=id))

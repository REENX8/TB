"""Patient CRUD and schedule generation tests."""
from __future__ import annotations

from datetime import date, timedelta


def test_create_patient_generates_scan_token_and_doses(staff_client):
    from tb.extensions import db
    from tb.models import MedicationDose, Patient

    resp = staff_client.post(
        "/patient/new",
        data={
            "name": "สมหญิง ทดสอบ",
            "hn": "HN100",
            "age": "35",
            "tb_no": "TB100",
            "weight": "52",
            "tb_type": "PTB",
            "start_date": "2026-04-01",
            "days_of_medication": "180",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    patient = db.session.query(Patient).filter_by(hn="HN100").first()
    assert patient is not None
    assert patient.scan_token is not None
    assert len(patient.scan_token) > 30
    dose_count = db.session.query(MedicationDose).filter_by(patient_id=patient.id).count()
    assert dose_count == 180


def test_edit_patient_updates_and_writes_audit(staff_client, make_patient):
    from tb.extensions import db
    from tb.models import AuditLog, Patient

    patient = make_patient()
    resp = staff_client.post(
        f"/patient/{patient.id}/edit",
        data={
            "name": "Updated Name",
            "hn": patient.hn,
            "tb_no": patient.tb_no,
            "tb_type": patient.tb_type,
            "age": "50",
            "phone": "0812345678",
            "notes": "allergic",
            "outcome": "cured",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    updated = db.session.get(Patient, patient.id)
    assert updated.name == "Updated Name"
    assert updated.age == 50
    assert updated.outcome == "cured"
    log = db.session.query(AuditLog).filter_by(action="EDIT_PATIENT").first()
    assert log is not None
    assert log.patient_id == patient.id


def test_archive_then_restore_patient(staff_client, make_patient):
    from tb.extensions import db
    from tb.models import Patient

    patient = make_patient()
    staff_client.post(f"/patient/{patient.id}/archive", follow_redirects=False)
    assert db.session.get(Patient, patient.id).archived is True

    staff_client.post(f"/patient/{patient.id}/restore", follow_redirects=False)
    assert db.session.get(Patient, patient.id).archived is False


def test_delete_patient_removes_doses(staff_client, make_patient):
    from tb.extensions import db
    from tb.models import MedicationDose, Patient

    patient = make_patient()
    pid = patient.id
    staff_client.post(f"/patient/{pid}/delete", follow_redirects=False)
    assert db.session.get(Patient, pid) is None
    assert db.session.query(MedicationDose).filter_by(patient_id=pid).count() == 0


def test_update_weight_recomputes_future_meds(staff_client, make_patient):
    import json

    from tb.extensions import db
    from tb.models import MedicationDose

    patient = make_patient(weight=45.0, start_date=date(2026, 4, 1))
    staff_client.post(
        f"/patient/{patient.id}/update_weight",
        data={"weight": "72"},
        follow_redirects=False,
    )
    future_dose = db.session.query(MedicationDose).filter_by(patient_id=patient.id).order_by(
        MedicationDose.date.desc()
    ).first()
    meds = json.loads(future_dose.medications_json)
    assert meds.get("PZA 500mg") == 4


def test_create_patient_with_phased_regimen_and_clinical_profile(staff_client):
    from tb.extensions import db
    from tb.models import MedicationDose, Patient

    resp = staff_client.post(
        "/patient/new",
        data={
            "name": "ผู้ป่วยแบ่งระยะ",
            "hn": "HN201",
            "age": "45",
            "tb_no": "TB201",
            "weight": "55",
            "tb_type": "Pulmonary TB",
            "start_date": "2026-04-01",
            "days_of_medication": "180",
            "phased_regimen": "on",
            "intensive_days": "60",
            "allergies": "Streptomycin",
            "comorbidities": ["hiv", "not_a_real_condition"],
            "next_appointment": "2026-05-01",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    patient = db.session.query(Patient).filter_by(hn="HN201").first()
    assert patient.intensive_days == 60
    assert patient.comorbidity_keys == ["hiv"]
    assert patient.allergy_list == ["Streptomycin"]
    assert patient.next_appointment == date(2026, 5, 1)

    doses = (
        db.session.query(MedicationDose)
        .filter_by(patient_id=patient.id)
        .order_by(MedicationDose.date)
        .all()
    )
    assert "PZA 500mg" in doses[59].medications
    assert "PZA 500mg" not in doses[60].medications


def test_create_patient_without_phase_switch_keeps_one_regimen(staff_client):
    from tb.extensions import db
    from tb.models import Patient

    staff_client.post(
        "/patient/new",
        data={
            "name": "ผู้ป่วยปกติ",
            "hn": "HN202",
            "age": "45",
            "tb_no": "TB202",
            "weight": "55",
            "tb_type": "Pulmonary TB",
            "start_date": "2026-04-01",
            "days_of_medication": "180",
            "intensive_days": "60",
        },
    )
    assert db.session.query(Patient).filter_by(hn="HN202").first().intensive_days is None


def test_weight_update_preserves_the_continuation_phase(staff_client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import MedicationDose

    patient = make_patient(
        start_date=frozen_today - timedelta(days=10), days=180, intensive_days=60,
    )
    staff_client.post(f"/patient/{patient.id}/update_weight", data={"weight": "75"})
    db.session.expire_all()

    doses = (
        db.session.query(MedicationDose)
        .filter_by(patient_id=patient.id)
        .order_by(MedicationDose.date)
        .all()
    )
    # Recalculated for the new weight, but still split at the phase boundary.
    assert doses[59].medications["PZA 500mg"] == 4
    assert "PZA 500mg" not in doses[60].medications
    assert doses[60].medications["INH 100mg"] == 3


def test_patient_page_shows_clinical_alert(staff_client, make_patient):
    patient = make_patient(allergies="Rifampicin", comorbidities="liver")
    body = staff_client.get(f"/patient/{patient.id}").get_data(as_text=True)
    assert "ประวัติแพ้ยาตรงกับยาในตาราง" in body
    assert "LFT" in body


def test_csv_export_records_who_confirmed_the_dose(staff_client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import MedicationDose

    patient = make_patient(start_date=frozen_today, days=3)
    dose = (
        db.session.query(MedicationDose)
        .filter_by(patient_id=patient.id, date=frozen_today)
        .first()
    )
    staff_client.post(f"/patient/{patient.id}/mark/{dose.id}")

    body = staff_client.get(f"/patient/{patient.id}/export_csv").get_data(as_text=True)
    assert "ยืนยันโดย" in body
    assert "เจ้าหน้าที่บันทึก (DOT)" in body

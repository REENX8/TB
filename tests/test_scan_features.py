"""Patient-facing scan page features: catch-up, receipts, manifest."""
from __future__ import annotations

from datetime import timedelta


def _doses(patient):
    from tb.models import MedicationDose

    return (
        MedicationDose.query.filter_by(patient_id=patient.id)
        .order_by(MedicationDose.date)
        .all()
    )


def test_scan_confirm_records_patient_source(client, make_patient, frozen_today):
    from tb.extensions import db

    patient = make_patient(start_date=frozen_today, days=10)
    client.post(f"/scan/{patient.scan_token}")
    db.session.expire_all()

    dose = _doses(patient)[0]
    assert dose.taken is True
    assert dose.taken_source == "patient"


def test_catchup_confirms_a_missed_recent_dose(client, make_patient, frozen_today):
    from tb.extensions import db

    patient = make_patient(start_date=frozen_today - timedelta(days=3), days=10)
    yesterday = frozen_today - timedelta(days=1)

    resp = client.post(
        f"/scan/{patient.scan_token}/catchup",
        data={"date": yesterday.strftime("%Y-%m-%d")},
    )
    assert resp.status_code == 302
    db.session.expire_all()

    dose = next(d for d in _doses(patient) if d.date == yesterday)
    assert dose.taken is True
    assert dose.taken_source == "patient_late"
    assert dose.taken_time is not None


def test_catchup_rejects_dates_outside_the_window(client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.scan.routes import CATCHUP_MAX_DAYS

    patient = make_patient(
        start_date=frozen_today - timedelta(days=20), days=30,
    )
    too_old = frozen_today - timedelta(days=CATCHUP_MAX_DAYS + 1)

    client.post(
        f"/scan/{patient.scan_token}/catchup",
        data={"date": too_old.strftime("%Y-%m-%d")},
    )
    db.session.expire_all()
    dose = next(d for d in _doses(patient) if d.date == too_old)
    assert dose.taken is False


def test_catchup_cannot_confirm_a_future_date(client, make_patient, frozen_today):
    from tb.extensions import db

    patient = make_patient(start_date=frozen_today, days=10)
    tomorrow = frozen_today + timedelta(days=1)

    client.post(
        f"/scan/{patient.scan_token}/catchup",
        data={"date": tomorrow.strftime("%Y-%m-%d")},
    )
    db.session.expire_all()
    dose = next(d for d in _doses(patient) if d.date == tomorrow)
    assert dose.taken is False


def test_catchup_with_malformed_date_is_rejected(client, make_patient, frozen_today):
    patient = make_patient(start_date=frozen_today, days=10)
    resp = client.post(
        f"/scan/{patient.scan_token}/catchup", data={"date": "not-a-date"}
    )
    assert resp.status_code == 302


def test_catchup_skips_days_with_no_medication(client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.scan.routes import get_catchup_doses

    patient = make_patient(start_date=frozen_today - timedelta(days=2), days=10)
    stopped = _doses(patient)[0]
    stopped.medications = {}
    db.session.commit()

    dates = [d.date for d in get_catchup_doses(patient, frozen_today)]
    assert stopped.date not in dates


def test_opening_scan_page_marks_reply_as_seen(client, make_patient, frozen_today):
    from datetime import datetime

    from tb.extensions import db
    from tb.models import SymptomReport

    patient = make_patient(start_date=frozen_today, days=10)
    report = SymptomReport(
        patient_id=patient.id,
        reported_at=datetime(2026, 4, 17, 8, 0),
        category="nausea",
        auto_response="…",
        status="replied",
        pharmacist_reply="กินยาพร้อมอาหารนะคะ",
        replied_by="pharm",
        replied_at=datetime(2026, 4, 17, 9, 0),
    )
    db.session.add(report)
    db.session.commit()

    resp = client.get(f"/scan/{patient.scan_token}")
    assert resp.status_code == 200
    assert "กินยาพร้อมอาหารนะคะ" in resp.get_data(as_text=True)

    db.session.expire_all()
    assert db.session.get(SymptomReport, report.id).reply_seen_at is not None


def test_manifest_points_at_the_patients_own_page(client, make_patient, frozen_today):
    patient = make_patient(start_date=frozen_today, days=10)
    resp = client.get(f"/scan/{patient.scan_token}/manifest.webmanifest")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["start_url"] == f"/scan/{patient.scan_token}"
    assert data["display"] == "standalone"
    assert len(data["icons"]) == 2


def test_manifest_requires_a_valid_token(client):
    assert client.get("/scan/badtoken/manifest.webmanifest").status_code == 404


def test_scan_page_shows_progress_and_appointment(client, make_patient, frozen_today):
    patient = make_patient(
        start_date=frozen_today - timedelta(days=9), days=180,
        intensive_days=60, next_appointment=frozen_today + timedelta(days=2),
    )
    body = client.get(f"/scan/{patient.scan_token}").get_data(as_text=True)

    assert "ความคืบหน้าการรักษา" in body
    assert "ระยะเข้มข้น" in body
    assert "นัดครั้งถัดไป" in body


def test_staff_marking_a_dose_records_dot_source(staff_client, make_patient, frozen_today):
    from tb.extensions import db

    patient = make_patient(start_date=frozen_today, days=10)
    dose = _doses(patient)[0]
    staff_client.post(f"/patient/{patient.id}/mark/{dose.id}")

    db.session.expire_all()
    refreshed = _doses(patient)[0]
    assert refreshed.taken_source == "staff"
    assert refreshed.taken_by == "testuser"


def test_unmarking_clears_the_confirmation_source(staff_client, make_patient, frozen_today):
    from tb.extensions import db

    patient = make_patient(start_date=frozen_today, days=10)
    dose = _doses(patient)[0]
    staff_client.post(f"/patient/{patient.id}/mark/{dose.id}")
    staff_client.post(f"/patient/{patient.id}/unmark/{dose.id}")

    db.session.expire_all()
    refreshed = _doses(patient)[0]
    assert refreshed.taken is False
    assert refreshed.taken_source is None
    assert refreshed.taken_by is None

"""Next-visit tracking tests."""
from __future__ import annotations

from datetime import timedelta


def test_set_appointment_from_patient_page(staff_client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import Patient

    patient = make_patient(start_date=frozen_today, days=30)
    target = frozen_today + timedelta(days=14)

    resp = staff_client.post(
        f"/patient/{patient.id}/appointment",
        data={"next_appointment": target.strftime("%Y-%m-%d")},
    )
    assert resp.status_code == 302
    assert db.session.get(Patient, patient.id).next_appointment == target


def test_clearing_appointment_is_allowed(staff_client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import Patient

    patient = make_patient(
        start_date=frozen_today, days=30,
        next_appointment=frozen_today + timedelta(days=5),
    )
    staff_client.post(f"/patient/{patient.id}/appointment", data={"next_appointment": ""})
    assert db.session.get(Patient, patient.id).next_appointment is None


def test_malformed_appointment_date_is_rejected(staff_client, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import Patient

    original = frozen_today + timedelta(days=5)
    patient = make_patient(start_date=frozen_today, days=30, next_appointment=original)

    staff_client.post(
        f"/patient/{patient.id}/appointment", data={"next_appointment": "31/12/2026"}
    )
    assert db.session.get(Patient, patient.id).next_appointment == original


def test_appointments_are_split_into_overdue_today_and_upcoming(
    app, make_patient, frozen_today
):
    from tb.models import Patient
    from tb.report.routes import collect_appointments

    make_patient(hn="A1", next_appointment=frozen_today - timedelta(days=3), days=5)
    make_patient(hn="A2", next_appointment=frozen_today, days=5)
    make_patient(hn="A3", next_appointment=frozen_today + timedelta(days=2), days=5)
    make_patient(hn="A4", next_appointment=frozen_today + timedelta(days=30), days=5)
    make_patient(hn="A5", days=5)

    result = collect_appointments(Patient.query.all(), frozen_today)

    assert [e["patient"].hn for e in result["overdue"]] == ["A1"]
    assert [e["patient"].hn for e in result["today"]] == ["A2"]
    assert [e["patient"].hn for e in result["upcoming"]] == ["A3"]


def test_appointment_page_lists_patients(staff_client, make_patient, frozen_today):
    make_patient(name="นัดวันนี้", next_appointment=frozen_today, days=5)
    body = staff_client.get("/dashboard/appointments").get_data(as_text=True)
    assert "นัดวันนี้" in body


def test_dashboard_shows_appointment_card(staff_client, make_patient, frozen_today):
    make_patient(next_appointment=frozen_today - timedelta(days=1), days=5)
    body = staff_client.get("/dashboard").get_data(as_text=True)
    assert "เลยนัด" in body

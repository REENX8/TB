"""Daily digest tests."""
from __future__ import annotations

from datetime import timedelta


def test_digest_requires_token_or_admin(client):
    assert client.get("/tasks/daily-digest").status_code == 403


def test_digest_rejects_a_wrong_token(app, client):
    app.config["TASK_TOKEN"] = "s3cret"
    assert client.get("/tasks/daily-digest?key=nope").status_code == 403


def test_digest_accepts_the_configured_token(app, client, make_patient, frozen_today):
    app.config["TASK_TOKEN"] = "s3cret"
    make_patient(start_date=frozen_today, days=10)

    resp = client.get("/tasks/daily-digest?key=s3cret")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["ok"] is True
    assert payload["missed_today"] == 1
    assert payload["recipients"] == 0  # LINE not configured in tests


def test_digest_accepts_the_token_header(app, client, frozen_today):
    app.config["TASK_TOKEN"] = "s3cret"
    resp = client.get("/tasks/daily-digest", headers={"X-Task-Token": "s3cret"})
    assert resp.status_code == 200


def test_admin_session_can_trigger_digest(app, admin_client, frozen_today):
    resp = admin_client.get("/tasks/daily-digest")
    assert resp.status_code == 200


def test_nurse_session_cannot_trigger_digest(app, nurse_client):
    assert nurse_client.get("/tasks/daily-digest").status_code == 403


def test_summary_collects_the_days_worklist(app, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import MedicationDose, SymptomReport
    from tb.tasks.routes import build_daily_summary

    missed = make_patient(name="ขาดยา", hn="D1", start_date=frozen_today, days=10)
    taken = make_patient(name="กินแล้ว", hn="D2", start_date=frozen_today, days=10)
    make_patient(
        name="นัดวันนี้", hn="D3", start_date=frozen_today, days=10,
        next_appointment=frozen_today,
    )

    dose = MedicationDose.query.filter_by(
        patient_id=taken.id, date=frozen_today
    ).first()
    dose.taken = True
    db.session.add(SymptomReport(
        patient_id=missed.id, category="nausea", status="new",
    ))
    db.session.commit()

    summary = build_daily_summary(frozen_today)
    assert [p.name for p in summary["missed_today"]] == ["ขาดยา", "นัดวันนี้"]
    assert [p.name for p in summary["appointments_today"]] == ["นัดวันนี้"]
    assert summary["waiting_symptoms"] == 1


def test_summary_flags_overdue_appointments(app, make_patient, frozen_today):
    from tb.tasks.routes import build_daily_summary

    make_patient(
        name="เลยนัด", hn="D9", start_date=frozen_today, days=10,
        next_appointment=frozen_today - timedelta(days=2),
    )
    summary = build_daily_summary(frozen_today)
    assert [p.name for p in summary["appointments_overdue"]] == ["เลยนัด"]


def test_digest_text_lists_the_key_sections(app, make_patient, frozen_today):
    from tb.tasks.routes import build_daily_summary, format_digest

    make_patient(name="สมชาย", start_date=frozen_today, days=10)
    text = format_digest(build_daily_summary(frozen_today))

    assert "สรุปงานประจำวัน" in text
    assert "สมชาย" in text


def test_digest_says_all_clear_when_nothing_pending(app, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import MedicationDose
    from tb.tasks.routes import build_daily_summary, format_digest

    patient = make_patient(start_date=frozen_today, days=10)
    dose = MedicationDose.query.filter_by(
        patient_id=patient.id, date=frozen_today
    ).first()
    dose.taken = True
    db.session.commit()

    assert "ยืนยันกินยาครบทุกรายแล้ว" in format_digest(build_daily_summary(frozen_today))

"""Treatment phase, progress, streak and milestone tests."""
from __future__ import annotations

from datetime import timedelta


def test_continuation_regimen_keeps_only_inh_and_rifampicin():
    from tb.regimen import PHASE_CONTINUATION, calculate_regimen

    intensive = calculate_regimen(55.0)
    continuation = calculate_regimen(55.0, phase=PHASE_CONTINUATION)

    assert set(intensive) == {
        "INH 100mg", "Rifampicin 300mg", "PZA 500mg", "EMB 500mg",
    }
    assert set(continuation) == {"INH 100mg", "Rifampicin 300mg"}
    assert continuation["INH 100mg"] == intensive["INH 100mg"]


def test_continuation_of_custom_regimen_without_hr_is_unchanged():
    from tb.regimen import continuation_from

    custom = {"Levofloxacin 500mg": 1, "Amikacin 500mg/2ml": 1}
    assert continuation_from(custom) == custom


def test_phased_schedule_switches_regimen_after_intensive_days(app, make_patient):
    from tb.models import MedicationDose

    patient = make_patient(days=90, intensive_days=60)
    doses = MedicationDose.query.filter_by(patient_id=patient.id).order_by(
        MedicationDose.date
    ).all()

    assert len(doses) == 90
    assert "PZA 500mg" in doses[0].medications
    assert "PZA 500mg" in doses[59].medications
    assert "PZA 500mg" not in doses[60].medications
    assert set(doses[60].medications) == {"INH 100mg", "Rifampicin 300mg"}


def test_schedule_without_intensive_days_is_uniform(app, make_patient):
    from tb.models import MedicationDose

    patient = make_patient(days=30)
    doses = MedicationDose.query.filter_by(patient_id=patient.id).all()
    assert len({d.medications_json for d in doses}) == 1


def test_intensive_days_beyond_course_length_is_ignored(app, make_patient):
    from tb.models import MedicationDose

    patient = make_patient(days=30, intensive_days=60)
    doses = MedicationDose.query.filter_by(patient_id=patient.id).all()
    assert len({d.medications_json for d in doses}) == 1
    assert all("PZA 500mg" in d.medications for d in doses)


def test_progress_reports_day_number_and_phase(app, make_patient, frozen_today):
    from tb.treatment import get_treatment_progress

    # Day 1 of treatment is 10 days before "today".
    patient = make_patient(
        start_date=frozen_today - timedelta(days=9), days=180, intensive_days=60,
    )
    progress = get_treatment_progress(patient)

    assert progress["total_days"] == 180
    assert progress["day_number"] == 10
    assert progress["days_left"] == 170
    assert progress["phase"] == "intensive"
    assert progress["days_to_phase_change"] == 51


def test_progress_switches_to_continuation_phase(app, make_patient, frozen_today):
    from tb.treatment import get_treatment_progress

    patient = make_patient(
        start_date=frozen_today - timedelta(days=100), days=180, intensive_days=60,
    )
    progress = get_treatment_progress(patient)
    assert progress["phase"] == "continuation"
    assert progress["days_to_phase_change"] is None


def test_progress_without_phases_reports_no_phase(app, make_patient, frozen_today):
    from tb.treatment import get_treatment_progress

    patient = make_patient(start_date=frozen_today, days=180)
    assert get_treatment_progress(patient)["phase"] is None


def test_streak_counts_consecutive_taken_days(app, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import MedicationDose
    from tb.treatment import get_current_streak

    patient = make_patient(start_date=frozen_today - timedelta(days=9), days=30)
    doses = MedicationDose.query.filter_by(patient_id=patient.id).order_by(
        MedicationDose.date
    ).all()
    # Take days 1-3 (broken), then days 5-9; day 10 is today and still pending.
    for index in (0, 1, 2, 4, 5, 6, 7, 8):
        doses[index].taken = True
    db.session.commit()

    # Yesterday backwards: 5 consecutive taken days, today skipped as pending.
    assert get_current_streak(patient) == 5


def test_streak_breaks_on_missed_past_day(app, make_patient, frozen_today):
    from tb.extensions import db
    from tb.models import MedicationDose
    from tb.treatment import get_current_streak

    patient = make_patient(start_date=frozen_today - timedelta(days=4), days=30)
    doses = MedicationDose.query.filter_by(patient_id=patient.id).order_by(
        MedicationDose.date
    ).all()
    doses[0].taken = True
    doses[1].taken = True
    db.session.commit()

    assert get_current_streak(patient) == 0


def test_milestones_flag_due_and_overdue_checks(app, make_patient, frozen_today):
    from tb.treatment import get_milestones, get_upcoming_milestones

    # Intensive phase ends in 3 days → month-2 sputum check is due soon.
    patient = make_patient(
        start_date=frozen_today - timedelta(days=56), days=180, intensive_days=60,
    )
    milestones = get_milestones(patient)
    month2 = milestones[0]

    assert month2["days_until"] == 3
    assert month2["due_soon"] is True
    assert month2["overdue"] is False
    assert [m["label"] for m in get_upcoming_milestones(patient)] == [month2["label"]]

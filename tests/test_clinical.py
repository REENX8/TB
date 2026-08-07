"""Clinical safety alert tests."""
from __future__ import annotations

from types import SimpleNamespace


def _patient(age=40, allergies=None, comorbidities=None):
    """Lightweight stand-in — get_clinical_alerts only reads these fields."""
    from tb.models import Patient

    return Patient(
        name="ทดสอบ", hn="HN9", age=age, tb_no="TB9", weight=55.0,
        tb_type="PTB", start_date=SimpleNamespace(),
        allergies=allergies, comorbidities=comorbidities,
    )


STANDARD = {
    "INH 100mg": 3, "Rifampicin 300mg": 2, "PZA 500mg": 3, "EMB 500mg": 2,
}


def test_no_alerts_for_healthy_adult():
    from tb.clinical import get_clinical_alerts

    assert get_clinical_alerts(_patient(), STANDARD) == []


def test_allergy_matching_drug_raises_danger_alert():
    from tb.clinical import get_clinical_alerts

    alerts = get_clinical_alerts(_patient(allergies="Rifampicin"), STANDARD)
    assert alerts[0]["level"] == "danger"
    assert "Rifampicin 300mg" in alerts[0]["text"]


def test_thai_allergy_text_matches_drug():
    from tb.clinical import get_clinical_alerts

    alerts = get_clinical_alerts(_patient(allergies="แพ้ไรแฟมปิซิน อย่างรุนแรง"), STANDARD)
    assert any(a["level"] == "danger" for a in alerts)


def test_allergy_not_in_regimen_is_silent():
    from tb.clinical import get_clinical_alerts

    alerts = get_clinical_alerts(_patient(allergies="Streptomycin"), STANDARD)
    assert alerts == []


def test_liver_disease_flags_hepatotoxic_drugs():
    from tb.clinical import get_clinical_alerts

    alerts = get_clinical_alerts(_patient(comorbidities="liver"), STANDARD)
    assert alerts[0]["level"] == "danger"
    assert "LFT" in alerts[0]["text"]


def test_pregnancy_blocks_injectable_drugs():
    from tb.clinical import get_clinical_alerts

    regimen = {"INH 100mg": 3, "Streptomycin 1g/vial": 1}
    alerts = get_clinical_alerts(_patient(comorbidities="pregnancy"), regimen)
    levels = {a["level"] for a in alerts}
    assert "danger" in levels
    assert any("Streptomycin" in a["text"] for a in alerts)


def test_hiv_patient_gets_b6_and_arv_interaction_notes():
    from tb.clinical import get_clinical_alerts

    alerts = get_clinical_alerts(_patient(comorbidities="hiv"), STANDARD)
    texts = " ".join(a["text"] for a in alerts)
    assert "B6" in texts
    assert "ยาต้านไวรัส" in texts


def test_gout_only_flagged_when_pza_present():
    from tb.clinical import get_clinical_alerts

    assert get_clinical_alerts(_patient(comorbidities="gout"), STANDARD)
    continuation = {"INH 100mg": 3, "Rifampicin 300mg": 2}
    assert get_clinical_alerts(_patient(comorbidities="gout"), continuation) == []


def test_elderly_patient_gets_hepatotoxicity_note():
    from tb.clinical import get_clinical_alerts

    alerts = get_clinical_alerts(_patient(age=72), STANDARD)
    assert len(alerts) == 1
    assert alerts[0]["level"] == "info"


def test_alerts_are_sorted_most_severe_first():
    from tb.clinical import get_clinical_alerts

    patient = _patient(age=70, allergies="INH", comorbidities="hiv,gout")
    levels = [a["level"] for a in get_clinical_alerts(patient, STANDARD)]
    assert levels == sorted(levels, key=lambda lv: {"danger": 0, "warning": 1, "info": 2}[lv])
    assert levels[0] == "danger"


def test_empty_regimen_has_no_alerts():
    from tb.clinical import get_clinical_alerts

    assert get_clinical_alerts(_patient(comorbidities="liver"), {}) == []

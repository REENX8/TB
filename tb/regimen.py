"""Medication regimen calculation per Thai TB Guidelines."""
from __future__ import annotations

from tb.constants import DRUG_IMAGES

# Standard first-line course is 2HRZE / 4HR: an intensive phase of four
# drugs followed by a continuation phase of isoniazid + rifampicin only.
PHASE_INTENSIVE = "intensive"
PHASE_CONTINUATION = "continuation"
DEFAULT_INTENSIVE_DAYS = 60

PHASE_LABELS = {
    PHASE_INTENSIVE: "ระยะเข้มข้น (HRZE)",
    PHASE_CONTINUATION: "ระยะต่อเนื่อง (HR)",
}

# Drugs kept when stepping down from the intensive to the continuation phase.
CONTINUATION_DRUG_PREFIXES = ("INH", "Rifampicin")


def continuation_from(regimen: dict) -> dict:
    """Drop the intensive-phase-only drugs (PZA/EMB/injectables) from a regimen.

    Returns the original regimen unchanged when it contains no isoniazid or
    rifampicin — a non-standard/custom regimen we must not silently strip.
    """
    reduced = {
        name: count
        for name, count in regimen.items()
        if name.startswith(CONTINUATION_DRUG_PREFIXES)
    }
    return reduced or dict(regimen)


def parse_count(value: str):
    """Parse tablet count; returns int for whole numbers, float for halves (e.g. 1.5)."""
    v = float(value)
    return int(v) if v == int(v) else v


def parse_drug_form(names: list[str], counts: list[str]) -> dict:
    """Build a regimen dict from form inputs, keeping only known drugs."""
    regimen: dict = {}
    for dname, dcount in zip(names, counts):
        dname = dname.strip()
        if dname not in DRUG_IMAGES or not dcount.strip():
            continue
        try:
            regimen[dname] = parse_count(dcount)
        except ValueError:
            pass
    return regimen


def calculate_regimen(weight: float, phase: str = PHASE_INTENSIVE) -> dict:
    """Return medication regimen with tablet counts per Thai TB guidelines (Table 6.1).

    Format: {"drug_name (mg)": count, ...}
    ``phase`` selects the four-drug intensive regimen (default) or the
    isoniazid + rifampicin continuation regimen.
    """
    regimen = _intensive_regimen(weight)
    if phase == PHASE_CONTINUATION:
        return continuation_from(regimen)
    return regimen


def _intensive_regimen(weight: float) -> dict:
    if weight < 30:
        return {
            "INH 100mg": max(1, round(weight * 5 / 100)),
            "Rifampicin 300mg": max(1, round(weight * 10 / 300)),
            "PZA 500mg": max(1, round(weight * 25 / 500)),
            "EMB 400mg": max(1, round(weight * 17.5 / 400)),
        }
    elif weight < 35:
        return {
            "INH 100mg": 2,
            "Rifampicin 300mg": 1,
            "PZA 500mg": 1.5,
            "EMB 500mg": 1,
        }
    elif weight < 50:
        return {
            "INH 100mg": 3,
            "Rifampicin 450mg": 1,
            "PZA 500mg": 2,
            "EMB 400mg": 2,
        }
    elif weight < 70:
        return {
            "INH 100mg": 3,
            "Rifampicin 300mg": 2,
            "PZA 500mg": 3,
            "EMB 500mg": 2,
        }
    else:
        return {
            "INH 100mg": 3,
            "Rifampicin 300mg": 2,
            "PZA 500mg": 4,
            "EMB 400mg": 3,
        }

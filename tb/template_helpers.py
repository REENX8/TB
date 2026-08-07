"""Jinja context processors and filters."""
from __future__ import annotations

from datetime import date

from flask import Flask, session

from tb.constants import (
    DOSE_SOURCE_BADGES,
    DOSE_SOURCE_LABELS,
    DRUG_IMAGES,
    INJECTABLE_DRUGS,
    THAI_MONTHS,
)
from tb.time_utils import today_th


def _new_symptom_count() -> int:
    if not session.get("staff_logged_in"):
        return 0
    from tb.models import SymptomReport

    try:
        return SymptomReport.query.filter_by(status="new").count()
    except Exception:
        # Table may not exist yet (pre-migration); never break page renders.
        return 0


def register(app: Flask) -> None:
    @app.context_processor
    def inject_helpers():
        def format_date(dt):
            return dt.strftime("%Y-%m-%d") if dt else ""

        def format_datetime(dt):
            return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""

        return dict(
            format_date=format_date,
            format_datetime=format_datetime,
            date=date,
            today_th=today_th,
            drug_images=DRUG_IMAGES,
            injectable_drugs=INJECTABLE_DRUGS,
            dose_source_labels=DOSE_SOURCE_LABELS,
            dose_source_badges=DOSE_SOURCE_BADGES,
            new_symptom_count=_new_symptom_count(),
        )

    @app.template_filter("thai_month")
    def thai_month_filter(month_num):
        return THAI_MONTHS[month_num] if 1 <= month_num <= 12 else str(month_num)

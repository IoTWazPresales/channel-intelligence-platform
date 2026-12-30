"""The Apply step lists the weeks a sell-through file holds, with units per week. cip_test only."""

from __future__ import annotations

from datetime import date

from app.services.imports.import_load_report import cst_file_weeks
from tests.test_cst_later_match_adds_db import _job, session  # noqa: F401

MONDAY = date(2025, 3, 10)


def test_each_week_once_with_its_rows_units_and_stock(session) -> None:  # noqa: F811
    job, lines = _job(
        session,
        {"code": "A", "units_sold": 3, "reported_soh": 5, "start": MONDAY},
        {"code": "B", "units_sold": 4, "reported_soh": 1, "start": MONDAY},
        {"code": "B", "reported_soh": 9, "start": date(2025, 3, 17)},
        # Day rows count in the Monday to Sunday week they fall in.
        {"code": "A", "units_sold": 1, "start": date(2025, 3, 25), "grain": "day"},
        {"code": "A", "units_sold": 2, "start": date(2025, 3, 30), "grain": "day"},
        {"code": "A", "units_sold": 50, "start": date(2025, 2, 1), "grain": "month"},
        {"code": "C", "units_sold": 7, "start": MONDAY},
    )
    lines[0].period_week, lines[0].period_year = 11, 2025
    lines[1].period_week, lines[1].period_year = 11, 2025
    lines[6].apply_status = "duplicate"  # an identical copy counts once
    session.flush()
    got = [(w["grain"], w["start"], w["week"], w["rows"], w["units"], w["stock"]) for w in cst_file_weeks(session, job)]
    assert got == [
        ("month", "2025-02-01", None, 1, 50.0, None),
        ("week", "2025-03-10", 11, 3, 7.0, 6.0),
        ("week", "2025-03-17", None, 1, None, 9.0),
        ("week", "2025-03-24", None, 2, 3.0, None),
    ]

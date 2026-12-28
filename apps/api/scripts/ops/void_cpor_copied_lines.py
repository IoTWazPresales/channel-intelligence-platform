#!/usr/bin/env python3
"""Void the extra copies of a line on named historical CPOR cases (BACKLOG-307).

A copy has the same product, distributor, quarter, dates, customer and figures as another live line of
the same case. The line that carries the record of its file rows stays; the others are voided with a
reason, never deleted, and can be restored on the case.

  python scripts/ops/void_cpor_copied_lines.py --db cip_test --case A --case B --expect 8          shows only
  python scripts/ops/void_cpor_copied_lines.py --db cip_test --case A --case B --expect 8 --apply  writes

Stops when the number of copies is not --expect, or while an import or an apply runs. ``cip`` needs --allow-cip.
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(API_ROOT))

from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.sync_url import sqlalchemy_sync_engine_url  # noqa: E402
from app.models.cpor import CporCase, CporCaseLine  # noqa: E402
from app.services.cpor.line_void import void_line  # noqa: E402
from scripts.ops.prove_job_delete_restore_clone import swap_db  # noqa: E402

SAME = (
    "customer_id", "product_id", "distributor_id", "pod_quarter", "window_start", "window_end", "srp", "vat_rate",
    "dealer_margin_pct", "cost_basis", "estimate_qty", "support_unit", "ttl_support", "ttl_support_usd", "result_qty",
    "ttl_result", "ttl_result_usd",
)
REASON = "Extra copy of line {kept}: an earlier import loaded the same file row more than once."


def copies(lines: list[CporCaseLine]) -> list[tuple[CporCaseLine, CporCaseLine]]:
    """(copy, the line that stays) for every group of equal lines."""
    groups: dict[tuple, list[CporCaseLine]] = defaultdict(list)
    for line in lines:
        groups[tuple(getattr(line, k) for k in SAME)].append(line)
    out = []
    for group in groups.values():
        with_rows = [x for x in group if (x.source_snapshot_json or {}).get("source_rows")]
        if len(group) > 1 and len(with_rows) == 1:  # two lines with file rows of their own are not copies
            out += [(x, with_rows[0]) for x in group if x is not with_rows[0]]
    return sorted(out, key=lambda pair: pair[0].id)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--db", default="cip_test")
    p.add_argument("--schema", help="a copy of the tables in cip_test")
    p.add_argument("--case", action="append", required=True)
    p.add_argument("--expect", type=int, required=True)
    p.add_argument("--actor", default="ops:void_cpor_copied_lines")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--allow-cip", action="store_true")
    a = p.parse_args()
    if a.db == "cip" and a.apply and not a.allow_cip:
        raise SystemExit("STOP: writing on cip needs --allow-cip")
    options = {"options": f"-c search_path={a.schema},public"} if a.schema else {}
    engine = create_engine(sqlalchemy_sync_engine_url(swap_db(get_settings().database_url_sync, a.db)), connect_args=options)
    with Session(engine) as session:
        name = session.scalar(text("select current_database()"))
        print("current_database():", name)
        if name != a.db:
            raise SystemExit("STOP: not the database that was asked for")
        running = session.execute(text("select id, status, stage from import_job where status in ('running', 'queued')")).all()
        if running:
            raise SystemExit(f"STOP: an import is running: {[tuple(r) for r in running]}")
        found = []
        for code in a.case:
            case = session.scalars(select(CporCase).where(CporCase.case_code == code).with_for_update()).one()
            lines = session.scalars(select(CporCaseLine).where(CporCaseLine.case_id == case.id)).all()
            for line, kept in copies(list(lines)):
                found.append(line.id)
                print(f"  {code} ({case.status}): line {line.id} is a copy of {kept.id}, {line.estimate_qty} planned units")
                void_line(session, case, line, reason=REASON.format(kept=kept.id), actor=a.actor)
        if len(found) != a.expect:
            raise SystemExit(f"STOP: {len(found)} copies found, {a.expect} expected. Nothing written.")
        if a.apply:
            session.commit()
            print(f"voided {len(found)} lines: {found}")
        else:
            session.rollback()
            print(f"{len(found)} lines would be voided: {found}. Nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

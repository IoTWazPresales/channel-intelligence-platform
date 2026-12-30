"""N-0115: the CPOR SQL rules agree with the portfolio service's own Python, row by row.

The compiler cannot call ``is_voided_line`` or ``counted_ttl_support_usd`` inside SQL, so
``app/query/model/rules.py`` builds their SQL counterparts. This test evaluates those SQL
expressions over a VALUES list on cip_test (no writes) and compares every row with the Python
functions the portfolio service uses.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import Boolean, DateTime, Integer, Numeric, Text, cast, column, literal, select, text, values

from app.db.session import AsyncSessionLocal
from app.query.model.rules import (
    cpor_case_is_portfolio,
    cpor_line_not_voided,
    cpor_line_positive_estimate,
    cpor_line_support_usd,
    cpor_line_support_zar,
    cpor_line_units_with_known_support,
)
from app.services.cpor.pivot import counted_support, counted_ttl_support_usd, is_voided_line

LINES = [
    # remark, estimate_qty, ttl_support_usd, support_usd
    (None, Decimal("10"), None, Decimal("2.5")),
    ("[voided]", Decimal("10"), None, Decimal("2.5")),
    ("moved [voided] by steward", Decimal("0"), None, None),
    ("[split into layers]", Decimal("3"), Decimal("9"), Decimal("1")),
    ("[split", Decimal("0"), None, Decimal("1")),
    ("[split", Decimal("4"), None, Decimal("1")),
    ("VOIDED", Decimal("4"), None, Decimal("1")),
    ("", Decimal("-2"), None, Decimal("1")),
    ("ok", Decimal("5"), Decimal("0"), Decimal("7")),
    ("ok", Decimal("5"), None, None),
    ("ok", Decimal("0"), None, Decimal("7")),
    # support below zero: counts as zero, stored or worked out
    ("ok", Decimal("5"), Decimal("-35"), Decimal("-7")),
    ("ok", Decimal("5"), None, Decimal("-7")),
    ("ok", Decimal("-5"), Decimal("35"), Decimal("-7")),
    ("ok", Decimal("5"), Decimal("35"), Decimal("-7")),
    ("no cost", Decimal("5"), Decimal("-35"), Decimal("-7")),  # not known, so its units are left out too
]
SOLD = Decimal("3")
COST = Decimal("100")
RATE = Decimal("20")


def _zar(value):
    return None if value is None else value * RATE


@pytest.mark.anyio
async def test_cpor_line_rules_match_the_portfolio_python():
    async with AsyncSessionLocal() as db:
        if (await db.execute(text("select current_database()"))).scalar_one() != "cip_test":
            pytest.skip("cip_test only")
        v = values(
            column("i", Integer),
            column("remark", Text),
            column("estimate_qty", Numeric),
            column("ttl_support_usd", Numeric),
            column("support_usd", Numeric),
            column("support_unit", Numeric),
            column("ttl_support", Numeric),
            *(column(n, Numeric) for n in ("cost_basis", "result_qty", "ttl_result", "ttl_result_usd")),
            column("voided_at", DateTime(timezone=True)),
            name="l",
        ).data([(i, *row, _zar(row[3]), _zar(row[2]), None if row[0] == "no cost" else COST, SOLD, None, None, None) for i, row in enumerate(LINES)])
        v = select(*(cast(c, c.type).label(c.name) for c in v.c)).subquery("t")  # a column without a value has no type
        aliases = {"__base__": v, "case": select(literal("default").label("tenant_id")).subquery("c")}
        stmt = select(
            v.c.i,
            cpor_line_not_voided(v).label("kept"),
            cpor_line_positive_estimate(v).label("pos"),
            cpor_line_support_usd(aliases).label("usd"),
            cpor_line_support_zar(aliases).label("zar"),
            cpor_line_units_with_known_support(aliases).label("sold"),
        ).order_by(v.c.i)
        rows = (await db.execute(stmt)).all()
        await db.rollback()
    for r in rows:
        remark, est, ttl, usd = LINES[r.i]
        line = SimpleNamespace(
            remark=remark, estimate_qty=est, ttl_support_usd=ttl, support_usd=usd, support_unit=_zar(usd),
            ttl_support=_zar(ttl), cost_basis=None if remark == "no cost" else COST, result_qty=SOLD, ttl_result=None, ttl_result_usd=None,
        )
        try:
            portfolio_keeps = not is_voided_line(line) and float(line.estimate_qty or 0) > 0
        except (TypeError, ValueError):
            portfolio_keeps = False
        assert (bool(r.kept) and bool(r.pos)) == portfolio_keeps, LINES[r.i]
        py_usd = counted_ttl_support_usd(line, claims_back=False)
        assert (None if r.usd is None else float(r.usd)) == py_usd, LINES[r.i]
        assert r.sold == (None if py_usd is None else SOLD), LINES[r.i]
        py_zar = counted_support(line, "ttl_support", claims_back=False)
        assert (None if r.zar is None else float(r.zar)) == py_zar, LINES[r.i]


@pytest.mark.anyio
async def test_cpor_case_rule_is_the_portfolio_case_filter():
    async with AsyncSessionLocal() as db:
        if (await db.execute(text("select current_database()"))).scalar_one() != "cip_test":
            pytest.skip("cip_test only")
        cases = [(1, None, False), (2, 9, False), (3, None, True), (4, 9, True)]
        v = values(
            column("i", Integer), column("superseded_by_case_id", Integer), column("intelligence_exclude", Boolean), name="c"
        ).data(cases)
        rows = (await db.execute(select(v.c.i, cpor_case_is_portfolio(v).label("kept")).order_by(v.c.i))).all()
        await db.rollback()
    assert [bool(r.kept) for r in rows] == [True, False, False, False]

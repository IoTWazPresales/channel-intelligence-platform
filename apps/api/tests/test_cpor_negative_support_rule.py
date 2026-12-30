"""BACKLOG-307: support below zero never lowers what is owed. The rule itself, in Python and in SQL.

The SQL is evaluated over a VALUES list on cip_test (no writes) and compared with the Python row by row.
"""

from __future__ import annotations

from itertools import product
from types import SimpleNamespace

import pytest
from app.db.session_sync import SessionLocal
from app.query import shared_reads
from app.query.cache import cache_key, cache_key_v2
from app.services import commercial_tenant_profile as profile
from app.services.cpor.pivot import (
    SUPPORT_FIGURES,
    SUPPORT_RULE_FIELDS,
    claims_back_by_tenant,
    cost_missing,
    counted_support,
    counted_support_sql,
    counted_ttl_support_usd,
    counted_ttl_support_usd_sql,
    no_support_due,
    no_support_due_sql,
    support_fields,
)
from sqlalchemy import Integer, Numeric, Text, cast, column, select, text, values


@pytest.fixture(autouse=True)
def _own_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "_tenant_profiles_dir", lambda: tmp_path)


def _line(unit=-50, estimate=10, result=4, *, rate=20, cost=750, **over):
    """A line whose totals follow from its support per unit, as a file gives them."""

    def times(a, b):
        return None if a is None or b is None else a * b

    usd = None if unit is None else unit / rate
    return SimpleNamespace(
        **{
            "cost_basis": cost,
            "estimate_qty": estimate,
            "result_qty": result,
            "support_unit": unit,
            "support_usd": usd,
            "ttl_support": times(unit, estimate),
            "ttl_support_usd": times(usd, estimate),
            "ttl_result": times(unit, result),
            "ttl_result_usd": times(usd, result),
            **over,
        }
    )


def _counts(line, claims_back=False):
    return {f: counted_support(line, f, claims_back=claims_back) for f in SUPPORT_FIGURES}


def _stored(line):
    return {f: getattr(line, f) for f in SUPPORT_FIGURES}


def test_support_below_zero_counts_as_zero_planned_and_result_in_both_currencies():
    line = _line()
    before = dict(vars(line))
    assert set(_counts(line).values()) == {0.0} and no_support_due(line, claims_back=False)
    assert vars(line) == before  # the calculated figures stay
    shown = support_fields(line, claims_back=False)
    assert shown["no_support_due"] and not shown["cost_missing"] and shown["counted"]["ttl_support"] == 0.0


def test_it_works_per_line():
    lines = [_line(unit=100), _line(unit=-300)]
    assert sum(_counts(x)["ttl_support"] for x in lines) == 1000


@pytest.mark.parametrize("unit", [100, 0])
def test_support_from_zero_up_is_as_stored(unit):
    line = _line(unit=unit)
    assert _counts(line) == _stored(line) and not no_support_due(line, claims_back=False)


def test_a_return_still_lowers_the_total():
    line = _line(unit=97.3235, estimate=0, result=-2)
    assert _counts(line)["ttl_result"] == pytest.approx(-194.647) and not no_support_due(line, claims_back=False)


def test_a_return_of_a_line_with_no_support_due_counts_as_zero_too():
    line = _line(unit=-50, estimate=-2, result=-2)
    assert line.ttl_result == 100 and _counts(line)["ttl_result"] == 0.0


def test_a_missing_cost_is_not_no_support_due_and_not_zero():
    line = _line(cost=None)
    assert cost_missing(line) and not no_support_due(line, claims_back=False)
    assert set(_counts(line).values()) == {None}
    empty = _line(unit=None, cost=None)
    assert set(_counts(empty).values()) == {None}
    known = _line(unit=100, cost=None)  # the file gave the support without the cost
    assert _counts(known) == _stored(known)


@pytest.mark.parametrize(
    "line",
    [
        _line(unit=None, ttl_support=-500, ttl_result=-200),  # a total with no support per unit
        _line(ttl_support=500),  # the total has the other sign
        _line(result=None, ttl_result=-200),  # a total without a quantity
        _line(support_usd=2.5),  # the two currencies do not agree
    ],
)
def test_a_line_that_does_not_agree_with_itself_is_not_judged(line):
    assert _counts(line) == _stored(line) and not no_support_due(line, claims_back=False)


def test_usd_only_line_and_the_fallback_for_old_rows():
    line = _line(support_unit=None, ttl_support=None, ttl_result=None)
    assert _counts(line)["ttl_support_usd"] == 0.0
    old = _line(ttl_support_usd=None)
    assert counted_ttl_support_usd(old, claims_back=False) == 0.0
    assert counted_ttl_support_usd(old, claims_back=True) == -25.0


def test_a_company_that_claims_the_money_back_counts_it_as_stored():
    line = _line()
    assert _counts(line, claims_back=True) == _stored(line) and not no_support_due(line, claims_back=True)


def test_the_setting_is_off_until_somebody_turns_it_on():
    assert not profile.claims_back_negative_support("acme")
    assert profile.profile_snapshot("acme")["claim_back_negative_support"] == "off"
    profile.save_tenant_profile_overrides("acme", {"claim_back_negative_support": "on"})
    assert profile.claims_back_negative_support("acme") and not profile.claims_back_negative_support("other")
    assert profile.profile_snapshot("acme")["claim_back_negative_support"] == "on"
    assert profile.tenants_claiming_back_negative_support() == ["acme"]
    profile.save_tenant_profile_overrides("acme", {"claim_back_negative_support": "off"})
    assert profile.tenants_claiming_back_negative_support() == []
    with pytest.raises(ValueError, match="claim_back_negative_support"):
        profile.save_tenant_profile_overrides("acme", {"claim_back_negative_support": "maybe"})


UNITS = (-50, 0, 100, None)
LINES = [
    _line(unit=unit, estimate=estimate, result=result, cost=cost)
    for unit, estimate, result, cost in product(UNITS, (10, 0, -2, None), (4, 0, -2, None), (750, None))
] + [
    _line(**over)
    for over in (
        {"ttl_support": 500},
        {"ttl_support": -500, "estimate": None},
        {"ttl_result_usd": 9},
        {"support_usd": 2.5},
        {"support_usd": None},
        {"support_unit": None},
        {"support_unit": None, "support_usd": None},
        {"ttl_support_usd": None},
        {"ttl_support_usd": None, "cost": None},
        {"ttl_support": None, "ttl_support_usd": None, "ttl_result": None, "ttl_result_usd": None},
    )
]
TENANTS = ("default", "acme", "ac me!", "")


@pytest.mark.parametrize("claiming", [(), ("acme",), ("default",)])
def test_sql_and_python_give_the_same_answer_row_by_row(claiming):
    for tenant in claiming:
        profile.save_tenant_profile_overrides(tenant, {"claim_back_negative_support": "on"})
    rows = [(i, tenant, line) for i, (tenant, line) in enumerate(product(TENANTS, LINES))]
    v = values(
        column("i", Integer), column("tenant_id", Text), *(column(n, Numeric) for n in SUPPORT_RULE_FIELDS), name="l"
    ).data([(i, tenant, *(getattr(line, n) for n in SUPPORT_RULE_FIELDS)) for i, tenant, line in rows])
    # A column with no value in any row has no type in a VALUES list.
    v = select(v.c.i, v.c.tenant_id, *(cast(v.c[n], Numeric).label(n) for n in SUPPORT_RULE_FIELDS)).subquery("t")
    stmt = select(
        v.c.i,
        no_support_due_sql(v, tenant=v.c.tenant_id).label("none_due"),
        counted_ttl_support_usd_sql(v, tenant=v.c.tenant_id).label("planned_usd"),
        *(counted_support_sql(v, f, tenant=v.c.tenant_id).label(f) for f in SUPPORT_FIGURES),
    ).order_by(v.c.i)
    with SessionLocal() as db:
        if db.scalar(text("select current_database()")) != "cip_test":
            pytest.skip("cip_test only")
        answers = db.execute(stmt).mappings().all()
        db.rollback()
    assert len(answers) == len(rows)
    claims_back_of = claims_back_by_tenant()
    seen = set()
    for (_i, tenant, line), sql in zip(rows, answers):
        back = claims_back_of(tenant)
        python = _counts(line, back)
        for f in SUPPORT_FIGURES:
            assert (None if sql[f] is None else float(sql[f])) == python[f], (tenant, f, vars(line))
        planned = counted_ttl_support_usd(line, claims_back=back)
        assert (None if sql["planned_usd"] is None else float(sql["planned_usd"])) == planned, (tenant, vars(line))
        assert sql["none_due"] is no_support_due(line, claims_back=back), (tenant, vars(line))
        seen.add((back, sql["none_due"]))
    assert (False, True) in seen and bool(claiming) == ((True, False) in seen)


def test_a_cached_figure_of_the_other_setting_is_never_served():
    """The query store is shared between processes; clearing it here would not clear it there."""
    v1 = lambda: cache_key(tenant_id="acme", metric="m", grains=[], filters={}, catalog_version=1)  # noqa: E731
    v2 = lambda: cache_key_v2(tenant_id="acme", request={"measures": ["m"]}, catalog_version="1")  # noqa: E731
    shared = lambda: shared_reads._key("portfolio", {}, "acme")  # noqa: E731
    off = [key() for key in (v1, v2, shared)]
    store = dict.fromkeys(off, "figure without the setting")
    profile.save_tenant_profile_overrides("acme", {"claim_back_negative_support": "on"})
    on = [key() for key in (v1, v2, shared)]
    assert [store.get(key) for key in on] == [None, None, None]
    profile.save_tenant_profile_overrides("other", {"claim_back_negative_support": "on"})
    assert [key() for key in (v1, v2, shared)] == on  # another tenant's setting is not in this key
    profile.save_tenant_profile_overrides("acme", {"claim_back_negative_support": "off"})
    assert [key() for key in (v1, v2, shared)] == off

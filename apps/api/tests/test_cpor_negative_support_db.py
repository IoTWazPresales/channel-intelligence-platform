"""BACKLOG-307: support below zero never lowers what is owed, on every read of a case.

cip_test only; every test rolls back.
"""

# ruff: noqa: F811  (the imported ``env`` fixture is also a test argument)
from __future__ import annotations

import asyncio
import inspect
from datetime import date as D
from io import BytesIO

import pytest
from app.api.v1.endpoints import cpor_cases as cases_api
from app.core.tenant_scope import request_tenant_id
from app.models.budget_ledger import BudgetLedgerEntry
from app.models.cpor import CporCase, CporCaseLine, CporClaimEvidenceLine
from app.models.cpor_payment import CporPaymentEvidence
from app.services import budget_ledger
from app.services import commercial_tenant_profile as profile
from app.services.cpor.budget_reapproval import case_support_usd
from app.services.cpor.case_customers import load_case_customers
from app.services.cpor.case_margin import build_case_margin
from app.services.cpor.customer_approval import public_summary
from app.services.cpor.export_xlsx import build_cpor_case_workbook_bytes
from app.services.cpor import incremental_unit_cost
from app.services.cpor.incremental_unit_cost import evaluate_case_incremental_cost
from app.services.cpor.norms_and_comparable import build_support_norms
from app.services.cpor.payment_recon import load_payment_recon_by_case_id
from app.services.cpor.pivot import build_case_pivot
from app.services.cpor.portfolio_intelligence import build_portfolio_intelligence
from app.services.cpor.promo_plan_builder import build_promo_plan_draft
from app.services.cpor.recompute import RATE, changed_inputs, recompute_case, recompute_case_line
from app.services.cpor.settlement import build_settlement_consolidation
from app.services.cpor.support_bias import build_support_bias
from app.services.lineup.budget_position import build_budget_position
from openpyxl import load_workbook
from sqlalchemy import select

from tests.test_cpor_historical_apply_rules_db import (  # noqa: F401  (env is the fixture)
    _apply,
    _case,
    _lines,
    _row,
    env,
)
from tests.test_cpor_split_and_shared_cases_db import USER, SimpleSession, _list, _only

# The cost is 50 under the price the customer needs: -50 a unit, planned 10 units, sold 8.
BELOW = {
    "cost_basis": 750, "dealer_price": 800, "support_unit": -50, "support_usd": -2.5,
    "ttl_support": -500, "ttl_support_usd": -25, "ttl_result": -400, "ttl_result_usd": -20,
}
FIGURES = ("support_unit", "support_usd", "ttl_support", "ttl_support_usd", "ttl_result", "ttl_result_usd")


@pytest.fixture(autouse=True)
def profiles(tmp_path, monkeypatch):
    """Settings of this test only."""
    monkeypatch.setattr(profile, "_tenant_profiles_dir", lambda: tmp_path)


def _claim_back(tenant="default"):
    profile.save_tenant_profile_overrides(tenant, {"claim_back_negative_support": "on"})


def _load(env, *rows, status="ended"):
    """One case with these lines: ``{}`` is a line with support 100 a unit, 1000 planned, 800 result."""
    for n, over in enumerate(rows, 1):
        _row(env, n, lifecycle_status=status, **{"resolved_product_id": env.products[n - 1], **over})
    _apply(env)
    return _case(env)


def _only_case(env, case):
    env.db.execute(CporCase.__table__.update().where(CporCase.id != case.id).values(intelligence_exclude=True))
    env.db.commit()
    env.db.expire_all()


def _copy(env, case, *, end="-B", rows=None, **over):
    """A second case with the same lines, or with these of them."""
    other = CporCase(
        **{c.name: getattr(case, c.name) for c in CporCase.__table__.columns if c.name not in ("id", "case_code")}
        | {"case_code": env.code + end, **over}
    )
    env.db.add(other)
    env.db.flush()
    for line in rows if rows is not None else _lines(env):
        kept = {c.name: getattr(line, c.name) for c in CporCaseLine.__table__.columns if c.name != "id"}
        env.db.add(CporCaseLine(**kept | {"case_id": other.id}))
    env.db.commit()
    return other


def _recon(env, case):
    env.db.expire_all()
    return load_payment_recon_by_case_id(env.db, [case])[case.id]


def _stored(env):
    env.db.expire_all()
    return [[None if getattr(x, f) is None else float(getattr(x, f)) for f in FIGURES] for x in _lines(env)]


def _seen(env, case):
    """What each reader says this case counts for: planned and result, local and USD."""
    db = env.db
    db.expire_all()
    with SimpleSession(env):
        detail = cases_api.get_case(case.id, user=USER)
        listed = next(i for i in _list(q=env.code)["items"] if i["id"] == case.id)
    (own,) = load_case_customers(db, [case])[case.id]
    sheet = load_workbook(BytesIO(build_cpor_case_workbook_bytes(db, case.id)[0]))["Reseller"]
    head, *body = sheet.iter_rows(values_only=True)
    lines = _lines(env)
    return {
        "zar": {
            detail["ttl_support_zar"], listed["ttl_support_zar"], own["ttl_support_zar"], _recon(env, case)["owed_amount"],
            sum(r[head.index("Ttl Support")] for r in body),
        },
        "usd": {
            detail["ttl_support_usd"], listed["ttl_support_usd"], own["ttl_support_usd"], case_support_usd(db, case.id),
            sum(r[head.index("Ttl Support USD")] for r in body), build_case_pivot(db, case, lines, {})["grand_total_usd"],
        },
        "result": {own["ttl_result"], sum(r[head.index("Ttl Result")] for r in body)},
    }


# --- what is owed -------------------------------------------------------------------------------------


def test_a_mixed_case_every_reader_says_the_same_and_the_stored_figures_stay(env):
    case = _load(env, {}, BELOW)
    assert _seen(env, case) == {"zar": {1000}, "usd": {50}, "result": {800}}
    assert _stored(env)[1] == [-50, -2.5, -500, -25, -400, -20]
    recon = _recon(env, case)
    assert (recon["outstanding_amount"], recon["no_support_due_lines"], recon["no_support_due_calculated"]) == (1000, 1, -500)


def test_the_line_says_no_support_due_with_the_calculated_figure_beside_it(env):
    case = _load(env, {}, BELOW)
    with SimpleSession(env):
        shown = cases_api.get_case(case.id, user=USER)
    good, below = shown["lines"]
    assert (below["no_support_due"], below["ttl_support"], below["counted"]["ttl_support"]) == (True, -500, 0)
    assert (good["no_support_due"], good["counted"]["ttl_support"]) == (False, 1000)
    assert (shown["no_support_due_lines"], shown["no_support_due_calculated"]) == (1, -500)


def test_a_case_with_only_such_lines_has_nothing_outstanding_and_keeps_its_status(env):
    case = _load(env, BELOW, {**BELOW, "ttl_support": -300, "ttl_support_usd": -15, "estimate_qty": 6})
    recon = _recon(env, case)
    assert (recon["owed_amount"], recon["outstanding_amount"], recon["no_support_due_calculated"]) == (0, 0, -800)
    assert "owed_unknown" not in recon["flags"] and recon["information"] == []
    assert case.status == "ended"
    assert _seen(env, case) == {"zar": {0}, "usd": {0}, "result": {0}}


def test_a_return_still_lowers_the_total(env):
    """A return on a planned quantity. The readers in the next test leave out a planned quantity below zero."""
    case = _load(
        env, {}, {"result_qty": -2, "ttl_result": -200, "ttl_result_usd": -10, "estimate_qty": -1, "ttl_support": -100, "ttl_support_usd": -5}
    )
    assert _seen(env, case)["result"] == {600} and _recon(env, case)["owed_amount"] == 900
    assert _recon(env, case)["no_support_due_lines"] == 0


def test_which_readers_leave_a_negative_planned_quantity_out(env):
    """As before BACKLOG-307: what is owed counts it, the averages and the portfolio do not."""
    case = _load(env, {}, {"estimate_qty": -1, "result_qty": None, "ttl_support": -100, "ttl_support_usd": -5, "ttl_result": None, "ttl_result_usd": None})
    _only_case(env, case)
    assert _recon(env, case)["owed_amount"] == 900
    assert build_portfolio_intelligence(env.db)["totals"]["support_zar"] == 1000
    (norm,) = build_support_norms(env.db, trailing_quarters=200)["by_customer"]
    assert norm["absolute_support_zar_total"] == 1000
    (shown,) = build_support_bias(env.db, case_id=case.id)["cases"]
    assert len(shown["lines"]) == 1


def test_a_missing_cost_is_not_zero_and_not_no_support_due(env):
    case = _load(env, {**BELOW, "cost_basis": None})
    with SimpleSession(env):
        shown = cases_api.get_case(case.id, user=USER)
    (line,) = shown["lines"]
    assert (line["cost_missing"], line["no_support_due"], line["counted"]["ttl_support"]) == (True, False, None)
    assert shown["ttl_support_zar"] is None and shown["no_support_due_lines"] == 0
    recon = _recon(env, case)
    assert recon["owed_amount"] is None and recon["outstanding_amount"] is None
    # Beside a line that is known it lowers nothing.
    _row(env, 5, lifecycle_status="ended", resolved_product_id=env.products[2])
    _apply(env)
    assert _recon(env, case)["owed_amount"] == 1000


def test_a_customer_of_whom_nothing_is_known_is_not_shown_as_owed_zero(env):
    case = _load(
        env,
        {"customer_token": "First"},
        {**BELOW, "cost_basis": None, "customer_token": "Second", "resolved_customer_id": env.customers[1]},
        {**BELOW, "customer_token": "First"},
    )
    owed = {c["customer_id"]: c["owed_amount"] for c in _recon(env, case)["customers"]}
    assert owed == {env.customers[0]: 1000, env.customers[1]: None}


def test_a_line_that_does_not_agree_with_itself_keeps_todays_handling(env):
    case = _load(env, {}, {"support_unit": None, "support_usd": None, "ttl_support": -500, "ttl_support_usd": -25})
    assert _recon(env, case)["owed_amount"] == 500 and _recon(env, case)["no_support_due_lines"] == 0


def test_a_usd_case_owes_in_usd(env):
    case = _load(env, {}, BELOW)
    case.currency_code = "USD"
    env.db.commit()
    recon = _recon(env, case)
    assert (recon["owed_amount"], recon["no_support_due_calculated"]) == (50, -25)
    with SimpleSession(env):
        (row,) = [r for r in _list(q=case.case_code)["items"] if r["id"] == case.id]
    assert (row["owed_amount"], row["no_support_due_calculated"]) == (50, -25)


# --- the setting --------------------------------------------------------------------------------------


def test_the_setting_brings_back_todays_counting(env):
    case = _load(env, {}, BELOW)
    assert _recon(env, case)["owed_amount"] == 1000
    _claim_back()
    assert _seen(env, case) == {"zar": {500}, "usd": {25}, "result": {400}}
    assert _recon(env, case)["no_support_due_lines"] == 0
    profile.save_tenant_profile_overrides("default", {"claim_back_negative_support": "off"})
    assert _recon(env, case)["owed_amount"] == 1000


def test_two_tenants_each_with_its_own_setting(env):
    """The other tenant's case is a copy: same lines, other tenant."""
    ours = _load(env, {}, BELOW)
    theirs = _copy(env, ours, tenant_id="negative-support-test")
    _claim_back("negative-support-test")
    env.db.expire_all()
    owed = {k: v["owed_amount"] for k, v in load_payment_recon_by_case_id(env.db, [ours, theirs]).items()}
    assert owed == {ours.id: 1000, theirs.id: 500}
    totals = {k: v[0]["ttl_support_zar"] for k, v in load_case_customers(env.db, [ours, theirs]).items()}
    assert totals == owed
    every = env.db.scalars(select(CporCaseLine).where(CporCaseLine.case_id.in_(owed))).all()
    from_lines = load_case_customers(env.db, [ours, theirs], lines=every)
    assert {k: v[0]["ttl_support_zar"] for k, v in from_lines.items()} == owed


class _Async:
    """The test's transaction for code that awaits its session."""

    def __init__(self, db):
        self.db = db

    async def execute(self, *args):
        return self.db.execute(*args)

    async def run_sync(self, fn):
        return fn(self.db)


def test_the_budget_reads_only_the_tenant_that_asks(env, monkeypatch):
    """No tenant's setting or lines reach the figure of another one."""
    monkeypatch.setattr(budget_ledger, "used_usd", lambda *a, **k: None)  # the case lines are the source then
    ours = _load(env, {"pod_quarter": "2031Q3"}, {**BELOW, "pod_quarter": "2031Q3"})
    _copy(env, ours, tenant_id="negative-support-test")
    _claim_back("negative-support-test")
    drawn = {}
    for tenant in ("default", "negative-support-test"):
        token = request_tenant_id.set(tenant)
        try:
            position = asyncio.run(
                build_budget_position(_Async(env.db), period_label="2031Q3", auto_derive_from_lineup=False)
            )
            plan = build_promo_plan_draft(env.db, customer_id=env.customers[0], period_label="2031Q3", tenant_id=tenant)
        finally:
            request_tenant_id.reset(token)
        money = position["tracks"]["money"]
        drawn[tenant] = (
            money["drawn_cpor_usd"], money["drawn_cpor_zar_display"], position["cpor_line_count"],
            plan["budget_check"]["tracks"]["money"]["drawn_cpor_usd"],
        )
    assert drawn == {"default": (50, 1000, 2, 50), "negative-support-test": (25, 500, 2, 25)}


# --- a case that owes nothing -------------------------------------------------------------------------


def test_a_case_with_only_no_support_due_waits_for_nobody(env, monkeypatch):
    from app.api.v1.endpoints import cpor_fx

    monkeypatch.setattr(cpor_fx, "SessionLocal", env.session)
    mixed = _load(env, {}, BELOW)
    nothing = _copy(env, mixed, rows=[_lines(env)[1]])
    unknown = _copy(env, mixed, end="-C", rows=[_lines(env)[1]])
    env.db.execute(CporCaseLine.__table__.update().where(CporCaseLine.case_id == unknown.id).values(cost_basis=None))
    for case in (mixed, nothing, unknown):
        case.status, case.roe_snapshot = "proposed", None
    env.db.commit()

    def seen():
        with SimpleSession(env):
            page = _list(q=env.code)
            names = inspect.signature(cases_api.count_cases).parameters
            asked = {n: getattr(p.default, "default", None) for n, p in names.items()} | {"q": env.code, "user": USER}
            counts = cases_api.count_cases(**asked)
        waiting = {i["case_code"] for i in cpor_fx.fx_backfill_suggestions(user=USER)["items"]} & {
            c.case_code for c in (mixed, nothing, unknown)
        }
        return page, counts, waiting

    page, counts, waiting = seen()
    assert (counts["total_current"], counts["no_support_due_current"]) == (3, 1)
    assert waiting == {mixed.case_code, unknown.case_code}
    row = next(i for i in page["items"] if i["id"] == nothing.id)
    assert row["status"] == "proposed" and row["no_support_due_lines"] == row["line_count"] == 1
    shown = page["no_support_due_counts"]["proposed"]
    with env.session() as db:
        queue = cases_api._review_queue_count(db, USER)
    # The money ceiling can flag it too. It still owes nothing; a case that owes is counted.
    nothing.needs_reapproval, nothing.status = True, "approved"
    env.db.commit()
    with env.session() as db:
        assert cases_api._review_queue_count(db, USER) == queue
    mixed.needs_reapproval, mixed.status = True, "approved"
    env.db.commit()
    with env.session() as db:
        assert cases_api._review_queue_count(db, USER) == queue
    for case in (mixed, nothing):
        case.needs_reapproval, case.status = False, "proposed"
    env.db.commit()
    _claim_back()
    page, counts, waiting = seen()
    assert counts["no_support_due_current"] == 0 and nothing.case_code in waiting
    assert page["no_support_due_counts"].get("proposed", 0) == 0 < shown
    with env.session() as db:
        assert cases_api._review_queue_count(db, USER) == queue + shown


# --- people, lines and files --------------------------------------------------------------------------


def test_my_accounts_on_a_shared_case(env):
    second = {"customer_token": "Second", "resolved_customer_id": env.customers[1]}
    case = _load(env, {"customer_token": "First"}, {**second, "ttl_support": 700, "ttl_support_usd": 35}, {**second, **BELOW})
    with SimpleSession(env):
        whole = cases_api.get_case(case.id, user=USER)
        assert whole["ttl_support_zar"] == sum(c["ttl_support_zar"] for c in whole["customers"]) == 1700
        with _only(env.customers[1]):
            shown = cases_api.get_case(case.id, user=USER)
            assert (shown["ttl_support_zar"], shown["no_support_due_lines"]) == (700, 1)
            assert cases_api.cpor_payment_recon(case.id, user=USER)["owed_amount"] == 700
        with _only(env.customers[0]):
            shown = cases_api.get_case(case.id, user=USER)
            assert (shown["ttl_support_zar"], shown["no_support_due_lines"]) == (1000, 0)


def test_a_voided_line_counts_nowhere_and_keeps_its_figure(env):
    case = _load(env, {}, BELOW)
    below = _lines(env)[1]
    with SimpleSession(env):
        shown = cases_api.void_case_line(case.id, below.id, cases_api.VoidLineBody(reason="Wrong"), user=USER)
    assert shown["ttl_support_zar"] == 1000 and shown["no_support_due_lines"] == 0
    assert shown["voided_lines"][0]["ttl_support"] == -500
    recon = _recon(env, case)
    assert (recon["owed_amount"], recon["no_support_due_lines"]) == (1000, 0)


def test_the_same_file_twice_changes_nothing(env):
    _load(env, {}, BELOW)
    before = [(x.id, x.updated_at) for x in _lines(env)], _stored(env)
    result = _apply(env)
    assert result["outcomes"]["unchanged"] == 1
    assert ([(x.id, x.updated_at) for x in _lines(env)], _stored(env)) == before
    assert result["totals"]["file"] == result["totals"]["loaded"]  # the import still compares the file's own figures


# --- settlement, budget and averages ------------------------------------------------------------------


def test_settlement_and_the_customers_page(env):
    case = _load(env, {}, BELOW)
    settlement = build_settlement_consolidation(env.db, case.id)
    good, below = settlement["lines"]
    assert (below["support_unit"], below["ttl_result"], below["no_support_due"]) == (-50, -400, True)
    page = public_summary(
        settlement, case_code="X", case_name=None, customer_name="Y", currency="ZAR", export_version=1
    )
    assert [(x["support_per_unit"], x["support_total"]) for x in page["lines"]] == [(100, 800), (0, 0)]
    assert good["counted"]["ttl_result"] == 800


def test_the_credit_of_matched_lines_is_not_zero_when_it_is_not_known(env, monkeypatch):
    from app.services.cpor import settlement as settlement_module

    monkeypatch.setattr(settlement_module, "classify_corroboration", lambda **k: "match")
    case = _load(env, {}, {**BELOW, "cost_basis": None})
    for n, product in enumerate(env.products[:2]):  # the customer reported both products
        env.db.add(CporClaimEvidenceLine(case_id=case.id, product_id=product, sale_date=D(2025, 1, 10), units=8, source_key=f"{env.code}-{n}"))
    env.db.commit()
    credit = lambda: build_settlement_consolidation(env.db, case.id)["desk"]["hq_credit_amount"]  # noqa: E731
    assert credit() == 800
    with SimpleSession(env):
        cases_api.void_case_line(case.id, _lines(env)[0].id, cases_api.VoidLineBody(reason="Wrong"), user=USER)
    env.db.expire_all()
    assert credit() is None
    env.db.execute(CporCaseLine.__table__.update().where(CporCaseLine.case_id == case.id).values(cost_basis=750))
    env.db.commit()
    env.db.expire_all()
    assert credit() == 0


def test_the_budget_waits_commits_and_consumes_zero(env):
    case = _load(env, {}, BELOW)
    mine = (env.customers[0],)
    pending = lambda: sum(float(r[-1]) for r in budget_ledger.proposed_pending_by_customer(env.db) if r[0] in mine)  # noqa: E731
    without = pending()
    case.status = "proposed"
    env.db.commit()
    assert pending() - without == 50
    for action in ("approve", "settle"):
        budget_ledger.apply_case_transition(env.db, case, action, actor="t")
        env.db.flush()
    rows = env.db.execute(
        select(BudgetLedgerEntry.entry_type, BudgetLedgerEntry.amount_usd).where(BudgetLedgerEntry.case_id == case.id)
    ).all()
    assert {k: float(sum(a for t, a in rows if t == k)) for k in ("commit", "consume")} == {"commit": 50, "consume": 40}
    assert all(a >= 0 for _t, a in rows)


def test_averages_count_such_a_line_as_zero(env):
    case = _load(env, {}, {**BELOW, "srp": 1000})
    lines = build_case_margin(env.db, case)["lines"]
    assert [x["no_support_due"] for x in lines] == [False, True]
    _only_case(env, case)
    (norm,) = build_support_norms(env.db, trailing_quarters=200)["by_customer"]
    assert norm["support_pct_of_srp_avg"] == pytest.approx(0.05)  # (10% + 0%) / 2
    totals = build_portfolio_intelligence(env.db)["totals"]
    assert (totals["support_usd"], totals["support_zar"]) == (50, 1000)
    (shown,) = build_support_bias(env.db, case_id=case.id)["cases"]
    assert [x["actual_usd"] for x in shown["lines"]] == [50, 0]


def test_the_support_bias_lists_the_lines_in_a_fixed_order(env):
    """A line that is saved again moves in the table. It keeps its place on the screen."""
    case = _load(env, {}, {**BELOW, "srp": 1000})
    first = min(line.id for line in _lines(env))
    env.db.execute(CporCaseLine.__table__.update().where(CporCaseLine.id == first).values(remark="saved again"))
    env.db.commit()
    env.db.expire_all()
    (shown,) = build_support_bias(env.db, case_id=case.id)["cases"]
    assert [x["line_id"] for x in shown["lines"]] == sorted(line.id for line in _lines(env))


def test_an_average_leaves_out_what_is_not_known(env):
    """Without a cost nobody can say what is owed: neither the support nor the units count in an average."""
    case = _load(env, {}, {**BELOW, "cost_basis": None})
    _only_case(env, case)
    portfolio = build_portfolio_intelligence(env.db)
    totals = portfolio["totals"]
    assert (totals["support_zar"], totals["support_usd"], portfolio["by_customer"][0]["support_zar"]) == (1000, 50, 1000)
    assert (totals["result_qty"], totals["support_per_unit_sold_zar"], totals["support_per_unit_sold_usd"]) == (16, 125, 6.25)
    (norm,) = build_support_norms(env.db, trailing_quarters=200)["by_customer"]
    assert norm["support_pct_of_srp_avg"] == pytest.approx(0.1)
    cost = evaluate_case_incremental_cost(env.db, case)
    assert (cost["support_zar"], cost["result_qty"]) == (1000, 8)
    good, below = build_case_margin(env.db, case)["lines"]
    assert below["margin_total"] is None and "support_not_known" in below["flags"]
    assert "support_not_known" not in good["flags"]


def test_only_unknown_lines_give_no_average_and_no_zero(env):
    case = _load(env, {**BELOW, "cost_basis": None})
    _only_case(env, case)
    portfolio = build_portfolio_intelligence(env.db)
    for shown in (portfolio["totals"], *(portfolio[k][0] for k in ("by_customer", "by_bu", "by_promotion_type"))):
        assert [shown[k] for k in ("support_usd", "support_zar", "support_per_unit_sold_zar")] == [None, None, None]
        assert shown["result_qty"] == 8
    assert portfolio["claim_evidenced_only"]["support_zar"] == 0  # no line at all is not "not known"
    assert build_support_norms(env.db, trailing_quarters=200)["by_customer"] == []
    cost = evaluate_case_incremental_cost(env.db, case)
    assert (cost["support_usd"], cost["support_zar"], cost["cost_per_incremental_unit_usd"]) == (None, None, None)


def test_no_support_due_costs_zero_per_extra_unit_in_both_currencies(env, monkeypatch):
    monkeypatch.setattr(incremental_unit_cost, "_period_units", lambda *a, **k: [1.0] * 12)
    cost = evaluate_case_incremental_cost(env.db, _load(env, BELOW))
    assert cost["lift_qty"] and (cost["cost_per_incremental_unit_usd"], cost["cost_per_incremental_unit_zar"]) == (0, 0)


# --- a recompute --------------------------------------------------------------------------------------


def test_a_recompute_keeps_the_files_figure_and_follows_the_quantity(env):
    case = _load(env, BELOW)
    (line,) = _lines(env)
    line.result_qty = 12
    recompute_case_line(env.db, line, case=case, changed_input={"result_qty"})
    env.db.commit()
    assert _stored(env) == [[-50, -2.5, -500, -25, -600, -30]]
    assert _recon(env, case)["owed_amount"] == 0


# The stored figures of a real line. Its totals are more exact than its support per unit, and its result
# is 0 without a quantity: working any of them out again would change them.
EXACT = {
    "srp": 5999, "vat_rate": 0.15, "dealer_margin_pct": 0.05, "cost_basis": 4233.05, "dealer_price": 4233.0521,
    "estimate_qty": 1044, "result_qty": None, "support_unit": -0.0021, "support_usd": -0.0001,
    "ttl_support": -2.2421, "ttl_support_usd": -0.1260, "ttl_result": 0, "ttl_result_usd": 0,
}


def _exact(env):
    case = _load(env, BELOW)
    (line,) = _lines(env)
    for name, value in EXACT.items():
        setattr(line, name, value)
    case.channel, case.roe_snapshot = "disti", 17.8
    env.db.commit()
    return case, line


def _exact_now(env, line):
    env.db.expire_all()
    return {n: None if getattr(line, n) is None else float(getattr(line, n)) for n in EXACT}


def test_a_recompute_without_a_change_leaves_every_stored_figure(env):
    case, line = _exact(env)
    for run in (
        lambda: recompute_case_line(env.db, line, case=case),
        lambda: recompute_case(env.db, case, actor="t"),
    ):
        run()
        env.db.commit()
        assert _exact_now(env, line) == EXACT


@pytest.mark.parametrize(
    ("change", "follows"),
    [
        ({"estimate_qty": 1000}, {"ttl_support": -2.1, "ttl_support_usd": -0.118}),
        ({"result_qty": 1000}, {"ttl_result": -2.1, "ttl_result_usd": -0.118}),
        ({"srp": 5999, "estimate_qty": 1044}, {}),
    ],
)
def test_only_the_figures_of_a_changed_input_follow(env, change, follows):
    case, line = _exact(env)
    changed = changed_inputs(line, change)
    assert changed == (set(change) if follows else set())
    for name, value in change.items():
        setattr(line, name, value)
    recompute_case_line(env.db, line, case=case, changed_input=changed)
    env.db.commit()
    assert _exact_now(env, line) == pytest.approx({**EXACT, **change, **follows})


@pytest.mark.parametrize(
    ("change", "follows"),
    [
        ({"estimate_qty": -2}, {"ttl_support_usd": 5, "ttl_support": 100}),
        ({"result_qty": 4}, {"ttl_result_usd": -10, "ttl_result": -200}),
        ({"result_qty": None}, {"ttl_result_usd": None, "ttl_result": None}),
    ],
)
def test_a_line_with_usd_only_follows_its_quantity(env, change, follows):
    """The file gave the support per unit in USD only. A total left from the old quantity would lower the case."""
    case = _load(env, {}, {**BELOW, "support_unit": None})
    line = _lines(env)[1]
    before = _stored(env)[1]
    changed = changed_inputs(line, change)
    for name, value in change.items():
        setattr(line, name, value)
    recompute_case_line(env.db, line, case=case, changed_input=changed)
    env.db.commit()
    assert _stored(env)[1] == [follows.get(f, v) for f, v in zip(FIGURES, before)]
    assert _recon(env, case)["owed_amount"] == 1000 and case_support_usd(env.db, case.id) == 50


def test_a_new_price_is_multiplied_before_it_is_rounded(env):
    case = _load(env, {**BELOW, "estimate_qty": 10000})
    (line,) = _lines(env)
    changed = changed_inputs(line, {"cost_basis": 700})
    line.cost_basis = 700
    recompute_case_line(env.db, line, case=case, changed_input=changed)
    env.db.commit()
    assert _stored(env) == [[-82.6087, -4.1304, -826086.9565, -41304.3478, -660.8696, -33.0435]]


def test_another_rate_moves_only_the_usd_figures(env):
    case, line = _exact(env)
    case.roe_snapshot = 10
    recompute_case(env.db, case, actor="t", changed_input={RATE})
    env.db.commit()
    assert _exact_now(env, line) == pytest.approx({**EXACT, "support_usd": -0.0002, "ttl_support_usd": -0.2242})


def test_a_changed_cost_is_calculated_again_and_stays_visible(env):
    case = _load(env, BELOW)
    case.status = "draft"
    env.db.commit()
    (line,) = _lines(env)
    price = 1000 / 1.15 * 0.9
    with SimpleSession(env):
        shown = cases_api.patch_line(case.id, line.id, cases_api.LinePatch(remark="same price", srp=1000), user=USER)
        assert shown["support_unit"] == -50  # the same value is not a change
        shown = cases_api.patch_line(case.id, line.id, cases_api.LinePatch(cost_basis=700), user=USER)
        assert shown["support_unit"] == pytest.approx(700 - price, abs=0.001) and shown["no_support_due"]
        assert shown["counted"]["ttl_support"] == 0 and shown["ttl_support"] == pytest.approx((700 - price) * 10, abs=0.01)
        shown = cases_api.patch_line(case.id, line.id, cases_api.LinePatch(cost_basis=900), user=USER)
    assert shown["support_unit"] == pytest.approx(900 - price, abs=0.001) and not shown["no_support_due"]


def test_paid_more_than_owed_still_shows(env):
    case = _load(env, BELOW, status="settled")
    env.db.add(
        CporPaymentEvidence(
            case_id=case.id, external_case_code=env.code, customer_id=case.customer_id, amount=100, currency_code="ZAR",
            payment_status="closed", payment_date=D(2025, 3, 1), source_key="negative-support-" + env.code, raw_source_row={},
        )
    )
    env.db.commit()
    recon = _recon(env, case)
    assert (recon["owed_amount"], recon["paid_amount"], recon["outstanding_amount"]) == (0, 100, -100)

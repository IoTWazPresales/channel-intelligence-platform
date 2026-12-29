"""BACKLOG-307: a historical case keeps rows with different figures as separate lines, each line has its
own customer, and a line can be voided and restored. cip_test only; every test rolls back.
"""

# ruff: noqa: F811  (the imported ``env`` fixture is also a test argument)
from __future__ import annotations

import inspect
from datetime import date as D
from types import SimpleNamespace

import pytest
from app.api.v1.endpoints import cpor_cases as cases_api
from app.api.v1.endpoints import cpor_exports as exports_api
from app.api.v1.endpoints import cpor_historical_import as import_api
from app.core.my_accounts import request_account_view_ids, request_my_account_ids
from app.models.budget_ledger import BudgetLedgerEntry
from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.services.budget_ledger import case_ledger_amounts, proposed_pending_by_customer
from app.services.cpor.case_customers import load_case_customers
from app.services.cpor.customer_approval import issue_link
from app.services.cpor.export_xlsx import build_cpor_case_workbook_bytes
from app.services.cpor.historical_import.case_reasons import group_by_reason, sort_cases
from app.services.cpor.historical_import.case_state import check_cases
from app.services.cpor.payment_recon import load_payment_recon_by_case_id
from app.services.cpor.portfolio_intelligence import build_portfolio_intelligence
from app.services.cpor.settlement import build_settlement_consolidation
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from tests.test_cpor_historical_apply_rules_db import (  # noqa: F401  (env is the fixture)
    TOTALS,
    _apply,
    _case,
    _events,
    _held,
    _lines,
    _new_job,
    _row,
    env,
)

USER = {"id": "steward", "email": "planner@example.test", "tenant_id": "default", "role": "planner"}


def _figures(env):
    return [
        (x.id, x.customer_id, x.split_no, x.window_start, float(x.cost_basis or 0), float(x.estimate_qty), float(x.ttl_support or 0))
        for x in _lines(env)
    ]


def _same_as_file(result, rows):
    for name in TOTALS:
        assert result["totals"]["loaded"][name] == sum(float(getattr(r, name) or 0) for r in rows), name


def _newer_file(env):
    env.job = _new_job(env.db, env.source)


# --- separate lines ----------------------------------------------------------------------------


def test_rows_with_different_costs_are_separate_lines(env):
    rows = [_row(env, 1), _row(env, 2, cost_basis=850, estimate_qty=3), _row(env, 3, estimate_qty=4)]
    result = _apply(env)
    assert _held(result, env) is None
    assert [(x.split_no, float(x.cost_basis), float(x.estimate_qty)) for x in _lines(env)] == [
        (0, 900, 14),  # rows 1 and 3 are the same, so they are added together
        (1, 850, 3),
    ]
    _same_as_file(result, rows)


def test_several_customers_and_different_costs_together(env):
    first, second = env.customers
    rows = [
        _row(env, 1, customer_token="First"),
        _row(env, 2, customer_token="Second", resolved_customer_id=second),
        _row(env, 3, customer_token="Second", resolved_customer_id=second, cost_basis=850),
    ]
    result = _apply(env)
    assert [(x.customer_id, x.split_no, float(x.cost_basis)) for x in _lines(env)] == [
        (first, 0, 900), (second, 1, 900), (second, 2, 850),
    ]
    assert _case(env).customer_id == second  # the most rows
    _same_as_file(result, rows)
    shares = load_case_customers(env.db, [_case(env)])[_case(env).id]
    assert [c["customer_id"] for c in shares] == [second, first]
    assert sum(c["ttl_support_zar"] for c in shares) == result["totals"]["loaded"]["ttl_support"]


def test_a_cancelled_row_next_to_a_live_one_is_its_own_line(env):
    rows = [_row(env, 1), _row(env, 2, lifecycle_status="cancelled", result_qty=None, ttl_result=None, ttl_result_usd=None)]
    result = _apply(env)
    live, cancelled = _lines(env)
    assert float(live.result_qty) == 8 and cancelled.result_qty is None
    _same_as_file(result, rows)
    assert any("cancelled in the file" in n for n in result["review"][env.code])
    with SimpleSession(env):
        shown = cases_api.get_case(_case(env).id, user=USER)
    assert [x["cancelled_in_file"] for x in shown["lines"]] == [False, True]


# --- the same file, a newer file ------------------------------------------------------------------


def test_the_same_file_twice_changes_nothing(env):
    _row(env, 1)
    _row(env, 2, cost_basis=850)
    _row(env, 3, resolved_customer_id=env.customers[1], customer_token="Other")
    _apply(env)
    before, events = _figures(env), len(_events(env))
    again = _apply(env)
    assert again["outcomes"] == {"created": 0, "updated": 0, "source_record_only": 0, "unchanged": 1}
    assert (_figures(env), len(_events(env))) == (before, events)


def test_a_newer_file_with_moved_and_added_rows_updates_the_right_lines(env):
    """Two rows are put in above, so each old row's place now belongs to another row."""
    _row(env, 1, source_key="p1", cost_basis=900)
    _row(env, 2, source_key="p2", cost_basis=850)
    _row(env, 3, source_key="p3", cost_basis=800, resolved_customer_id=env.customers[1], customer_token="Other")
    _apply(env)
    old = {float(x.cost_basis): x.id for x in _lines(env)}
    _newer_file(env)
    env.db.execute(text("update import_cpor_historical_staging_line set source_key = 'old-' || source_key where source_key in ('p1','p2','p3')"))
    rows = [
        _row(env, 1, source_key="p1", cost_basis=700),
        _row(env, 2, source_key="p2", cost_basis=900, result_qty=9),  # was row 1; its result came in
        _row(env, 3, source_key="p3", cost_basis=850),  # was row 2
        _row(env, 4, source_key="p4", cost_basis=800, resolved_customer_id=env.customers[1], customer_token="Other"),
    ]
    result = _apply(env)
    now = {float(x.cost_basis): x for x in _lines(env)}
    assert len(now) == 4 and {c: now[c].id for c in old} == old
    assert float(now[900].result_qty) == 9 and now[800].customer_id == env.customers[1]
    assert result["lines_not_in_file"] == {}
    _same_as_file(result, rows)


def test_a_row_that_moved_and_got_other_dates_keeps_its_line(env):
    _row(env, 1, source_key="p1", estimate_qty=17)
    _apply(env)
    (line_id,) = [x.id for x in _lines(env)]
    _newer_file(env)
    _row(env, 9, source_key="p9", estimate_qty=17, window_start=D(2025, 1, 13))
    _apply(env)
    (line,) = _lines(env)
    assert line.id == line_id and line.window_start == D(2025, 1, 13)


# --- the database still refuses copies --------------------------------------------------------------


def _copy(line, **over):
    fields = (
        "case_id", "customer_id", "product_id", "distributor_id", "pod_quarter", "window_start", "window_end",
        "srp", "vat_rate", "dealer_margin_pct", "estimate_qty", "split_no",
    )
    return CporCaseLine(**{**{f: getattr(line, f) for f in fields}, **over})


def test_the_database_refuses_a_second_line_with_the_same_key(env):
    _row(env, 1)
    _apply(env)
    (line,) = _lines(env)
    with pytest.raises(IntegrityError), env.db.begin_nested():
        env.db.add(_copy(line))
        env.db.flush()


def test_a_line_written_without_a_customer_gets_the_customer_of_the_case(env):
    _row(env, 1)
    _apply(env)
    new = _copy(_lines(env)[0], customer_id=None, split_no=5)
    env.db.add(new)
    env.db.flush()
    env.db.refresh(new)
    assert new.customer_id == _case(env).customer_id


# --- void and restore -------------------------------------------------------------------------------


class SimpleSession:
    """Point the case endpoints at the test's own transaction."""

    def __init__(self, env):
        self.patch = pytest.MonkeyPatch()
        self.patch.setattr(cases_api, "SessionLocal", env.session)
        self.patch.setattr(exports_api, "SessionLocal", env.session)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.patch.undo()


def _counted(env):
    """The case's figures as different readers count them."""
    db, case = env.db, _case(env)
    db.expire_all()
    usd = float(db.scalar(select(func.sum(CporCaseLine.ttl_support_usd)).where(CporCaseLine.case_id == case.id)) or 0)
    settlement = build_settlement_consolidation(db, case.id)
    return {
        "lines": len(_lines(env)),
        "settlement": len(settlement["lines"]),
        "owed": load_payment_recon_by_case_id(db, [case])[case.id]["owed_amount"],
        "usd": usd,
        "ledger": case_ledger_amounts(db, case.id)["consumed_usd"],
        "portfolio": build_portfolio_intelligence(db, customer_id=case.customer_id)["totals"],
    }


def test_void_and_restore(env):
    _row(env, 1)
    _row(env, 2, cost_basis=850, ttl_support=300, ttl_support_usd=15)
    _apply(env)
    case, (_keep, gone) = _case(env), _lines(env)
    env.db.add(
        BudgetLedgerEntry(
            tenant_id="default", entry_type="consume", product_line="", landed_quarter="", amount_usd=40,
            case_id=case.id, case_line_id=gone.id, customer_id=case.customer_id, source_tag="historical",
        )
    )
    env.db.commit()
    before = _counted(env)
    with SimpleSession(env):
        with pytest.raises(HTTPException) as refused:
            cases_api.void_case_line(case.id, gone.id, SimpleNamespace(reason="  "), user=USER)
        assert refused.value.status_code == 409
        shown = cases_api.void_case_line(case.id, gone.id, cases_api.VoidLineBody(reason="Typed twice"), user=USER)
        assert [x["id"] for x in shown["lines"]] == [_keep.id]
        (voided,) = shown["voided_lines"]
        assert (voided["void_reason"], voided["voided_by"]) == ("Typed twice", USER["email"]) and voided["voided_at"]
        assert voided["ttl_support"] == 300  # the figures stay
        after = _counted(env)
        assert (after["lines"], after["settlement"], after["owed"], after["usd"], after["ledger"]) == (1, 1, 1000, 50, 0)
        assert after["portfolio"] != before["portfolio"]

        # The same file does not bring it back, and says so.
        result = _apply(env)
        assert len(_lines(env)) == 1 and result["voided_lines_in_file"] == {env.code: [gone.id]}
        assert result["totals"]["file"] == result["totals"]["loaded"]
        assert _apply(env)["outcomes"]["unchanged"] == 1

        shown = cases_api.restore_case_line(case.id, gone.id, None, user=USER)
    assert shown["voided_lines"] == [] and _counted(env) == before
    kinds = list(env.db.scalars(select(CporCaseEvent.event_type).where(CporCaseEvent.case_id == case.id).order_by(CporCaseEvent.id)))
    assert "line_voided" in kinds and "line_restored" in kinds
    assert _held(_apply(env), env) is None  # voiding is not an edit of the figures


def test_a_restored_line_may_not_become_a_copy(env):
    _row(env, 1)
    _apply(env)
    case, (line,) = _case(env), _lines(env)
    with SimpleSession(env):
        cases_api.void_case_line(case.id, line.id, cases_api.VoidLineBody(reason="Wrong"), user=USER)
        env.db.add(_copy(line))
        env.db.commit()
        with pytest.raises(HTTPException) as refused:
            cases_api.restore_case_line(case.id, line.id, None, user=USER)
    assert refused.value.status_code == 409 and "Another line" in refused.value.detail


# --- a person who works on one of the customers -------------------------------------------------------


@pytest.fixture
def shared(env):
    _row(env, 1, customer_token="First")
    _row(env, 2, customer_token="First", resolved_product_id=env.products[1])
    _row(env, 3, customer_token="Second", resolved_customer_id=env.customers[1], ttl_support=700, ttl_support_usd=35)
    _apply(env)
    return _case(env)


def _only(customer_id, var=request_my_account_ids):
    class Scope:
        def __enter__(self):
            self.token = var.set(frozenset([customer_id]))

        def __exit__(self, *exc):
            var.reset(self.token)

    return Scope()


def _list(**asked):
    names = inspect.signature(cases_api.list_cases).parameters
    plain = {n: p.default.default for n, p in names.items() if n != "user"}
    return cases_api.list_cases(**{**plain, "page": 1, "page_size": 5, **asked}, user=USER)


def test_a_shared_case_shows_every_customer_and_adds_up(env, shared):
    with SimpleSession(env):
        shown = cases_api.get_case(shared.id, user=USER)
        listed = {c: _list(customer_id=c, q=env.code) for c in env.customers}
    assert len(shown["customers"]) == 2 and shown["customer_name"].count(", ") >= 1
    assert sum(c["ttl_support_zar"] for c in shown["customers"]) == shown["ttl_support_zar"] == 2700
    for page in listed.values():  # found under either customer, and never twice
        assert [i["id"] for i in page["items"]] == [shared.id] and page["total"] == 1
        assert page["items"][0]["customer_name"] == shown["customer_name"]


def test_a_person_with_one_customer_sees_only_that_part(env, shared):
    first, second = env.customers
    with SimpleSession(env), _only(second):
        shown = cases_api.get_case(shared.id, user=USER)
        assert [x["customer_id"] for x in shown["lines"]] == [second]
        assert [c["customer_id"] for c in shown["customers"]] == [second] and shown["customer_id"] == second
        assert shown["ttl_support_zar"] == 700 and shown["import_review"] == []
        assert [x["customer_id"] for x in cases_api.get_settlement(shared.id)["lines"]] == [second]
        assert all(e["payload_json"] is None for e in cases_api.list_events(shared.id))
        assert cases_api.cpor_payment_recon(shared.id, user=USER)["owed_amount"] == 700
        with pytest.raises(HTTPException) as refused:
            exports_api.list_exports(shared.id)
        assert refused.value.status_code == 403
    other = env.db.scalar(select(func.max(CporCaseLine.customer_id))) + 1
    with SimpleSession(env), _only(other):
        for call in (lambda: cases_api.get_case(shared.id, user=USER), lambda: cases_api.get_settlement(shared.id)):
            with pytest.raises(HTTPException) as missing:
                call()
            assert missing.value.status_code == 404


def test_a_person_with_one_customer_cannot_change_another_customers_line(env, shared):
    theirs = next(x for x in _lines(env) if x.customer_id == env.customers[0])
    with SimpleSession(env), _only(env.customers[1], request_account_view_ids):
        with pytest.raises(HTTPException) as missing:
            cases_api.void_case_line(shared.id, theirs.id, cases_api.VoidLineBody(reason="x"), user=USER)
        assert missing.value.status_code == 404
        mine = next(x for x in _lines(env) if x.customer_id == env.customers[1])
        shown = cases_api.void_case_line(shared.id, mine.id, cases_api.VoidLineBody(reason="x"), user=USER)
    # The answer to a change shows no more than a read does.
    assert shown["lines"] == [] and [x["id"] for x in shown["voided_lines"]] == [mine.id]


def test_budget_and_portfolio_split_by_the_lines_customer(env, shared):
    shared.status = "proposed"
    env.db.commit()
    env.db.expire_all()
    pending: dict[int, float] = {}
    for row in proposed_pending_by_customer(env.db):
        pending[row[0]] = pending.get(row[0], 0) + float(row[-1])
    assert pending[env.customers[0]] >= 100 and pending[env.customers[1]] >= 35
    ours = env.db.scalars(select(CporCase).where(CporCase.case_code == env.code)).one()
    assert float(sum(x.ttl_support_usd for x in ours.lines)) == 135


def test_an_export_names_each_lines_customer_and_no_sign_off_link_is_made(env, shared):
    from io import BytesIO

    from openpyxl import load_workbook

    data, _digest, _meta = build_cpor_case_workbook_bytes(env.db, shared.id)
    sheet = load_workbook(BytesIO(data))["Reseller"]
    assert len({r[2] for r in sheet.iter_rows(min_row=2, values_only=True)}) == 2
    with pytest.raises(ValueError, match="more than one customer"):
        issue_link(env.db, case_id=shared.id, recipient_email="a@example.test", actor="t", send=lambda **k: None)


# --- loaded, ready, held ------------------------------------------------------------------------------


def _groups(env):
    rows = list(env.db.scalars(select(api_row()).where(api_row().import_job_id == env.job.id)))
    applied = ((env.job.staged_metadata or {}).get("cpor_historical") or {}).get("apply") or {}
    checks = check_cases(env.db, env.job, rows)
    return applied, checks, sort_cases(applied, checks)


def api_row():
    from app.models.cpor_historical import ImportCporHistoricalStagingLine

    return ImportCporHistoricalStagingLine


def test_loaded_ready_and_held_are_apart_and_checks_are_grouped(env):
    row = _row(env, 1)
    _row(env, 2, cost_basis=850, lifecycle_status="ended")
    _row(env, 3, case_code=env.code + "-H", window_end=D(2024, 1, 1))
    assert _groups(env)[2] == {"loaded": [], "update": [], "ready": [env.code], "held": [env.code + "-H"]}
    _apply(env)
    applied, checks, stand = _groups(env)
    assert stand == {"loaded": [env.code], "update": [], "ready": [], "held": [env.code + "-H"]}
    groups = {g["reason"]: g for g in group_by_reason(env.db, applied, checks, stand["loaded"])}
    assert set(groups) == {"statuses_differ", "separate_lines"}
    assert groups["statuses_differ"]["decide"] and groups["separate_lines"]["decide"] is None
    assert groups["statuses_differ"]["case_count"] == 1
    row.resolved_product_id = env.products[1]  # matched again: this case would load again
    env.db.flush()
    assert _groups(env)[2]["ready"] == [env.code]


# --- ended rows without a result ------------------------------------------------------------------

NO_RESULT = {"result_qty": 0, "ttl_result": 0, "ttl_result_usd": None}


def _ended(env, n, **over):
    return _row(env, n, lifecycle_status="ended", resolved_product_id=env.products[n - 1], **{**NO_RESULT, **over})


def test_ended_rows_without_a_result_do_not_keep_a_settled_case_open(env):
    rows = [_row(env, 1), _ended(env, 2), _ended(env, 3, result_qty=None, ttl_result=None)]
    result = _apply(env)
    assert _case(env).status == "settled"
    assert [n.split(" have")[0] for n in result["review"][env.code]] == ["2 ended row(s)"]
    assert _events(env)[-1].payload_json["status"]["ended_without_result"] == 2
    assert [float(x.estimate_qty) for x in _lines(env)] == [10, 10, 10]
    _same_as_file(result, rows)
    with SimpleSession(env):
        shown = cases_api.get_case(_case(env).id, user=USER)
    assert shown["import_review"] == result["review"][env.code]
    assert shown["import_review_decide"] is False  # information only: nothing to check on the case
    assert _apply(env)["outcomes"]["unchanged"] == 1


@pytest.mark.parametrize("result", [{"result_qty": 1}, {"ttl_result": 100}, {"ttl_result_usd": 5}])
def test_an_ended_row_with_a_result_keeps_the_case_open(env, result):
    _row(env, 1)
    _ended(env, 2)
    _ended(env, 3, **result)
    review = _apply(env)["review"][env.code]
    assert _case(env).status == "ended"
    with SimpleSession(env):
        assert cases_api.get_case(_case(env).id, user=USER)["import_review_decide"] is True
    assert any("ended 1, settled 1" in n for n in review) and any(n.startswith("1 ended row(s)") for n in review)


@pytest.mark.parametrize(("first", "expected"), [("ended", "ended"), ("cancelled", "ended"), ("draft", "draft")])
def test_the_rule_needs_settled_rows_and_nothing_else_open(env, first, expected):
    _row(env, 1, lifecycle_status=first, **NO_RESULT)
    _ended(env, 2)
    if first == "draft":
        _row(env, 3, resolved_product_id=env.products[2])
    _apply(env)
    assert _case(env).status == expected


def _loaded_before_the_rule(env):
    """As the apply of 28 Dec left it: ended, with nothing said about the ended rows."""
    _row(env, 1)
    _ended(env, 2)
    _apply(env)
    event = _events(env)[-1]
    event.payload_json = {**event.payload_json, "status": {"file": "ended", "used": "ended", "kept": False}, "review": []}
    _case(env).status = _case(env).workflow_status = "ended"
    env.job.staged_metadata = {"cpor_historical": {"apply": {"applied_cases": 1}}}
    env.db.flush()


def test_a_loaded_case_is_ready_to_update_and_only_its_status_changes(env, monkeypatch):
    _loaded_before_the_rule(env)
    assert _groups(env)[2] == {"loaded": [], "update": [env.code], "ready": [], "held": []}
    env.job.stage = "loaded"
    env.db.commit()
    started = []
    monkeypatch.setattr(import_api, "SessionLocal", env.session)
    monkeypatch.setattr(import_api, "_dispatch_cpor_historical_apply", lambda j: (started.append(j) or True, None))
    shown = import_api.historical_job_summary(env.job.id, _user=USER)
    assert (shown["cases_loaded"], shown["cases_to_update"], shown["cases_ready"], shown["cases_blocked"]) == (0, 1, 0, 0)
    assert shown["file_account"]["loaded"]["cases"] == 1
    assert [g["reason"] for g in shown["loaded_checks"]] == ["ended_without_result"]
    before = _figures(env)
    asked = import_api.ApplyBody(confirm=True, revision=shown["revision"])
    import_api.historical_apply(env.job.id, asked, user=USER)
    assert started == [env.job.id]  # the apply is not refused as "nothing to load"
    env.db.expire_all()
    result = _apply(env)
    assert result["outcomes"]["updated"] == 1 and _case(env).status == "settled"
    assert _events(env)[-1].payload_json["changed"] == {"case": ["status", "workflow_status"], "lines": {}}
    assert _figures(env) == before
    assert _groups(env)[2]["loaded"] == [env.code]
    asked.revision = import_api.historical_job_summary(env.job.id, _user=USER)["revision"]
    with pytest.raises(HTTPException) as refused:
        import_api.historical_apply(env.job.id, asked, user=USER)
    assert refused.value.detail["error"] == "nothing_to_load"


def test_a_status_a_person_set_stays_and_is_not_shown_as_an_update(env):
    _loaded_before_the_rule(env)
    case = _case(env)
    env.db.add(CporCaseEvent(case_id=case.id, event_type="transition_cancel", actor="7", payload_json={"to": "cancelled"}))
    case.status = case.workflow_status = "cancelled"
    env.db.flush()
    assert _groups(env)[2]["loaded"] == [env.code]
    review = _apply(env)["review"][env.code]
    assert _case(env).status == "cancelled"
    assert any("The file says settled, but user 7" in n for n in review)

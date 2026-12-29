"""CPOR payments: matching like the other importers, and finding the case (BACKLOG-307).

cip_test only, and every test rolls back.
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.api.v1.endpoints import cpor_cases as cases_api
from app.api.v1.endpoints import cpor_historical_import as shared
from app.api.v1.endpoints import cpor_payment_evidence as api
from app.core.my_accounts import request_my_account_ids
from app.core.security import Role
from app.db.session_sync import SessionLocal
from app.models.budget_ledger import BudgetLedgerEntry
from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.cpor_payment import CporPaymentEvidence as Paid
from app.models.cpor_payment import ImportCporPaymentStagingLine as Staged
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.import_distributor_si import CustomerSourceTokenAlias, DistributorSourceTokenAlias
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.budget_ledger import case_ledger_amounts
from app.services.cpor.historical_import import apply_sync as cases_apply
from app.services.cpor.historical_import import resolution_plan_apply_sync as plan_apply
from app.services.cpor.historical_import.ignored_names import ignored_entities
from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
from app.services.cpor.payment_evidence import pipeline
from app.services.cpor.payment_evidence.case_link import code_parts
from app.services.cpor.payment_evidence.overlay_read import build_payment_evidence_overlay
from app.services.cpor.payment_recon import load_payment_recon_by_case_id
from app.services.cpor.promotion_type_vocab import channels
from fastapi import HTTPException
from openpyxl import Workbook
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

FIELD = {"customer": "customer_token", "distributor": "distributor_token", "case": "external_case_code"}
TARGET = {"customer": "resolved_customer_id", "distributor": "resolved_distributor_id", "case": "linked_case_id"}


@pytest.fixture
def env(monkeypatch):
    with SessionLocal() as probe:
        if probe.scalar(text("select current_database()")) != "cip_test":
            pytest.skip("cip_test only")
        connection = probe.connection()
        make = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        db: Session = make()
        for module in (api, shared, pipeline, plan_apply, cases_apply, cases_api):
            monkeypatch.setattr(module, "SessionLocal", make)
        pipeline.ensure_default_payment_profile(db)
        source = db.scalar(
            select(SourceDefinition).join(ImportTemplate).where(ImportTemplate.slug == "cpor_payment_evidence")
        )
        tag = uuid4().hex[:8].upper()
        e = SimpleNamespace(db=db, source=source, tag=tag, n=0, make=make, tenant=source.tenant_id)
        e.a, e.b = (_record(e, "customer", f"{name} {tag}") for name in ("Alpha", "Beta"))
        e.d = _record(e, "distributor", f"Delta {tag}")
        e.job = _job(e)
        e.user = {
            "id": 1, "email": None, "display_name": "Steward One", "tenant_id": e.tenant, "role": Role.STEWARD,
        }
        yield e
        db.close()
        probe.rollback()


def _job(e, slug="cpor_payment_evidence", source=None):
    job = ImportJob(
        source_id=(source or e.source).id, tenant_id=e.tenant, template_slug=slug,
        stage="validated", status="needs_review", file_name="payments-test.xlsx",
    )
    e.db.add(job)
    e.db.flush()
    return job


def _record(e, entity, name):
    row = (DimCustomer if entity == "customer" else DimDistributor)(
        name=name, code=uuid4().hex[:30], tenant_id=e.tenant
    )
    e.db.add(row)
    e.db.flush()
    return row


def _code(e, n=1):
    return f"C{e.tag}{n:02d}"


def _pay(e, code=None, *, job=None, **over):
    e.n += 1
    row = Staged(**{
        "import_job_id": (job or e.job).id, "source_key": f"t:{uuid4().hex}", "source_row_number": e.n,
        "sheet_name": "Detail", "external_case_code": code or _code(e, 99), "customer_token": e.a.name,
        "resolved_customer_id": e.a.id, "amount": 100, "currency_code": "USD", "payment_status": "closed",
        "payment_date": date(2026, 3, 1), "raw_source_row": {"row": e.n}, **over,
    })
    e.db.add(row)
    e.db.flush()
    return row


def _case(e, code, *customers, status="settled", support=1000, currency="ZAR", **over):
    """A case with one line per customer."""
    customers = customers or (e.a,)
    case = CporCase(**{
        "case_code": code, "case_name": f"Case {code}", "tenant_id": e.tenant, "customer_id": customers[0].id,
        "promotion_type": "Sell out PP", "window_start": date(2026, 1, 1), "window_end": date(2026, 1, 31),
        "status": status, "workflow_status": "closed", "currency_code": currency, "channel": "reseller",
        "origin": "historical_import", **over,
    })
    e.db.add(case)
    e.db.flush()
    product = e.db.scalar(select(DimProduct.id).order_by(DimProduct.id).limit(1))
    for customer in customers:
        e.db.add(CporCaseLine(
            case_id=case.id, window_start=case.window_start, window_end=case.window_end, customer_id=customer.id, distributor_id=e.d.id, product_id=product,
            srp=1000, vat_rate=0.15, dealer_margin_pct=0.1, cost_basis=900, estimate_qty=1, dealer_price=800,
            support_unit=100, support_usd=5, ttl_support=support, ttl_support_usd=support / 20,
        ))
    e.db.flush()
    return case


def _summary(e, job=None):
    e.db.commit()
    out = api.job_summary((job or e.job).id, e.user)
    e.db.expire_all()
    return out


def _open(e, entity, job=None):
    return {c["token"]: c for c in _summary(e, job)["candidate_snapshot"][entity]}


def _bulk(e, action, entity, tokens, *, apply=True, job=None, user=None, **over):
    job = job or e.job
    ids = [get_or_create_token_surrogate(e.db, job_id=job.id, entity=entity, token=t) for t in tokens]
    e.db.commit()
    body = api.CporBulkStewardBody(action=action, candidate_ids=ids, **over)
    out = (api.steward_bulk_apply if apply else api.steward_bulk_preview)(job.id, body, user or e.user)
    e.db.expire_all()
    return SimpleNamespace(**out, by={r["token"]: r for r in out["results"]})


def _load(e, job=None):
    e.db.commit()
    out = pipeline.run_cpor_payment_apply_job((job or e.job).id)
    e.db.expire_all()
    return out


def _paid(e, *codes):
    return list(e.db.scalars(select(Paid).where(Paid.external_case_code.in_(codes)).order_by(Paid.id)))


def _channel(e):
    return channels(e.tenant)[0]


def _links(e):
    e.db.commit()
    return api.payment_links_preview(e.user)


def _link(e, shown, **choices):
    out = api.payment_links_apply(api.LinkPaymentsBody(token=shown["token"], confirm=True, choices=choices), e.user)
    e.db.expire_all()
    return out


def _ledger(e, *payments):
    """Standing paid rows of these payments: (case, usd, local)."""
    rows = list(e.db.scalars(select(BudgetLedgerEntry).where(
        BudgetLedgerEntry.payment_evidence_id.in_([p.id for p in payments]), BudgetLedgerEntry.entry_type == "paid"
    )))
    back = {r.reverses_entry_id for r in rows}
    return sorted(
        (r.case_id, float(r.amount_usd or 0), float(r.amount_local or 0))
        for r in rows if r.reverses_entry_id is None and r.id not in back
    )


def _refused(call, status=409):
    with pytest.raises(HTTPException) as refused:
        call()
    assert refused.value.status_code == status
    return refused.value.detail


# --------------------------------------------------------------------------- suggestions


def _alias(e, entity, name, record, *, source=None, **over):
    from app.services.imports.distributor_sales_inventory import _norm_key
    from app.services.imports.provisional_entity_identity import customer_source_token_alias_key

    if entity == "customer":
        row = CustomerSourceTokenAlias(
            raw_token=name, normalized_token=customer_source_token_alias_key(name), customer_id=record.id,
            source_definition_id=source, status="approved", tenant_id=e.tenant, **over,
        )
    else:
        row = DistributorSourceTokenAlias(
            raw_token=name, normalized_token=_norm_key(name), distributor_id=record.id,
            source_definition_id=source, status="approved", tenant_id=e.tenant, **over,
        )
    e.db.add(row)
    e.db.flush()


def _other_source(e):
    return e.db.scalar(select(SourceDefinition.id).where(SourceDefinition.id != e.source.id).limit(1))


@pytest.mark.parametrize("entity", ["customer", "distributor"])
def test_a_name_approved_in_another_import_is_high_but_waits_for_a_person(env, entity):
    record = env.b if entity == "customer" else env.d
    name = f"Zeta Trading {env.tag}"
    _alias(env, entity, name, record, source=_other_source(env))
    row = _pay(env, **{FIELD[entity]: name, TARGET[entity]: None})
    api.re_resolve(env.job.id, env.user)
    shown = _summary(env)
    item = next(c for c in shown["candidate_snapshot"][entity] if c["token"] == name)
    assert (item["plan_class"], item["confidence_band"]) == ("ready_to_map", "high")
    assert item["suggestions"][0]["dim_id"] == record.id and "Approved name" in item["match_reason"]
    assert getattr(row, TARGET[entity]) is None
    ready = [r for r in shown["plan"]["rows"] if r["ready"]]
    out = plan_apply.run_cpor_historical_resolution_plan_apply_sync(env.job.id, {
        "candidate_ids": [r["candidate_id"] for r in ready], "revision": shown["revision"], "user": env.user,
        "expected_targets": {str(r["candidate_id"]): r["suggested_target_id"] for r in ready},
    })
    env.db.expire_all()
    assert (out["applied"], out["failed"]) == (len(ready), 0)
    assert getattr(row, TARGET[entity]) == record.id
    assert api.payment_matched_names(env.job.id, env.user)["names"][0]["how"] == "apply_ready"


def test_two_approved_records_for_one_name_go_to_a_person(env):
    name = f"Zeta Trading {env.tag}"
    _alias(env, "customer", name, env.a, source=_other_source(env))
    _alias(env, "customer", name, env.b, source=None)
    _pay(env, customer_token=name, resolved_customer_id=None)
    item = _open(env, "customer")[name]
    assert item["plan_class"] == "ambiguous_eligible"
    assert {s["dim_id"] for s in item["suggestions"][:2]} == {env.a.id, env.b.id}


def test_linked_cases_that_name_someone_else_lower_an_approved_name(env):
    name = f"Zeta Trading {env.tag}"
    _alias(env, "customer", name, env.b, source=_other_source(env))
    _case(env, _code(env), env.a)
    _pay(env, _code(env), customer_token=name, resolved_customer_id=None)
    item = _open(env, "customer")[name]
    assert (item["plan_class"], item["confidence_band"]) == ("needs_review", "medium")
    assert "have other customers" in item["suggestions"][0]["support"]


def test_the_linked_case_supports_a_similar_name_and_nothing_is_applied_by_itself(env):
    name = f"Alphaa {env.tag}"  # one letter more than the customer
    _case(env, _code(env), env.a)
    row = _pay(env, _code(env), customer_token=name, resolved_customer_id=None)
    api.re_resolve(env.job.id, env.user)
    item = _open(env, "customer")[name]
    env.db.refresh(row)
    assert row.resolved_customer_id is None and item["plan_class"] == "needs_review"
    top = item["suggestions"][0]
    assert top["dim_id"] == env.a.id and top["support"] == "Customer of 1 of the 1 linked case(s)"
    assert item["confidence_band"] == "medium"


# --------------------------------------------------------------------------- matching actions


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("entity", ["customer", "distributor", "case"])
def test_map_one_and_many_then_undo(env, entity, many):
    names = [f"N{i}{env.tag}" for i in range(3 if many else 1)]
    rows = [_pay(env, **{FIELD[entity]: n, TARGET[entity]: None}) for n in names]
    target = {"customer": env.b, "distributor": env.d, "case": _case(env, _code(env, 50))}[entity].id
    done = _bulk(env, f"map_{entity}", entity, names, **{f"{entity}_id": target})
    assert (done.applied, done.failed) == (len(names), 0)
    assert {getattr(r, TARGET[entity]) for r in rows} == {target}
    assert done.by[names[0]]["amounts"] == {"USD": 100.0}
    keys = [m["key"] for m in api.payment_matched_names(env.job.id, env.user)["names"]]
    assert len(keys) == len(names)
    back = api.payment_undo(env.job.id, api.UndoMatchesBody(keys=keys), env.user)
    env.db.expire_all()
    assert back["totals"]["rows"] == len(names)
    assert {getattr(r, TARGET[entity]) for r in rows} == {None}


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("entity", ["customer", "distributor"])
def test_create_one_and_many_and_skip_what_cannot_be_created(env, entity, many):
    names = [f"Quite New Company {i} {env.tag}" for i in range(3 if many else 1)]
    there = (env.b if entity == "customer" else env.d).name
    rows = [_pay(env, **{FIELD[entity]: n, TARGET[entity]: None}) for n in [*names, there]]
    done = _bulk(env, f"create_provisional_{entity}", entity, [*names, there])
    assert (done.applied, done.failed) == (len(names), 1)
    assert done.by[there]["skip_reason"] and done.by[there]["detail"]
    assert all(getattr(r, TARGET[entity]) for r in rows[:-1]) and getattr(rows[-1], TARGET[entity]) is None


def test_a_planner_matches_but_does_not_create(env):
    _pay(env, customer_token="New " + env.tag, resolved_customer_id=None)
    planner = {**env.user, "role": Role.PLANNER}
    _refused(lambda: _bulk(env, "create_provisional_customer", "customer", ["New " + env.tag], user=planner), 403)
    assert _bulk(env, "map_customer", "customer", ["New " + env.tag], user=planner, customer_id=env.a.id).applied == 1


@pytest.mark.parametrize("many", [False, True])
@pytest.mark.parametrize("entity", ["customer", "distributor", "case"])
def test_ignore_says_the_amounts_and_bring_back(env, entity, many):
    names = [f"N{i}{env.tag}" for i in range(3 if many else 1)]
    rows = [
        _pay(env, **{FIELD[entity]: n, TARGET[entity]: None}, currency_code=c, amount=a)
        for n in names for c, a in (("USD", 100), ("ZAR", 30))
    ]
    shown = _bulk(env, "ignore", entity, names, apply=False)
    assert shown.totals["effect"]["rows"] == 2 * len(names)
    assert shown.totals["effect"]["amounts"] == {"USD": 100.0 * len(names), "ZAR": 30.0 * len(names)}
    assert not any(r.skip_apply for r in rows)
    _bulk(env, "ignore", entity, names, notes="not ours")
    assert all(r.skip_apply and entity in ignored_entities(r.flags_json) for r in rows)
    listed = _summary(env)["ignored"]["names"]
    assert {(n["entity"], n["token"]) for n in listed} == {(entity, n) for n in names}
    assert listed[0]["amounts"] == {"USD": 100.0, "ZAR": 30.0}
    _bulk(env, "restore", entity, names)
    assert not any(r.skip_apply for r in rows)


def test_a_name_with_200_rows_is_one_action(env):
    name = "Many " + env.tag
    rows = [_pay(env, customer_token=name, resolved_customer_id=None) for _ in range(200)]
    assert _bulk(env, "map_customer", "customer", [name], customer_id=env.b.id).by[name]["row_count"] == 200
    assert {r.resolved_customer_id for r in rows} == {env.b.id}


def test_two_tabs_the_old_one_is_refused(env):
    name = "Tab " + env.tag
    _pay(env, customer_token=name, resolved_customer_id=None)
    old = _summary(env)
    _bulk(env, "map_customer", "customer", [name], customer_id=env.a.id)
    again = _bulk(env, "map_customer", "customer", [name], customer_id=env.b.id)
    assert (again.applied, again.by[name]["skip_reason"]) == (0, "not_open")
    _refused(lambda: api.apply_job(env.job.id, shared.ApplyBody(confirm=True, revision=old["revision"]), env.user))


def test_undo_leaves_applied_payments_and_says_how_many(env):
    name = "Undo " + env.tag
    done, waiting = (_pay(env, customer_token=name, resolved_customer_id=None) for _ in range(2))
    waiting.skip_apply = True
    waiting.flags_json = {"steward_ignored": {"distributor": {}}}
    env.db.flush()
    _bulk(env, "map_customer", "customer", [name], customer_id=env.b.id)
    _load(env)
    key = api.payment_matched_names(env.job.id, env.user)["names"][0]["key"]
    shown = api.payment_undo_preview(env.job.id, api.UndoMatchesBody(keys=[key]), env.user)["results"][0]
    assert shown["stay_loaded"] == 1 and not shown["ok"] and "already applied" in shown["detail"]
    assert env.db.scalar(select(Paid.customer_id).where(Paid.source_key == done.source_key)) == env.b.id


def test_an_undone_match_is_not_made_again_without_a_person(env):
    case = _case(env, _code(env))
    row = _pay(env, _code(env), linked_case_id=None)
    _bulk(env, "map_case", "case", [_code(env)], case_id=case.id)
    keys = [m["key"] for m in api.payment_matched_names(env.job.id, env.user)["names"]]
    api.payment_undo(env.job.id, api.UndoMatchesBody(keys=keys), env.user)
    api.re_resolve(env.job.id, env.user)
    env.db.expire_all()
    assert row.linked_case_id is None
    assert _open(env, "case")[_code(env)]["plan_class"] == "needs_review"


# --------------------------------------------------------------------------- finding the case


def test_combined_codes_are_read_part_by_part():
    assert code_parts("C24988372>C24A98061") == ["C24988372", "C24A98061"]
    assert code_parts("C24988372") == [] and code_parts("C24988372 see remark") == []


def test_exact_and_part_of_a_combined_code_give_the_case(env):
    one, old, new = _code(env, 1), _code(env, 2), _code(env, 3)
    single, combined = _case(env, one), _case(env, f"{old}>{new}")
    rows = [_pay(env, c) for c in (one, old, new, f"{old}>{new}", _code(env, 4), one[:-1])]
    api.re_resolve(env.job.id, env.user)
    env.db.expire_all()
    assert [r.linked_case_id for r in rows] == [single.id, combined.id, combined.id, combined.id, None, None]


def test_two_cases_that_fit_go_to_review_with_both(env):
    old, new = _code(env, 2), _code(env, 3)
    first, second = _case(env, old, status="cancelled"), _case(env, f"{old}>{new}")
    row = _pay(env, old)
    api.re_resolve(env.job.id, env.user)
    env.db.expire_all()
    assert row.linked_case_id is None
    item = _open(env, "case")[old]
    assert item["plan_class"] == "ambiguous_eligible"
    assert {s["dim_id"] for s in item["suggestions"]} == {first.id, second.id}
    _load(env)
    assert _paid(env, old)[0].case_id is None
    shown = _links(env)
    several = next(s for s in shown["several"] if s["code"] == old)
    assert {f["case_id"] for f in several["fits"]} == {first.id, second.id}
    assert old not in {c["case_code"] for c in shown["cases"]}
    assert _link(env, shown, **{old: second.id})["payments"] >= 1
    assert _paid(env, old)[0].case_id == second.id


def test_case_first_and_payment_later(env):
    case = _case(env, _code(env))
    _pay(env, _code(env))
    out = _load(env)
    paid = _paid(env, _code(env))
    assert paid[0].case_id == case.id and _ledger(env, *paid) == [(case.id, 100.0, 0.0)]
    assert out["file_account"]["with_case"]["rows"] == 1


def test_payment_first_and_case_later_linked_once_with_one_action(env):
    codes = [_code(env, 1), _code(env, 2), _code(env, 3)]
    for code, currency in zip(codes, ("USD", "ZAR", "USD"), strict=True):
        _pay(env, code, currency_code=currency, amount=50)
    before = _links(env)["groups"]
    _load(env)
    assert [p.case_id for p in _paid(env, *codes)] == [None] * 3
    first = _case(env, codes[0], status="approved")
    second = _case(env, f"{codes[1]}>{codes[2]}")
    shown = _links(env)

    def added(rule, what):
        return {
            c: v - (before[rule][what].get(c, 0) if before else 0)
            for c, v in shown["groups"][rule][what].items()
            if v != before[rule][what].get(c, 0)
        }

    assert shown["groups"]["exact"]["payments"] - before["exact"]["payments"] == 1
    assert added("exact", "amounts") == {"USD": 50.0} and added("part", "amounts") == {"USD": 50.0, "ZAR": 50.0}
    assert [p.case_id for p in _paid(env, *codes)] == [None] * 3  # a preview links nothing
    out = _link(env, shown)
    assert out["payments"] == shown["groups"]["total"]["payments"]
    payments = _paid(env, *codes)
    assert [p.case_id for p in payments] == [first.id, second.id, second.id]
    assert _ledger(env, *payments) == sorted([(first.id, 50.0, 0.0), (second.id, 0.0, 50.0), (second.id, 50.0, 0.0)])
    assert env.db.get(CporCase, first.id).status == "approved"  # a payment never changes the status
    # A second time: the old preview is refused, a new one has nothing, and nothing counts twice.
    _refused(lambda: _link(env, shown))
    assert _link(env, _links(env))["payments"] == 0
    assert _load(env)["outcomes"] == {"created": 0, "updated": 0, "unchanged": 3}
    assert len(_ledger(env, *_paid(env, *codes))) == 3
    assert case_ledger_amounts(env.db, second.id)["paid_row_count"] == 2


def test_a_new_case_only_for_ticked_codes_that_no_case_fits(env):
    ticked, other, known = _code(env, 1), _code(env, 2), _code(env, 3)
    _case(env, known)
    for code in (ticked, other, known):
        _pay(env, code)
    if len(channels(env.tenant)) > 1:
        assert "channel" in _refused(lambda: _bulk(env, "create_case", "case", [ticked]), 400)
    done = _bulk(env, "create_case", "case", [ticked, known], case_channel=_channel(env))
    assert (done.applied, done.by[known]["ok"]) == (1, False)
    out = _load(env)
    assert (out["shell_cases_created"], out["new_cases_not_made"]) == (1, {})
    made = env.db.scalar(select(CporCase).where(CporCase.case_code == ticked))
    assert made.channel == _channel(env)
    assert made.origin == "payment_evidence" and _paid(env, ticked)[0].case_id == made.id
    assert env.db.scalar(select(CporCase.id).where(CporCase.case_code == other)) is None
    assert _paid(env, other)[0].case_id is None


def test_the_real_case_comes_later_and_the_payment_is_offered_to_move(env):
    old, new = _code(env, 1), _code(env, 2)
    _pay(env, old)
    _bulk(env, "create_case", "case", [old], case_channel=_channel(env))
    _load(env)
    shell = env.db.scalar(select(CporCase).where(CporCase.case_code == old))
    payment = _paid(env, old)[0]
    assert old not in {c["case_code"] for c in _links(env)["cases"]}
    real = _case(env, f"{old}>{new}")
    shown = _links(env)
    move = next(c for c in shown["cases"] if c["case_id"] == real.id)
    assert (move["rule"], move["payments"]) == ("move", 1)
    assert payment.case_id == shell.id
    _link(env, shown)
    assert payment.case_id == real.id and _ledger(env, payment) == [(real.id, 100.0, 0.0)]
    assert case_ledger_amounts(env.db, shell.id)["paid_row_count"] == 0


def test_a_later_historical_file_fills_the_case_made_for_payments(env, monkeypatch):
    code = _code(env, 1)
    _pay(env, code)
    _bulk(env, "create_case", "case", [code], case_channel=_channel(env))
    _load(env)
    made = env.db.scalar(select(CporCase).where(CporCase.case_code == code))
    source = env.db.scalar(
        select(SourceDefinition).join(ImportTemplate).where(ImportTemplate.slug == "cpor_historical_cases")
    )
    job = _job(env, "cpor_historical_cases", source)
    product = env.db.scalar(select(DimProduct.id).order_by(DimProduct.id).limit(1))
    env.db.add(ImportCporHistoricalStagingLine(
        import_job_id=job.id, source_key=uuid4().hex, source_row_number=1, sheet_name="Data", channel="reseller",
        case_code=code, case_name="Real", promotion_type="Sell-Through PP", lifecycle_status="settled",
        window_start=date(2026, 1, 1), window_end=date(2026, 1, 31), customer_token=env.b.name,
        distributor_token=env.d.name, sales_model_token="M", resolved_customer_id=env.b.id,
        resolved_product_id=product, resolved_distributor_id=env.d.id, estimate_qty=1, result_qty=1,
        ttl_support=500, ttl_support_usd=25, raw_source_row={},
    ))
    monkeypatch.setattr(cases_apply, "require_channel", lambda tenant, requested: requested or "reseller")
    monkeypatch.setattr(cases_apply, "configured_vat_rate_pct", lambda tenant: 0.15)
    env.db.commit()
    out = cases_apply.run_cpor_historical_apply_sync(job.id, actor="tester")
    env.db.expire_all()
    assert out["applied_cases"] == 1, out
    assert (made.origin, made.customer_id, made.status) == ("historical_import", env.b.id, "settled")
    assert _paid(env, code)[0].case_id == made.id


# --------------------------------------------------------------------------- customers, paid and owed


def _recon(e, case):
    return load_payment_recon_by_case_id(e.db, [e.db.get(CporCase, case.id)])[case.id]


def test_customers_of_one_case_add_up_and_a_stranger_is_flagged_not_blocked(env):
    stranger = _record(env, "customer", "Stranger " + env.tag)
    case = _case(env, _code(env), env.a, env.b, support=1000)
    for customer, amount, currency in (
        (env.a, 300, "ZAR"), (env.b, 200, "ZAR"), (stranger, 50, "ZAR"), (None, 7, "ZAR"), (env.a, 9, "USD"),
    ):
        _pay(
            env, _code(env), amount=amount, currency_code=currency, resolved_customer_id=customer and customer.id,
            customer_token=customer.name if customer else None,
        )
    out = _load(env)
    assert out["customer_not_on_case"] == 1 and out["without_customer"] == 1
    recon = _recon(env, case)
    rows = {r["customer_id"]: r for r in recon["customers"]}
    assert recon["paid_amount"] == 557.0 and recon["owed_amount"] == 2000.0
    for what in ("paid_amount", "owed_amount", "outstanding_amount"):
        assert round(sum(r[what] for r in recon["customers"]), 4) == recon[what]
    assert rows[env.a.id]["paid_other_currency"] == {"USD": 9.0}
    assert [rows[c]["on_case"] for c in (env.a.id, env.b.id, stranger.id)] == [True, True, False]
    token = request_my_account_ids.set(frozenset({env.a.id}))
    try:
        mine = _recon(env, case)
        assert {r["customer_id"] for r in mine["customers"]} == {env.a.id}
        assert mine["paid_amount"] == 300.0 and mine["information"] == []
        with env.make() as db:
            seen = api.list_case_payment_evidence(case.id, env.user, db)
            assert {i["customer_id"] for i in seen["items"]} == {env.a.id}
            assert build_payment_evidence_overlay(db)["row_count"] == db.scalar(
                select(func.count()).select_from(Paid).where(Paid.customer_id == env.a.id)
            )
    finally:
        request_my_account_ids.reset(token)


def test_settled_without_payment_and_open_but_paid_are_information(env):
    settled, open_ = _case(env, _code(env, 1)), _case(env, _code(env, 2), status="approved", support=100)
    _pay(env, _code(env, 2), currency_code="ZAR", amount=100)
    _load(env)
    assert [i["code"] for i in _recon(env, settled)["information"]] == ["settled_without_payment"]
    assert [i["code"] for i in _recon(env, open_)["information"]] == ["open_but_fully_paid"]
    assert env.db.get(CporCase, open_.id).status == "approved"
    assert env.db.scalar(select(func.count()).select_from(CporCaseEvent).where(CporCaseEvent.case_id == open_.id)) == 0


# --------------------------------------------------------------------------- apply and the file


HEADERS = ["Case ID", "CN No", "Case Status", "Subject", "Target Audience Name", "Amount", "Currency", "Payment Status"]


def _file(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def _validate(e, rows, job=None):
    from app.services.cpor.payment_evidence.profile_defaults import asus_pending_report_profile_dict

    roles = asus_pending_report_profile_dict()["sheet_roles_json"]
    data = _file(rows)
    if "Sheet1" not in roles:
        from openpyxl import load_workbook

        book = load_workbook(BytesIO(data))
        book.active.title = next(n for n, r in roles.items() if r == "payment_evidence")
        out = BytesIO()
        book.save(out)
        data = out.getvalue()
    job = job or e.job
    meta = pipeline.process_cpor_payment_evidence_import(e.db, e.db.get(ImportJob, job.id), data)
    assert "blocking_errors" not in meta or not meta["blocking_errors"], meta
    e.db.commit()
    e.db.expire_all()
    return meta


def _rows_of(e):
    one, two = _code(e, 1), _code(e, 2)
    return [
        [one, "CN1" + e.tag, "Closed", "a", e.a.name, 100, "USD", "Closed"],
        [one, "CN1" + e.tag, "Closed", "a", e.a.name, 100, "USD", "Closed"],  # the same row again
        [one, "CN1" + e.tag, "Closed", "b", e.a.name, 40, "USD", "Closed"],  # one credit note, another amount
        [two, "CN2" + e.tag, "Closed", "c", "Unknown " + e.tag, 30, "ZAR", "Closed"],
        [None, "CN3" + e.tag, "Closed", "d", e.a.name, 5, "ZAR", "Closed"],
        [two, "CN4" + e.tag, "Closed", "e", "Leave Out " + e.tag, 11, "ZAR", "Closed"],
    ]


def test_every_row_of_the_file_is_accounted_for_and_a_second_time_changes_nothing(env):
    _case(env, _code(env, 1))
    _validate(env, _rows_of(env))
    _bulk(env, "ignore", "customer", ["Leave Out " + env.tag])
    out = _load(env)
    account = out["file_account"]
    assert {g: account[g]["rows"] for g in account} == {
        "with_case": 2, "new_case": 0, "without_case": 1, "ignored": 1, "no_case_id": 1, "repeated": 1, "file": 6,
    }
    assert account["file"]["amounts"] == {"USD": 240.0, "ZAR": 46.0}
    summed = Counter()
    for group in account:
        if group != "file":
            summed.update(account[group]["amounts"])
    assert dict(summed) == account["file"]["amounts"]
    assert sum(float(p.amount) for p in _paid(env, _code(env, 1))) == 140.0
    again = _load(env)
    assert again["outcomes"] == {"created": 0, "updated": 0, "unchanged": 3} and again["ledger_payments_written"] == 0
    assert again["file_account"] == account


def test_ignore_then_import_the_same_file_again(env):
    leave, name = "Leave Out " + env.tag, "Unknown " + env.tag
    _validate(env, _rows_of(env))
    _bulk(env, "ignore", "customer", [leave])
    _bulk(env, "map_customer", "customer", [name], customer_id=env.b.id)
    second = _job(env)
    _validate(env, _rows_of(env), second)
    shown = _summary(env, second)
    assert [n["token"] for n in shown["ignored"]["names"]] == [leave]
    assert name not in {c["token"] for c in shown["candidate_snapshot"]["customer"]}
    # The match of the first import can still be taken back here.
    assert name in {m["token"] for m in api.payment_matched_names(second.id, env.user)["names"]}
    assert _load(env, second)["file_account"]["ignored"]["rows"] == 1


def test_apply_runs_in_the_background_and_a_second_click_does_not_start_another(env, monkeypatch):
    _pay(env)
    started = []
    monkeypatch.setattr(
        shared, "dispatch_cpor_apply", lambda job_id, **how: started.append(how["task_name"]) or (True, "task-1")
    )
    body = shared.ApplyBody(confirm=True, revision=_summary(env)["revision"])
    assert api.apply_job(env.job.id, body, env.user)["async"] is True
    detail = _refused(lambda: api.apply_job(env.job.id, body, env.user))
    assert detail["error"] == "apply_already_running" and started == ["imports.cpor_payment_apply"]
    # While it runs, a save waits its turn.
    _refused(lambda: _bulk(env, "map_customer", "customer", ["x"], customer_id=env.a.id))
    seen = []
    pipeline.run_cpor_payment_apply_job(env.job.id, on_progress=lambda *step: seen.append(step))
    assert seen[-1][0] == "loaded"
    env.db.expire_all()
    assert env.db.get(ImportJob, env.job.id).stage == "loaded"


def test_an_applied_link_survives_a_file_that_cannot_match_it(env):
    code = _code(env, 1)
    _pay(env, code)
    _load(env)
    case = _case(env, code)
    _link(env, _links(env))
    row = env.db.scalar(select(Staged).where(Staged.external_case_code == code))
    row.linked_case_id = None
    row.flags_json = {"steward_unmatched": {"case": {"target_id": case.id}}}
    _load(env)
    assert _paid(env, code)[0].case_id == case.id


def test_a_long_list_is_read_by_page_and_searched_whole(env):
    tag = env.tag
    env.db.add_all([
        Staged(
            import_job_id=env.job.id, source_key=f"t:{uuid4().hex}", source_row_number=i, sheet_name="Detail",
            external_case_code=f"L{tag}{i:04d}", customer_token=f"Shop {i % 3} {tag}", amount=1, currency_code="USD",
            payment_status="closed", raw_source_row={},
        )
        for i in range(501)
    ])
    env.db.flush()
    shown = _summary(env)
    assert sorted(shown["candidate_snapshot"]) == ["customer", "distributor"]
    assert shown["unresolved_counts"]["case"] == 501

    def page(entity, **over):
        out = api.candidates(env.job.id, entity, user=env.user, **over)
        return out["total"], [r["token"] for r in out["items"]]

    total, first = page("case", limit=50)
    assert (total, len(first)) == (501, 50)
    last = f"L{tag}0500"
    assert page("case", q=last.lower(), limit=50) == (1, [last])
    assert page("case", q="Shop 1 ", limit=5)[0] == 167, "the customer of the payment is searched too"
    assert page("customer", q=f"shop 2 {tag}".lower()) == (1, [f"Shop 2 {tag}"])
    assert page("case", q="no such name") == (0, [])


# --------------------------------------------------------------------------- speed


def test_hundred_names_and_a_large_file_stay_fast(env):
    names = [f"Fast {i} {env.tag}" for i in range(100)]
    env.db.add_all([
        Staged(
            import_job_id=env.job.id, source_key=f"t:{uuid4().hex}", source_row_number=i, sheet_name="Detail",
            external_case_code=f"C{env.tag}{i:05d}", customer_token=names[i % 100], amount=1, currency_code="USD",
            payment_status="closed", raw_source_row={},
        )
        for i in range(3000)
    ])
    env.db.flush()
    took = {}

    def timed(what, call):
        start = time.perf_counter()
        out = call()
        took[what] = round(time.perf_counter() - start, 2)
        return out

    timed("refresh", lambda: _summary(env))
    timed("one name", lambda: _bulk(env, "map_customer", "customer", names[:1], customer_id=env.a.id))
    out = timed("100 names", lambda: _bulk(env, "create_provisional_customer", "customer", names[1:]))
    assert out.applied == 99
    key = api.payment_matched_names(env.job.id, env.user)["names"][-1]["key"]
    timed("undo", lambda: api.payment_undo(env.job.id, api.UndoMatchesBody(keys=[key]), env.user))
    timed("apply 3000", lambda: _load(env))
    print("seconds:", took)
    assert took["one name"] < 2 and took["undo"] < 2 and took["100 names"] < 10 and took["refresh"] < 8

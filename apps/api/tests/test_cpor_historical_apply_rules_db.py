"""BACKLOG-307: a historical CPOR apply is correct, keeps a person's decisions, can be traced back,
and gives the same result twice. cip_test only; every test but the double click rolls back.

Only public entry points are used at import time, so the same file runs against the older code.
"""

from __future__ import annotations

import threading
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.api.v1.endpoints import cpor_cases as cases_api
from app.api.v1.endpoints import cpor_historical_import as api
from app.db.session_sync import SessionLocal
from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine
from app.models.cpor_historical import ImportCporHistoricalStagingLine as Staged
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.cpor.historical_import import apply_sync, pipeline
from app.services.cpor.historical_import.job_view import current_revision
from app.services.cpor.historical_import.token_surrogate import get_or_create_token_surrogate
from app.services.cpor.historical_import.validate import validate_parsed_rows
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

D = date
TOTALS = ("estimate_qty", "result_qty", "ttl_support", "ttl_support_usd", "ttl_result", "ttl_result_usd")


def _source(db):
    if db.scalar(text("select current_database()")) != "cip_test":
        pytest.skip("cip_test only")
    source = db.scalar(
        select(SourceDefinition).join(ImportTemplate).where(ImportTemplate.slug == "cpor_historical_cases")
    )
    if source is None:
        pytest.skip("Missing CPOR source")
    return source


def _new_job(db, source):
    job = ImportJob(
        source_id=source.id,
        tenant_id=source.tenant_id,
        template_slug="cpor_historical_cases",
        stage="validated",
        status="completed",
        file_name="rules-test.xlsx",
    )
    db.add(job)
    db.flush()
    return job


@pytest.fixture
def env(monkeypatch):
    with SessionLocal() as probe:
        _source(probe)
        connection = probe.connection()

        def session():
            return Session(bind=connection, join_transaction_mode="create_savepoint")

        db = session()
        source = _source(db)
        monkeypatch.setattr(apply_sync, "SessionLocal", session)
        monkeypatch.setattr(apply_sync, "require_channel", lambda tenant, requested: requested or "reseller")
        monkeypatch.setattr(apply_sync, "configured_vat_rate_pct", lambda tenant: 0.15)
        monkeypatch.setattr(apply_sync, "require_tenant_currency_code", lambda tenant: "ZAR")
        e = SimpleNamespace(
            db=db,
            source=source,
            job=_new_job(db, source),
            code="T307-" + uuid4().hex[:12],
            customers=list(db.scalars(select(DimCustomer.id).order_by(DimCustomer.id).limit(2))),
            products=list(db.scalars(select(DimProduct.id).order_by(DimProduct.id).limit(3))),
            distributor=db.scalar(select(DimDistributor.id).order_by(DimDistributor.id).limit(1)),
            session=session,
        )
        if len(e.customers) < 2 or len(e.products) < 3 or e.distributor is None:
            pytest.skip("cip_test has too few masters")
        yield e
        db.close()
        probe.rollback()


def _row(env, n, **over):
    values = {
        "import_job_id": env.job.id,
        "source_key": uuid4().hex,
        "source_row_number": n,
        "sheet_name": "Data",
        "channel": "reseller",
        "case_code": env.code,
        "case_name": "Case",
        "promotion_type": "Sell-Through PP",
        "lifecycle_status": "settled",
        "window_start": D(2025, 1, 6),
        "window_end": D(2025, 2, 2),
        "pod_quarter": "2025Q1",
        "customer_token": "Customer",
        "distributor_token": "Distributor",
        "sales_model_token": "MODEL",
        "resolved_customer_id": env.customers[0],
        "resolved_product_id": env.products[0],
        "resolved_distributor_id": env.distributor,
        "srp": 1000,
        "vat_rate": 0.15,
        "dealer_margin_pct": 0.1,
        "cost_basis": 900,
        "dealer_price": 800,
        "support_unit": 100,
        "support_usd": 5,
        "roe_snapshot": 20,
        "estimate_qty": 10,
        "result_qty": 8,
        "ttl_support": 1000,
        "ttl_support_usd": 50,
        "ttl_result": 800,
        "ttl_result_usd": 40,
        "raw_source_row": {"row": n},
        **over,
    }
    row = Staged(**values)
    env.db.add(row)
    env.db.flush()
    return row


def _apply(env):
    env.db.commit()
    result = apply_sync.run_cpor_historical_apply_sync(env.job.id, actor="tester")
    env.db.expire_all()
    return result


def _case(env):
    return env.db.scalar(select(CporCase).where(CporCase.case_code == env.code))


def _lines(env):
    return list(
        env.db.scalars(
            select(CporCaseLine).join(CporCase).where(CporCase.case_code == env.code).order_by(CporCaseLine.id)
        )
    )


def _events(env, kind="historical_import"):
    return list(
        env.db.scalars(
            select(CporCaseEvent)
            .join(CporCase)
            .where(CporCase.case_code == env.code, CporCaseEvent.event_type == kind)
            .order_by(CporCaseEvent.id)
        )
    )


def _held(result, env):
    return result["blocked_detail"].get(env.code)


# 1 ---------------------------------------------------------------------------


def test_rows_are_read_in_workbook_order(env):
    _row(env, 9, case_name="Later row", resolved_product_id=env.products[1])
    _row(env, 2, case_name="First row")
    assert _apply(env)["applied_cases"] == 1
    assert _case(env).case_name == "First row"


# 2 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["settled", "ended"], "ended"),
        (["cancelled", "settled"], "settled"),
        (["cancelled", "cancelled"], "cancelled"),
        (["settled", "settled"], "settled"),
    ],
)
def test_status_uses_every_row(env, statuses, expected):
    for n, status in enumerate(statuses):
        _row(env, n + 1, lifecycle_status=status, resolved_product_id=env.products[n])
    result = _apply(env)
    assert _case(env).status == expected
    assert (env.code in result["review"]) == (len(set(statuses)) > 1)


def test_status_also_uses_the_rows_that_are_not_loaded(env):
    _row(env, 1)
    _row(env, 2, lifecycle_status="draft", skip_apply=True, resolved_product_id=env.products[1])
    _apply(env)
    assert _case(env).status == "draft"
    assert len(_lines(env)) == 1


# 3 ---------------------------------------------------------------------------


def test_different_rates_are_never_picked(env):
    _row(env, 1, roe_snapshot=20)
    second = _row(env, 2, roe_snapshot=18, resolved_product_id=env.products[1])
    result = _apply(env)
    assert _case(env).roe_snapshot is None
    assert [line.source_snapshot_json["file_rate"] for line in _lines(env)] == [20, 18]
    assert "exchange rates" in " ".join(result["review"][env.code])

    # An empty case rate is safe: a recompute uses the rate of the line's own row.
    from app.services.cpor.recompute import recompute_case_line

    line = _lines(env)[1]
    recompute_case_line(env.db, line, case=_case(env))
    assert float(line.ttl_support_usd) == pytest.approx(float(line.ttl_support) / 18, abs=0.01)
    env.db.rollback()

    second.roe_snapshot = 20
    _apply(env)
    assert float(_case(env).roe_snapshot) == 20
    second.roe_snapshot = 18
    _apply(env)
    assert float(_case(env).roe_snapshot) == 20  # kept, not picked


# 4 ---------------------------------------------------------------------------


@pytest.mark.parametrize("actor", ["1", None])
def test_a_persons_status_wins_every_time(env, actor):
    _row(env, 1)
    _apply(env)
    case = _case(env)
    case.status = "cancelled"
    env.db.add(
        CporCaseEvent(
            case_id=case.id, event_type="transition_cancel", actor=actor, payload_json={"to": "cancelled"}
        )
    )
    for _ in range(3):  # the import's own event must not end the person's decision
        _apply(env)
        assert _case(env).status == "cancelled"
    event = _events(env)[-1]
    assert event.payload_json["status"]["file"] == "settled"
    assert event.payload_json["status"]["kept"] is True
    assert len(_events(env)) == 2


def test_automatic_closing_is_not_a_persons_decision(env):
    _row(env, 1)
    _apply(env)
    case = _case(env)
    case.status = "ended"
    env.db.add(
        CporCaseEvent(
            case_id=case.id,
            event_type="transition_end",
            actor="system:close_for_review",
            payload_json={"trigger": "window_ended"},
        )
    )
    _apply(env)
    assert _case(env).status == "settled"


def test_a_case_a_person_edited_is_held(env):
    _row(env, 1)
    _apply(env)
    case = _case(env)
    line = _lines(env)[0]
    line.estimate_qty = 77
    env.db.add(CporCaseEvent(case_id=case.id, event_type="line_patched", actor="1", payload_json={}))
    result = _apply(env)
    assert _held(result, env) == ["edited_in_cip"]
    assert float(_lines(env)[0].estimate_qty) == 77


# 5 ---------------------------------------------------------------------------


def test_each_line_has_its_own_dates_and_old_lines_move(env):
    first = _row(env, 1, window_end=D(2025, 1, 12))
    second = _row(env, 2, window_start=D(2025, 3, 3), window_end=D(2025, 3, 9), resolved_product_id=env.products[1])
    wide = (D(2025, 1, 6), D(2025, 3, 9))
    case = CporCase(
        case_code=env.code, customer_id=env.customers[0], promotion_type="Sell-Through PP", status="settled",
        window_start=wide[0], window_end=wide[1], currency_code="ZAR", channel="reseller",
        origin="historical_import",
    )
    env.db.add(case)
    env.db.flush()
    old = []
    for row in (first, second):  # how the earlier code stored them: case-wide dates
        line = CporCaseLine(
            case_id=case.id, product_id=row.resolved_product_id, distributor_id=env.distributor,
            pod_quarter="2025Q1", window_start=wide[0], window_end=wide[1], srp=1000, vat_rate=0.15,
            dealer_margin_pct=0.1, estimate_qty=10, source_snapshot_json={"staging_source_key": row.source_key},
        )
        env.db.add(line)
        env.db.flush()
        old.append(line.id)
    _apply(env)
    assert [(x.id, x.window_start, x.window_end) for x in _lines(env)] == [
        (old[0], D(2025, 1, 6), D(2025, 1, 12)),
        (old[1], D(2025, 3, 3), D(2025, 3, 9)),
    ]
    assert (_case(env).window_start, _case(env).window_end) == wide


def test_same_product_in_two_periods_is_two_lines(env):
    _row(env, 1, window_end=D(2025, 1, 12), srp=1000)
    _row(env, 2, window_start=D(2025, 1, 13), window_end=D(2025, 1, 19), srp=900)
    assert _apply(env)["applied_cases"] == 1
    assert [float(x.srp) for x in _lines(env)] == [1000, 900]


def test_two_lines_can_swap_dates(env):
    a = _row(env, 1, window_end=D(2025, 1, 12))
    b = _row(env, 2, window_start=D(2025, 1, 13), window_end=D(2025, 1, 19), estimate_qty=3)
    _apply(env)
    ids = [x.id for x in _lines(env)]
    a.window_start, a.window_end, b.window_start, b.window_end = b.window_start, b.window_end, a.window_start, a.window_end
    result = _apply(env)
    assert _held(result, env) is None
    assert sorted(x.id for x in _lines(env)) == sorted(ids)
    assert {x.window_start: float(x.estimate_qty) for x in _lines(env)} == {D(2025, 1, 13): 10, D(2025, 1, 6): 3}


def test_a_row_mapped_to_another_product_moves_its_line(env):
    a = _row(env, 1)
    b = _row(env, 2, resolved_product_id=env.products[1], estimate_qty=3)
    _apply(env)
    ids = [x.id for x in _lines(env)]
    a.resolved_product_id, b.resolved_product_id = env.products[1], env.products[0]  # corrected, swapped
    _apply(env)
    a.resolved_product_id = env.products[2]
    result = _apply(env)
    assert _held(result, env) is None
    assert [x.id for x in _lines(env)] == ids
    assert {x.product_id: float(x.estimate_qty) for x in _lines(env)} == {env.products[2]: 10, env.products[0]: 3}


def _parsed(n, **over):
    return {
        "source_row_number": n, "sheet_name": "Data", "channel": "reseller", "case_code": "C1",
        "sales_model_token": "M", "distributor_token": "D", "customer_token": "C", "pod_quarter": "2025Q1",
        "window_start": D(2025, 1, 6), "window_end": D(2025, 1, 12), "srp": 1000, "skip_apply": False, **over,
    }


def _has_duplicate(rows):
    return "duplicate_line_grain" in validate_parsed_rows(rows)["case_blockers"].get("C1", [])


def test_validate_duplicate_check_uses_the_start_date():
    later = {"window_start": D(2025, 1, 13), "window_end": D(2025, 1, 19)}
    assert not _has_duplicate([_parsed(1), _parsed(2, srp=900, **later)])
    assert _has_duplicate([_parsed(1), _parsed(2, srp=900)])
    assert not _has_duplicate([_parsed(1), _parsed(2, srp=900, skip_apply=True)])


# 6 ---------------------------------------------------------------------------


@pytest.mark.parametrize("empty", ["pod_quarter", "resolved_distributor_id"])
def test_empty_pod_or_distributor_is_not_added_again(env, empty):
    extra = {"distributor_token": None} if empty == "resolved_distributor_id" else {}
    _row(env, 1, **{empty: None}, **extra)
    for _ in range(3):
        _apply(env)
        assert len(_lines(env)) == 1


def test_surplus_copies_stay_and_are_reported(env):
    row = _row(env, 1, pod_quarter=None)
    _apply(env)
    first = _lines(env)[0]
    for _ in range(2):
        env.db.add(
            CporCaseLine(
                case_id=first.case_id, product_id=first.product_id, distributor_id=first.distributor_id,
                window_start=first.window_start, window_end=first.window_end, srp=1000, vat_rate=0.15,
                dealer_margin_pct=0.1, estimate_qty=10, source_snapshot_json={"staging_source_key": row.source_key},
            )
        )
    row.estimate_qty = 11
    result = _apply(env)
    lines = _lines(env)
    assert [float(x.estimate_qty) for x in lines] == [11, 10, 10]
    assert result["lines_not_in_file"][env.code] == [x.id for x in lines[1:]]
    assert "2 stored line(s) are not in this file" in result["review"][env.code][-1]
    assert _apply(env)["outcomes"]["unchanged"] == 1


# 7 ---------------------------------------------------------------------------


def test_missing_srp_and_margin_are_not_zero(env):
    from app.services.cpor.case_margin import build_case_margin
    from app.services.cpor.promo_plan_builder import _spec_from_seed_line
    from app.services.cpor.recompute import recompute_case_line

    _row(env, 1, srp=None, dealer_margin_pct=None)
    _apply(env)
    line = _lines(env)[0]
    shown = cases_api._line_json(line)
    assert (shown["srp"], shown["dealer_margin_pct"]) == (None, None)
    assert shown["not_in_file"] == ["dealer_margin_pct", "srp"]
    assert _spec_from_seed_line(line)["srp"] is None
    margin = build_case_margin(env.db, _case(env))
    assert margin["lines_included"] == 0 and "srp_not_in_file" in margin["lines"][0]["flags"]
    recompute_case_line(env.db, line, case=_case(env))
    assert (float(line.support_unit), float(line.ttl_support)) == (100, 1000)


def test_a_real_zero_margin_stays_zero(env):
    _row(env, 1, dealer_margin_pct=0)
    _apply(env)
    assert cases_api._line_json(_lines(env)[0])["dealer_margin_pct"] == 0


def test_a_person_can_fill_a_missing_srp(env):
    from app.services.cpor.line_file_values import line_margin, line_srp, mark_given

    _row(env, 1, srp=None, dealer_margin_pct=None)
    _apply(env)
    line = _lines(env)[0]
    line.srp = 1200
    mark_given(line, {"srp"})
    env.db.commit()
    line = _lines(env)[0]
    assert (line_srp(line), line_margin(line)) == (1200, None)


# 8 ---------------------------------------------------------------------------


def test_the_event_can_put_the_case_back(env):
    row = _row(env, 1)
    _apply(env)
    case, line = _case(env), _lines(env)[0]
    line_fields = [c.key for c in CporCaseLine.__table__.columns if c.key not in ("created_at", "updated_at")]
    case_fields = ("case_name", "status", "roe_snapshot", "window_start", "window_end", "customer_id")

    def plain(obj, names):
        return {n: str(getattr(obj, n)) for n in names}

    before = plain(case, case_fields), plain(line, line_fields)
    row.srp, row.roe_snapshot, row.lifecycle_status = 950, 19, "ended"
    row.window_end, row.case_name, row.estimate_qty = D(2025, 2, 9), "Renamed", 12
    _apply(env)
    assert (plain(_case(env), case_fields), plain(_lines(env)[0], line_fields)) != before

    saved = _events(env)[-1].payload_json["before"]

    def put_back(obj, values):
        for name, value in values.items():
            if name.startswith("window_"):
                value = date.fromisoformat(value)
            setattr(obj, name, value)

    put_back(_case(env), saved["case"])
    put_back(_lines(env)[0], {k: v for k, v in saved["lines"][0].items() if k != "id"})
    env.db.commit()
    env.db.expire_all()
    assert (plain(_case(env), case_fields), plain(_lines(env)[0], line_fields)) == before


def test_second_apply_changes_nothing(env):
    _row(env, 1, srp=None, pod_quarter=None)
    _row(env, 2, lifecycle_status="ended", roe_snapshot=18, resolved_product_id=env.products[1])
    first = _apply(env)
    stamps = [x.updated_at for x in _lines(env)]
    second = _apply(env)
    assert first["outcomes"]["created"] == 1
    assert second["outcomes"] == {"created": 0, "updated": 0, "source_record_only": 0, "unchanged": 1}
    assert len(_events(env)) == 1
    assert [x.updated_at for x in _lines(env)] == stamps


# 9 ---------------------------------------------------------------------------


def _validate(env, monkeypatch, job, rows):
    parsed = {"ok": True, "rows": [dict(r) for r in rows], "validation": {}}
    monkeypatch.setattr(pipeline, "parse_and_validate_historical_workbook", lambda *a, **kw: parsed)
    assert pipeline.process_cpor_historical_import(env.db, job, b"x")["ok"]
    env.db.commit()


def _choices(env, key):
    env.db.expire_all()
    row = env.db.scalar(select(Staged).where(Staged.source_key == key))
    return row.resolved_customer_id, row.resolved_distributor_id, row.resolved_product_id


def test_validate_again_keeps_what_a_person_chose(env, monkeypatch):
    names = {k: f"{k} {uuid4().hex}" for k in ("customer", "distributor", "product")}
    parsed = {
        "source_key": uuid4().hex, "source_row_number": 2, "sheet_name": "Data", "channel": "reseller",
        "case_code": env.code, "customer_token": names["customer"], "distributor_token": names["distributor"],
        "sales_model_token": names["product"], "window_start": D(2025, 1, 6), "window_end": D(2025, 1, 12),
    }
    key = parsed["source_key"]
    _validate(env, monkeypatch, env.job, [parsed])
    assert _choices(env, key) == (None, None, None)
    chosen = (env.customers[0], env.distributor, env.products[0])
    row = env.db.scalar(select(Staged).where(Staged.source_key == key))
    row.resolved_customer_id, row.resolved_distributor_id, row.resolved_product_id = chosen
    for entity, token in names.items():
        get_or_create_token_surrogate(env.db, job_id=env.job.id, entity=entity, token=token)
    env.db.commit()

    _validate(env, monkeypatch, env.job, [parsed])
    assert _choices(env, key) == chosen

    # A new job with the same rows, twice, so the choice is also known to the new job.
    other = _new_job(env.db, env.source)
    _validate(env, monkeypatch, other, [parsed])
    _validate(env, monkeypatch, other, [parsed])
    assert _choices(env, key) == chosen
    assert other.staged_metadata["cpor_carried_from_jobs"] == [env.job.id]

    # The file now gives another customer name: only that one goes back to review.
    renamed = {**parsed, "customer_token": f"other {uuid4().hex}"}
    _validate(env, monkeypatch, other, [renamed])
    assert _choices(env, key) == (None, *chosen[1:])


# 10 --------------------------------------------------------------------------


def test_two_apply_requests_at_once_start_one_apply(monkeypatch):
    with SessionLocal() as db:
        job_id = _new_job(db, _source(db)).id
        db.commit()
        body = api.ApplyBody(confirm=True, revision=current_revision(db, job_id))
    started = []
    monkeypatch.setattr(api, "_dispatch_cpor_historical_apply", lambda j: (started.append(j) or True, None))
    gate = threading.Barrier(2)
    answers = []

    def click():
        gate.wait()
        try:
            api.historical_apply(job_id, body, {"id": 1, "email": "t@example.invalid"})
            answers.append("started")
        except HTTPException as exc:
            answers.append(exc)

    try:
        threads = [threading.Thread(target=click) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert started == [job_id]
        refused = [a for a in answers if a != "started"]
        assert len(refused) == 1 and refused[0].status_code == 409
        assert refused[0].detail["error"] == "apply_already_running"
        assert "already being applied" in refused[0].detail["message"]
    finally:
        with SessionLocal() as db:
            db.delete(db.get(ImportJob, job_id))
            db.commit()


def test_the_worker_also_refuses_a_second_run(env):
    _row(env, 1)
    env.db.commit()
    with SessionLocal() as other:
        other.execute(text("select pg_advisory_xact_lock(1307001, :j)"), {"j": env.job.id})
        result = apply_sync.run_cpor_historical_apply_sync(env.job.id)
        other.rollback()
    assert result["outcome"] == "already_running"
    assert _case(env) is None


# 11 --------------------------------------------------------------------------


def test_stock_split_rows_become_one_line(env):
    rows = [
        _row(env, 1, flags_json={"flags": ["duplicate_line_grain"]}),
        _row(env, 2, estimate_qty=5, result_qty=None, ttl_support=500, ttl_support_usd=25, ttl_result=None,
             ttl_result_usd=None, flags_json={"flags": ["duplicate_line_grain"]}),
    ]
    result = _apply(env)
    (line,) = _lines(env)
    for name in TOTALS:
        assert float(getattr(line, name)) == sum(float(getattr(r, name) or 0) for r in rows), name
    assert [r["raw"] for r in line.source_snapshot_json["source_rows"]] == [{"row": 1}, {"row": 2}]
    assert result["totals"]["file"] == result["totals"]["loaded"]


@pytest.mark.parametrize(
    ("field", "value", "label"),
    [
        ("srp", 900, "SRP 1000 / 900"),
        ("dealer_margin_pct", 0.2, "dealer margin 0.1 / 0.2"),
        ("cost_basis", 850, "cost 900 / 850"),
        ("support_unit", 90, "support per unit 100 / 90"),
        ("window_end", D(2025, 2, 9), "end date 2025-02-02 / 2025-02-09"),
        ("srp", None, "SRP 1000 / blank"),
    ],
)
def test_rows_that_differ_in_price_are_held_with_the_difference(env, field, value, label):
    _row(env, 1)
    _row(env, 2, **{field: value})
    result = _apply(env)
    assert _held(result, env) == ["duplicate_line_grain"]
    assert label in result["held_notes"][env.code][0].replace(",", "")
    assert _case(env) is None


# 12 --------------------------------------------------------------------------


def test_a_case_with_two_customers_is_held_with_a_reason(env):
    _row(env, 1, customer_token="First Shop")
    _row(env, 2, customer_token="Second Shop", resolved_customer_id=env.customers[1],
         resolved_product_id=env.products[1])
    result = _apply(env)
    assert _held(result, env) == ["multiple_customers"]
    note = result["held_notes"][env.code][0]
    assert "more than one customer (First Shop, Second Shop)" in note and "not split" in note
    assert _case(env) is None

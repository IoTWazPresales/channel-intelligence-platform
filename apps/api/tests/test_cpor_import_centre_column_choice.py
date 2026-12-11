"""CPOR historical cases and payment evidence as Import Centre types (Warren 11 Dec 2026).

Column-mapping step: headers read with each parser's own rules, a job-level header -> field choice
that the existing parsers then read, the rules that stop a bad choice, and the template listing that
shows both CPOR types to planners.
"""

from __future__ import annotations

import io
import uuid
from contextlib import contextmanager

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select

from app.core.security import Role, get_current_user
from app.db.session_sync import SessionLocal
from app.main import app
from app.models.ingestion import ImportJob, RawFileMetadata, SourceDefinition
from app.services.cpor.historical_import import asus_default_profile_dict, parse_historical_workbook
from app.services.cpor.historical_import.parser import read_historical_headers
from app.services.cpor.historical_import.profile_defaults import normalize_header as hist_normalize
from app.services.cpor.import_column_choice import (
    COLUMN_CHOICE_KEY,
    column_choice_editable,
    column_choice_errors,
    draft_from_profile,
    profile_with_column_choice,
    required_fields,
)
from app.services.cpor.payment_evidence.parser import parse_payment_workbook, read_payment_headers
from app.services.cpor.payment_evidence.profile_defaults import asus_pending_report_profile_dict
from app.services.seed_demo import _seed_import_core
from app.storage.local import get_storage_backend


@contextmanager
def _client_as(role_box: dict[str, Role]):
    """TestClient signed in as ``role_box['role']`` (switch roles by changing the box)."""

    def override_user() -> dict:
        role = role_box["role"]
        return {"id": f"cpor-ic-{role.value}", "role": role, "email": None, "tenant_id": "default", "display_name": None}

    app.dependency_overrides[get_current_user] = override_user
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def _historical_workbook(case_header: str = "Case ID") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Disti Sell out"
    ws.append(["banner"])
    ws.append(
        [case_header, "Case Name", "Status", "Start From", "End on", "Distributor", "Dealer/Retailer",
         "Sales Model Name", "Estimate Qty", "Result"]
    )
    ws.append(["C23TEST01", "Test case", "Approved", 44927, 44957, "Mustek", "Computer Mania", "M1502QA", 10, 4])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _payment_workbook(case_header: str = "Case ID") -> bytes:
    profile = asus_pending_report_profile_dict()
    sheet = next(n for n, r in profile["sheet_roles_json"].items() if r == "payment_evidence")
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for _ in range(int(profile["header_row_index"]) - 1):
        ws.append(["title row"])
    ws.append([case_header, "Amount", "Payment Status", "Currency"])
    ws.append(["C25PAY01", 100.5, "Paid", "USD"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_historical_headers_follow_parser_sheet_rules():
    sheets = read_historical_headers(_historical_workbook(), profile=asus_default_profile_dict())
    assert [s["sheet"] for s in sheets] == ["Disti Sell out"]
    assert "Case ID" in sheets[0]["headers"]
    assert sheets[0]["samples"]["Case ID"] == ["C23TEST01"]


def test_historical_choice_lets_parser_read_a_renamed_column():
    data = _historical_workbook(case_header="Promo Ref")
    profile = asus_default_profile_dict()
    blocked = parse_historical_workbook(data, profile=profile)
    assert any(e["code"] == "missing_case_code_column" for e in blocked["blocking_errors"])

    headers = read_historical_headers(data, profile=profile)[0]["headers"]
    draft = draft_from_profile(headers, profile["column_map_json"], hist_normalize)
    assert "Promo Ref" not in draft
    draft["Promo Ref"] = "case_code"
    parsed = parse_historical_workbook(data, profile=profile_with_column_choice(profile, draft))
    assert not parsed["blocking_errors"]
    assert [r["case_code"] for r in parsed["rows"]] == ["C23TEST01"]


def test_payment_choice_lets_parser_read_a_renamed_column():
    data = _payment_workbook(case_header="Promo Ref")
    profile = asus_pending_report_profile_dict()
    assert parse_payment_workbook(data, profile=profile)["ok"] is False
    sheets = read_payment_headers(data, profile=profile)
    assert sheets and "Promo Ref" in sheets[0]["headers"]
    choice = {"Promo Ref": "external_case_code", "Amount": "amount", "Currency": "currency_code"}
    parsed = parse_payment_workbook(data, profile=profile_with_column_choice(profile, choice))
    assert parsed["ok"] is True, parsed.get("blocking_errors")
    assert parsed["rows"][0]["external_case_code"] == "C25PAY01"


def test_choice_errors_name_missing_required_and_duplicates():
    headers = ["A", "B"]
    fields = ["case_code", "customer_token", "sales_model_token"]
    required = required_fields("cpor_historical_cases")
    assert set(required) == {"case_code", "customer_token", "sales_model_token"}
    errs = column_choice_errors(
        {"A": "case_code", "B": "case_code"}, headers=headers, fields=fields, required=required
    )
    codes = {e["code"] for e in errs}
    # Two headers for one field are alternatives (per sheet the first present is read), not an error.
    assert "field_mapped_twice" not in codes
    assert "missing_customer_token" in codes and "missing_sales_model_token" in codes
    assert required_fields("cpor_payment_evidence") == ["external_case_code"]


def test_choice_editable_only_before_staging():
    job = ImportJob(stage="uploaded", status="pending")
    assert column_choice_editable(job)
    assert column_choice_editable(ImportJob(stage="failed", status="failed"))
    assert not column_choice_editable(ImportJob(stage="validated", status="completed"))
    assert not column_choice_editable(ImportJob(stage="loaded", status="completed"))


def test_planner_lists_both_cpor_types_and_their_sources():
    with SessionLocal() as db:
        _seed_import_core(db)
        db.commit()
    with _client_as({"role": Role.PLANNER}) as client:
        r = client.get("/api/v1/imports/templates")
        assert r.status_code == 200
        by_slug = {t["slug"]: t for t in r.json()}
        for slug in ("cpor_historical_cases", "cpor_payment_evidence"):
            assert slug in by_slug
            assert by_slug[slug]["hidden"] is False and by_slug[slug]["admin_only"] is False
            src = client.get("/api/v1/imports/sources", params={"template_slug": slug})
            assert src.status_code == 200 and src.json(), slug
        # Other hidden / admin-only templates stay hidden from a planner.
        assert "cpor_claim_evidence" not in by_slug


def _job_with_file(slug: str, data: bytes) -> int:
    with SessionLocal() as db:
        _seed_import_core(db)
        src = db.query(SourceDefinition).filter(SourceDefinition.code == f"{slug}_default").one()
        job = ImportJob(
            source_id=src.id,
            template_slug=slug,
            import_mode="validate",
            status="pending",
            stage="uploaded",
            file_name="t.xlsx",
            tenant_id="default",
        )
        db.add(job)
        db.flush()
        key = f"imports/test-{uuid.uuid4().hex}/t.xlsx"
        get_storage_backend().save(key, data, None)
        db.add(RawFileMetadata(job_id=job.id, storage_key=key, byte_size=len(data), checksum=None))
        db.commit()
        return int(job.id)


def _drop_job(job_id: int) -> None:
    with SessionLocal() as db:
        db.query(RawFileMetadata).filter(RawFileMetadata.job_id == job_id).delete()
        db.query(ImportJob).filter(ImportJob.id == job_id).delete()
        db.commit()


def test_mapping_routes_save_choice_until_validate():
    job_id = _job_with_file("cpor_payment_evidence", _payment_workbook(case_header="Promo Ref"))
    base = f"/api/v1/cpor/payment-evidence/jobs/{job_id}"
    role = {"role": Role.PLANNER}
    try:
        with _client_as(role) as client:
            st = client.get(f"{base}/mapping-state")
            assert st.status_code == 200, st.text
            body = st.json()
            assert body["editable"] is True and body["saved"] is False
            assert "Promo Ref" in body["file_headers"]
            assert any(e["code"] == "missing_external_case_code" for e in body["blocking_errors"])

            bad = client.put(f"{base}/field-mapping", json={"mapping": {"Amount": "amount"}})
            assert bad.status_code == 400

            role["role"] = Role.VIEWER
            denied = client.put(f"{base}/field-mapping", json={"mapping": {"Promo Ref": "external_case_code"}})
            assert denied.status_code == 403
            role["role"] = Role.PLANNER

            ok = client.put(
                f"{base}/field-mapping", json={"mapping": {"Promo Ref": "external_case_code", "Amount": "amount"}}
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["saved"] is True and ok.json()["blocking_errors"] == []
            with SessionLocal() as db:
                job = db.get(ImportJob, job_id)
                assert job.staged_metadata[COLUMN_CHOICE_KEY] == {
                    "Promo Ref": "external_case_code",
                    "Amount": "amount",
                }
                job.stage, job.status = "validated", "needs_review"
                db.commit()
            locked = client.put(f"{base}/field-mapping", json={"mapping": {"Promo Ref": "external_case_code"}})
            assert locked.status_code == 409
    finally:
        _drop_job(job_id)


def test_payment_candidates_carry_amount_total_per_token():
    """Payment steward rows show the amount behind each unresolved name (shared evidence summary)."""
    from app.models.cpor_payment import ImportCporPaymentStagingLine
    from app.services.cpor.payment_evidence.resolve import list_unresolved_payment_tokens

    job_id = _job_with_file("cpor_payment_evidence", _payment_workbook())
    tag = uuid.uuid4().hex[:8]
    try:
        with SessionLocal() as db:
            for i, (code, amount) in enumerate([("C-1", 100), ("C-2", 250.5), ("C-3", None)]):
                db.add(
                    ImportCporPaymentStagingLine(
                        import_job_id=job_id,
                        source_key=f"test:{tag}:{i}",
                        source_row_number=i + 2,
                        sheet_name="Sheet1",
                        external_case_code=f"{code}-{tag}",
                        amount=amount,
                        customer_token="Acme Retail",
                        raw_source_row={},
                    )
                )
            db.commit()
            items = list_unresolved_payment_tokens(db, import_job_id=job_id, entity="customer")
            assert len(items) == 1
            assert items[0]["row_count"] == 3
            assert items[0]["amount_total"] == 350.5
            cases = list_unresolved_payment_tokens(db, import_job_id=job_id, entity="case")
            assert sorted(c["amount_total"] for c in cases) == [0.0, 100.0, 250.5]
            db.query(ImportCporPaymentStagingLine).filter(
                ImportCporPaymentStagingLine.import_job_id == job_id
            ).delete()
            db.commit()
    finally:
        _drop_job(job_id)


def test_payment_apply_upserts_evidence_rows():
    """Regression: a local re-import shadowed CporPaymentEvidence, so every payment apply raised
    UnboundLocalError (seen on cip_test, 11 Dec 2026). Runs the real apply and rolls it back."""
    from app.models.cpor_payment import CporPaymentEvidence, ImportCporPaymentStagingLine
    from app.services.cpor.payment_evidence.pipeline import apply_cpor_payment_evidence_job

    job_id = _job_with_file("cpor_payment_evidence", _payment_workbook())
    tag = uuid.uuid4().hex[:8]
    try:
        with SessionLocal() as db:
            db.add(
                ImportCporPaymentStagingLine(
                    import_job_id=job_id,
                    source_key=f"test-apply:{tag}",
                    source_row_number=2,
                    sheet_name="Detail",
                    external_case_code=f"NOCASE-{tag}",
                    amount=125.0,
                    currency_code="USD",
                    payment_status="paid",
                    case_status_raw="Closed",
                    raw_source_row={},
                )
            )
            db.flush()
            job = db.get(ImportJob, job_id)
            out = apply_cpor_payment_evidence_job(db, job, actor="test")
            assert out["upserted"] == 1
            row = db.scalar(
                select(CporPaymentEvidence).where(CporPaymentEvidence.source_key == f"test-apply:{tag}")
            )
            assert row is not None and row.case_id is None and float(row.amount) == 125.0
            db.rollback()
    finally:
        _drop_job(job_id)


def test_historical_apply_note_describes_the_latest_apply():
    """A later apply replaces the job note; a stale '0 applied' note stayed after a successful re-apply."""
    from datetime import date

    from app.models.cpor_historical import ImportCporHistoricalStagingLine
    from app.services.cpor.historical_import.apply_sync import run_cpor_historical_apply_sync

    job_id = _job_with_file("cpor_historical_cases", _historical_workbook())
    tag = uuid.uuid4().hex[:8]
    try:
        with SessionLocal() as db:
            job = db.get(ImportJob, job_id)
            job.error_summary = "2 case(s) blocked; 0 applied"
            db.add(
                ImportCporHistoricalStagingLine(
                    import_job_id=job_id,
                    source_key=f"test-note:{tag}",
                    source_row_number=2,
                    sheet_name="Reseller Sell out",
                    channel="reseller",
                    case_code=f"NOTE-{tag}",
                    customer_token="Nobody",
                    sales_model_token="NOMODEL",
                    window_start=date(2026, 1, 1),
                    window_end=date(2026, 1, 31),
                    raw_source_row={},
                )
            )
            db.commit()
        out = run_cpor_historical_apply_sync(job_id, actor="test")
        assert out["applied_cases"] == 0 and out["blocked_cases"] == 1
        with SessionLocal() as db:
            assert db.get(ImportJob, job_id).error_summary == "1 case(s) blocked; 0 applied"
            db.query(ImportCporHistoricalStagingLine).filter(
                ImportCporHistoricalStagingLine.import_job_id == job_id
            ).delete()
            db.commit()
        run_cpor_historical_apply_sync(job_id, actor="test")
        with SessionLocal() as db:
            assert db.get(ImportJob, job_id).error_summary is None
    finally:
        with SessionLocal() as db:
            from app.models.cpor_historical import ImportCporHistoricalStagingLine as _S

            db.query(_S).filter(_S.import_job_id == job_id).delete()
            db.commit()
        _drop_job(job_id)


def test_draft_keeps_every_sheet_alias_so_each_sheet_reads_its_own_column():
    """Review must-fix: the draft kept only the first alias per field, so after a saved choice the
    sheet that names the field differently (Disti and Reseller cost columns) staged nulls."""
    profile = asus_default_profile_dict()
    headers = ["Case ID", "Dealer System Cost", "Disti System Cost"]
    draft = draft_from_profile(headers, profile["column_map_json"], hist_normalize)
    assert draft["Dealer System Cost"] == "cost_basis"
    assert draft["Disti System Cost"] == "cost_basis"
    chosen = profile_with_column_choice(profile, draft)
    assert chosen["column_map_json"]["cost_basis"] == ["Dealer System Cost", "Disti System Cost"]


def test_mapping_locked_while_validate_is_queued_or_running():
    assert column_choice_editable(ImportJob(stage="uploaded", status="pending")) is True
    for status in ("queued", "running"):
        assert column_choice_editable(ImportJob(stage="uploaded", status=status)) is False

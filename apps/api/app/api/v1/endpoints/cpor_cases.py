"""CPOR case / line API — Unit 3 (wires U1 models + U2 services). No client money math."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi import params as fastapi_params
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, load_only

from app.core.my_accounts import account_view
from app.core.security import Role, get_current_user, require_roles
from app.core.tenant_scope import tenant_id_from_user, where_tenant
from app.db.session_sync import SessionLocal
from app.models.cpor import CporCase, CporCaseEvent, CporCaseLine, CporClaimEvidenceLine
from app.models.customer_report_config import CustomerReportConfig
from app.models.dimensions import DimCustomer, DimProduct
from app.services.commercial_tenant_profile import claims_back_negative_support, tenant_currency_code
from app.services.customer_reporting import reporting_customer_clauses
from app.services.cpor.case_supersession import (
    preview_case_supersession,
    restore_case_supersession,
    supersede_case,
)
from app.services.commercial_planner.term_proposals import used_promotion_types
from app.services.cpor.case_customers import (
    case_of_customer,
    case_of_customers,
    case_visible,
    cases_with_hidden_lines,
    line_customer_id,
    line_visible,
    load_case_customers,
    shown_customer,
)
from app.services.cpor.case_margin import build_case_margin
from app.services.cpor.claim_evidence_apply import apply_claim_evidence_to_case
from app.services.cpor.cost_suggestion import (
    CostSuggestion,
    detect_cost_basis_drift,
    resolve_default_margin,
    suggest_cost_basis,
)
from app.services.cpor.customer_soh_check import customer_soh_check, resolve_stored_mac_vat
from app.services.cpor.intake_weighted_mac import suggest_sellthrough_mac
from app.services.cpor.lifecycle import (
    EDITABLE_STATUSES,
    LIFECYCLE_ACTIONS,
    LIFECYCLE_TRANSITIONS,
    allowed_next,
    can_transition,
    target_status,
    workflow_status_for,
)
from app.services.cpor.line_file_values import (
    MARGIN,
    SRP,
    line_margin,
    line_srp,
    mark_given,
    not_in_file,
    split_file_marks,
)
from app.services.cpor.line_void import (
    LineVoidRefused,
    can_void,
    get_line,
    lines_with_voided,
    restore_line,
    void_line,
)
from app.services.cpor.line_window import default_line_window, follow_case_window
from app.services.cpor.pivot import build_case_pivot, support_fields, whole_case_no_support_due_sql
from app.services.cpor.norms_and_comparable import build_comparable_cases, build_support_norms
from app.services.cpor.promo_plan_builder import (
    apply_cip_quantities,
    build_promo_plan_draft,
    create_case_from_promo_draft,
    preview_cip_quantities,
)
from app.services.store_dc.stock_actions import (
    auto_propose_from_intelligence,
    execute_aged_stock_action,
    list_aged_stock,
)
from app.services.cpor.portfolio_intelligence import build_portfolio_intelligence
from app.services.cpor.settlement_book_read import build_settlement_book_read_model
from app.services.cpor.support_bias import build_support_bias
from app.services.cpor.payment_recon import load_payment_recon_by_case_id, shown_as_customer
from app.services.cpor.promo_load_recon import build_promo_load_recon
from app.services.cpor.promotion_type_vocab import (
    CPOR_CASE_STATUS_SET,
    CPOR_OPEN_CASE_STATUSES,
    PROMOTION_FAMILIES,
    promotion_family_types,
    promotion_types as tenant_promotion_types,
    require_channel,
    require_promotion_type,
)
from app.services.cpor.recompute import RATE, changed_inputs, recompute_case, recompute_case_line
from app.services.cpor.evidence_basis import (
    CLAIM_EVIDENCED,
    EVIDENCE_BASES,
    NONE as EVIDENCE_NONE,
    SOURCE_ATTESTED,
    evidence_basis_counts,
    load_evidence_basis_by_case,
    load_source_attested_case_codes,
)
from app.services.cpor.intelligence_scope import (
    STOCK_ACTION_ORIGIN,
    where_commercial_intelligence,
    where_test_data_only,
)
from app.services.cpor.fx_rate import (
    BOOKED_OVERRIDE,
    SOURCE_OPERATOR,
    FxOverrideReasonRequired,
    FxRateFixed,
    apply_create_fx,
    book_on_approve,
    book_rate,
    case_rate_date,
    fx_fields_json,
    set_proposed,
)
from app.services.cpor.settle_readiness import (
    build_settle_readiness,
    case_missing_roe,
    count_open_assumptions_from_line_flags,
    fx_declared,
    fx_mode_valid,
    FX_MODES,
    load_claim_counts_by_case_id,
    load_settle_readiness_by_case_id,
    settle_fx_blocked,
)
from app.services.cpor.settlement import (
    build_settlement_consolidation,
    rollup_result_qty_from_claims,
)

router = APIRouter()

# N-0038 (BACKLOG-136, Stage 3.2): CPOR writes are gated on the existing IAM roles (Warren
# 2026-09-21). Case lifecycle, settle, claim evidence and promo-plan writes are planner work;
# steward and viewer are read-only here. require_roles always admits ADMIN.
_require_cpor_planner = require_roles(Role.PLANNER, Role.ADMIN)


# --- helpers -----------------------------------------------------------------


def _actor(user: dict) -> str:
    """Stable non-null identifier from the authenticated user — never a request header."""
    email = user.get("email")
    if isinstance(email, str) and email.strip():
        return email.strip()
    name = user.get("display_name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    raw = user.get("id")
    ident = str(raw).strip() if raw is not None else ""
    if not ident:
        raise HTTPException(status_code=500, detail="Authenticated user missing id")
    return ident


def _actor_trail(user: dict) -> dict[str, Any]:
    trail: dict[str, Any] = {}
    email = user.get("email")
    if isinstance(email, str) and email.strip():
        trail["actor_email"] = email.strip()
    role = user.get("role")
    if role is not None:
        trail["actor_role"] = str(getattr(role, "value", role))
    return trail


def _record_event(
    session: Session,
    *,
    case_id: int,
    event_type: str,
    actor: str | None,
    payload: dict | None = None,
    user: dict | None = None,
) -> None:
    payload_json: dict[str, Any] | None
    if payload is None and user is None:
        payload_json = None
    else:
        payload_json = dict(payload or {})
        if user is not None:
            payload_json.update(_actor_trail(user))
    session.add(
        CporCaseEvent(
            case_id=case_id,
            event_type=event_type,
            actor=actor,
            payload_json=payload_json,
        )
    )
    if str(event_type).startswith("transition_"):
        from app.services.platform_audit import record_platform_audit_sync

        record_platform_audit_sync(
            session,
            user,
            area="case",
            action=event_type,
            target_type="cpor_case",
            target_id=str(case_id),
            detail={
                "from": (payload or {}).get("from"),
                "to": (payload or {}).get("to"),
            },
            actor_label=actor,
        )


def _generate_case_code(session: Session) -> str:
    """Generate C{yy}C{nnnnn}-style code; unique against cpor_case.case_code."""
    yy = datetime.now(timezone.utc).strftime("%y")
    prefix = f"C{yy}C"
    existing = session.scalar(
        select(func.count()).select_from(CporCase).where(CporCase.case_code.like(f"{prefix}%"))
    )
    n = int(existing or 0) + 1
    for _ in range(50):
        code = f"{prefix}{n:05d}"
        if session.scalar(select(CporCase.id).where(CporCase.case_code == code)) is None:
            return code
        n += 1
    raise HTTPException(status_code=500, detail="Unable to allocate case_code")


def _line_flags(line: CporCaseLine) -> list[str]:
    flags: list[str] = []
    if line.distributor_id is None:
        flags.append("no_distributor")
    if line.cost_basis is None:
        flags.append("no_cost_basis")
    ev = line.cost_evidence_json or {}
    for f in ev.get("flags") or []:
        if f not in flags:
            flags.append(f)
    # also surface known keys stored at top-level of evidence
    for key in ("assumed_currency", "manual_deviation_from_evidence", "no_cost_evidence", "inter_tier_deviation"):
        if key in (ev.get("flags") or []) or ev.get(key):
            if key not in flags and key in (ev.get("flags") or []):
                flags.append(key)
    return flags


def _line_json(
    line: CporCaseLine,
    product: DimProduct | None = None,
    customer_name: str | None = None,
    *,
    claims_back: bool,
) -> dict[str, Any]:
    """The support figures are as stored; ``counted`` beside them is what the line counts for."""
    flags = _line_flags(line)
    line_ws = getattr(line, "window_start", None)
    line_we = getattr(line, "window_end", None)
    return {
        "id": line.id,
        "case_id": line.case_id,
        "customer_id": getattr(line, "customer_id", None),
        "customer_name": customer_name,
        "product_id": line.product_id,
        "product_sku": product.sku if product else None,
        "product_sales_model_name": product.sales_model_name if product else None,
        "product_name": product.name if product else None,
        "product_line": product.product_line if product else None,
        "business_unit": product.business_unit if product else None,
        "distributor_id": line.distributor_id,
        "pod_quarter": line.pod_quarter,
        "window_start": line_ws.isoformat() if line_ws else None,
        "window_end": line_we.isoformat() if line_we else None,
        "srp": line_srp(line),
        "vat_rate": float(line.vat_rate) if line.vat_rate is not None else None,
        "dealer_margin_pct": line_margin(line),
        "not_in_file": sorted(not_in_file(line)),
        "margin_source": line.margin_source,
        "cost_basis": float(line.cost_basis) if line.cost_basis is not None else None,
        "cost_source": line.cost_source,
        "cost_evidence_json": line.cost_evidence_json,
        "estimate_qty": float(line.estimate_qty) if line.estimate_qty is not None else None,
        "cap_qty": float(line.cap_qty) if line.cap_qty is not None else None,
        "soh_snapshot": float(line.soh_snapshot) if line.soh_snapshot is not None else None,
        "dealer_price": float(line.dealer_price) if line.dealer_price is not None else None,
        "support_unit": float(line.support_unit) if line.support_unit is not None else None,
        "ttl_support": float(line.ttl_support) if line.ttl_support is not None else None,
        "support_usd": float(line.support_usd) if line.support_usd is not None else None,
        "ttl_support_usd": float(line.ttl_support_usd) if line.ttl_support_usd is not None else None,
        "result_qty": float(line.result_qty) if line.result_qty is not None else None,
        "ttl_result": float(line.ttl_result) if line.ttl_result is not None else None,
        "ttl_result_usd": float(line.ttl_result_usd) if line.ttl_result_usd is not None else None,
        **support_fields(line, claims_back=claims_back),
        "remark": line.remark,
        "flags": flags,
    }


def _voided_line_json(
    line: CporCaseLine, product: DimProduct | None, customer_name: str | None, *, claims_back: bool
) -> dict[str, Any]:
    return {
        **_line_json(line, product, customer_name, claims_back=claims_back),
        "voided_at": line.voided_at.isoformat() if line.voided_at else None,
        "voided_by": line.voided_by,
        "void_reason": line.void_reason,
    }


def _import_review(session: Session, case: CporCase) -> tuple[list[str], bool]:
    """What the last historical import says about this case, and whether a person has to decide on it."""
    if getattr(case, "origin", None) != "historical_import" or cases_with_hidden_lines(session, [case.id]):
        return [], False
    payload = session.scalar(
        select(CporCaseEvent.payload_json)
        .where(CporCaseEvent.case_id == case.id, CporCaseEvent.event_type == "historical_import")
        .order_by(CporCaseEvent.id.desc())
        .limit(1)
    )
    notes = list((payload or {}).get("review") or [])
    return notes, bool(set(notes) - set((payload or {}).get("information") or []))


def _case_json(
    case: CporCase,
    *,
    customer: DimCustomer | None = None,
    customers: list[dict[str, Any]] | None = None,
    lines: list[dict] | None = None,
    include_lines: bool = False,
) -> dict[str, Any]:
    """``customers``: everyone on the case with their share. ``customer_name`` and ``customer_code``
    then name them all, so no screen shows only the first."""
    ttl_zar = None
    ttl_usd = None
    if lines:
        counted = [l["counted"] for l in lines]
        zar_vals = [c["ttl_support"] for c in counted if c["ttl_support"] is not None]
        # Prefer stored ttl_support_usd (recompute); fall back to support_usd * estimate_qty.
        line_usd = []
        for l, c in zip(lines, counted):
            if c["ttl_support_usd"] is not None:
                line_usd.append(c["ttl_support_usd"])
            elif l.get("ttl_support_usd") is None and c["support_usd"] is not None and l.get("estimate_qty") is not None:
                line_usd.append(c["support_usd"] * float(l["estimate_qty"]))
        ttl_zar = sum(zar_vals) if zar_vals else None
        ttl_usd = sum(line_usd) if line_usd else None
    out: dict[str, Any] = {
        "id": case.id,
        "case_code": case.case_code,
        "case_name": case.case_name,
        "customer_id": case.customer_id,
        "customer_code": customer.code if customer else None,
        "customer_name": customer.name if customer else None,
        "promotion_type": case.promotion_type,
        "window_start": case.window_start.isoformat() if case.window_start else None,
        "window_end": case.window_end.isoformat() if case.window_end else None,
        "status": case.status,
        "roe_snapshot": float(case.roe_snapshot) if case.roe_snapshot is not None else None,
        "fx_mode": getattr(case, "fx_mode", None),
        "fx_declared_at": case.fx_declared_at.isoformat() if getattr(case, "fx_declared_at", None) else None,
        "fx_declared_by": getattr(case, "fx_declared_by", None),
        "currency_code": case.currency_code,
        "channel": case.channel,
        "notes": case.notes,
        "created_by": case.created_by,
        "export_version": case.export_version,
        "workflow_status": case.workflow_status,
        "last_comment": case.last_comment,
        "submitted_at": case.submitted_at.isoformat() if case.submitted_at else None,
        "decided_at": case.decided_at.isoformat() if case.decided_at else None,
        "decided_by": case.decided_by,
        "needs_reapproval": bool(getattr(case, "needs_reapproval", False)),
        "intelligence_exclude": bool(getattr(case, "intelligence_exclude", False)),
        "superseded_by_case_id": case.superseded_by_case_id,
        "allowed_next": allowed_next(case.status),
        "ttl_support_zar": ttl_zar,
        "ttl_support_usd": ttl_usd,
        "missing_roe": case_missing_roe(case),
        "origin": getattr(case, "origin", None) or "native",
        **fx_fields_json(case),
    }
    if customers:
        out.update(shown_customer(customers), customers=customers)
        calculated = [c["no_support_due_calculated"] for c in customers if c["no_support_due_calculated"] is not None]
        out["no_support_due_lines"] = sum(c["no_support_due_lines"] for c in customers)
        out["no_support_due_calculated"] = sum(calculated) if calculated else None
    if include_lines and lines is not None:
        out["lines"] = lines
        all_flags: list[str] = []
        for l in lines:
            all_flags.extend(l.get("flags") or [])
        out["flags"] = sorted(set(all_flags))
    return out


def _cost_suggestion_json(sug: CostSuggestion) -> dict[str, Any]:
    return {
        "cost_basis": float(sug.cost_basis) if sug.cost_basis is not None else None,
        "cost_source": sug.cost_source,
        "evidence": sug.evidence,
        "flags": sug.flags,
    }


def _last_claim_sale_by_case_id(session: Session, case_ids: list[int]) -> dict[int, date]:
    """Max claim sale_date per case — ageing is days since claim, never window_end."""
    if not case_ids:
        return {}
    rows = session.execute(
        select(CporClaimEvidenceLine.case_id, func.max(CporClaimEvidenceLine.sale_date))
        .where(CporClaimEvidenceLine.case_id.in_(case_ids))
        .group_by(CporClaimEvidenceLine.case_id)
    ).all()
    return {int(cid): d for cid, d in rows if d is not None}


def _case_line_aggregates(customers_by: dict[int, list[dict[str, Any]]]) -> dict[int, dict[str, Any]]:
    """Line totals for the list view: the sum of each customer's share.

    List support must be the waterfall sum of ``cpor_case_line.ttl_support`` — the same figure
    the case workspace shows, support below zero as zero — never payment-recon ``owed_amount``.
    """
    def total(shares: list[dict[str, Any]], key: str) -> float | None:
        given = [c[key] for c in shares if c[key] is not None]
        return sum(given) if given else None

    return {
        case_id: {
            "line_count": sum(c["line_count"] for c in shares),
            "estimate_qty_sum": total(shares, "estimate_qty"),
            "ttl_support": total(shares, "ttl_support_zar"),
            "ttl_support_usd": total(shares, "ttl_support_usd"),
        }
        for case_id, shares in customers_by.items()
    }


def _status_counts(
    session: Session,
    user: dict,
    *,
    promotion_family: str | None = None,
    reporting_only: bool = False,
    only_no_support_due: bool = False,
) -> dict[str, int]:
    """Per-status count of the commercial book. ``only_no_support_due``: the cases among them that owe nothing.

    With no family this is the whole tenant book (unchanged for existing callers). With a family the
    count is that family's book (and reporting customers when ``reporting_only``), so a screen scoped to
    one family never shows another family's cases in its stage counts.
    """
    stmt = (
        select(CporCase.status, func.count())
        .select_from(CporCase)
        .where(where_tenant(CporCase.tenant_id, user))
        .where(where_commercial_intelligence())
    )
    promotion_family = _plain_param(promotion_family, None)
    if promotion_family is not None:
        stmt = stmt.where(CporCase.promotion_type.in_(_family_types_or_400(promotion_family)))
        if _plain_param(reporting_only, False) is True:
            stmt = stmt.where(_where_reporting_customer())
    if only_no_support_due:
        stmt = stmt.where(whole_case_no_support_due_sql())
    rows = session.execute(stmt.group_by(CporCase.status)).all()
    return {str(status): int(n) for status, n in rows}


def _where_reporting_customer() -> Any:
    """One of the case's customers sends sales reports."""
    reporting = (
        select(DimCustomer.id)
        .join(CustomerReportConfig, CustomerReportConfig.customer_id == DimCustomer.id)
        .where(*reporting_customer_clauses())
    )
    return case_of_customers(lambda column: column.in_(reporting))


def _plain_param(value: Any, default: Any) -> Any:
    """A query parameter's value when the endpoint is called as a plain function (tests, other endpoints).

    FastAPI fills ``Query(...)`` defaults only for HTTP calls; a direct call that leaves the argument out
    receives the ``Query`` marker itself, which must read as the default, never as a value.
    """
    return default if isinstance(value, fastapi_params.Param) else value


def _family_types_or_400(family: str) -> tuple[str, ...]:
    """The stored types of a promotion family; an unknown family is a 400, never an empty filter."""
    try:
        return promotion_family_types(family.strip())
    except KeyError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown promotion_family={family}; allowed={sorted(PROMOTION_FAMILIES)}",
        ) from exc


def _where_open_case(today: date) -> Any:
    """Open for the planner: an open status, not replaced, and the window has not ended before today."""
    return and_(
        CporCase.status.in_(CPOR_OPEN_CASE_STATUSES),
        CporCase.superseded_by_case_id.is_(None),
        or_(CporCase.window_end.is_(None), CporCase.window_end >= today),
    )


def _test_data_count(session: Session, user: dict) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(CporCase)
            .where(where_tenant(CporCase.tenant_id, user))
            .where(where_test_data_only())
        )
        or 0
    )


def _review_queue_count(session: Session, user: dict) -> int:
    """Proposed cases with support due, plus any current case flagged for money-ceiling reapproval."""
    return int(
        session.scalar(
            select(func.count())
            .select_from(CporCase)
            .where(where_tenant(CporCase.tenant_id, user))
            .where(where_commercial_intelligence())
            .where(CporCase.superseded_by_case_id.is_(None))
            .where(
                or_(
                    and_(CporCase.status == "proposed", ~whole_case_no_support_due_sql()),
                    CporCase.needs_reapproval.is_(True),
                )
            )
        )
        or 0
    )


def _load_case(session: Session, case_id: int, user: dict | None = None) -> CporCase:
    case = session.get(CporCase, case_id)
    if not case:
        raise HTTPException(status_code=404, detail="CPOR case not found")
    if user is not None and (case.tenant_id or "default") != tenant_id_from_user(user):
        raise HTTPException(status_code=404, detail="CPOR case not found")
    if not case_visible(session, case):
        raise HTTPException(status_code=404, detail="CPOR case not found")
    return case


def _load_line(session: Session, case: CporCase, line_id: int) -> CporCaseLine:
    """A live line of this case that this person may see."""
    line = session.get(CporCaseLine, line_id)
    if not line or line.case_id != case.id or not line_visible(line):
        raise HTTPException(status_code=404, detail="Line not found")
    return line


def _customer_name(session: Session, line: CporCaseLine) -> str | None:
    return session.scalar(select(DimCustomer.name).where(DimCustomer.id == getattr(line, "customer_id", None)))


def _case_detail(session: Session, case: CporCase) -> dict[str, Any]:
    """One case with its lines, as this person sees it. Voided lines come apart: they count nowhere."""
    with account_view():
        every = lines_with_voided(session, case.id)
        customers = load_case_customers(session, [case], lines=every)[int(case.id)]
        names = {c["customer_id"]: c["customer_name"] for c in customers}
        missing = {int(ln.customer_id) for ln in every} - set(names)
        if missing:  # a customer whose lines are all voided
            names.update(
                session.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(missing))).all()
            )
        pmap = _products_map(session, [int(ln.product_id) for ln in every])
        claims_back = claims_back_negative_support(case.tenant_id)
        line_jsons = [
            {
                **_line_json(ln, pmap.get(int(ln.product_id)), names.get(ln.customer_id), claims_back=claims_back),
                "cancelled_in_file": ln.file_status == "cancelled",
            }
            for ln in every
            if ln.voided_at is None
        ]
        out = _case_json(case, customers=customers, lines=line_jsons, include_lines=True)
        out["voided_lines"] = [
            _voided_line_json(ln, pmap.get(int(ln.product_id)), names.get(ln.customer_id), claims_back=claims_back)
            for ln in every
            if ln.voided_at is not None
        ]
        out["can_void_lines"] = can_void(case)
        basis = load_evidence_basis_by_case(session, [case]).get(int(case.id), EVIDENCE_NONE)
        out["evidence_basis"] = basis
        out["settle_readiness"] = build_settle_readiness(
            case,
            claim_row_count=load_claim_counts_by_case_id(session, [case.id]).get(int(case.id), 0),
            open_assumption_count=sum(
                1 for lj in line_jsons if count_open_assumptions_from_line_flags(lj.get("flags") or []) > 0
            ),
            evidence_basis=basis,
        )
        out["import_review"], out["import_review_decide"] = _import_review(session, case)
        return out


def _products_map(session: Session, product_ids: list[int]) -> dict[int, DimProduct]:
    if not product_ids:
        return {}
    # What a line shows. A product record has many more columns.
    shown = load_only(
        DimProduct.sku, DimProduct.name, DimProduct.sales_model_name, DimProduct.product_line, DimProduct.business_unit
    )
    rows = session.scalars(select(DimProduct).options(shown).where(DimProduct.id.in_(product_ids))).all()
    return {int(p.id): p for p in rows}


def _run_drift_check(session: Session, case: CporCase, actor: str | None, user: dict) -> list[dict]:
    """On approve/activate: flag drift, never rewrite cost_basis."""
    drifts: list[dict] = []
    lines = session.scalars(select(CporCaseLine).where(CporCaseLine.case_id == case.id)).all()
    as_of = case.created_at.date() if case.created_at else date.today()
    for line in lines:
        fresh = suggest_cost_basis(
            session,
            customer_id=line_customer_id(line, case),
            product_id=line.product_id,
            as_of=as_of,
            exclude_case_id=case.id,
        )
        drift = detect_cost_basis_drift(line.cost_basis, fresh)
        if drift:
            drifts.append({"line_id": line.id, **drift})
            ev = dict(line.cost_evidence_json or {})
            flags = list(ev.get("flags") or [])
            if "cost_basis_drift" not in flags:
                flags.append("cost_basis_drift")
            ev["flags"] = flags
            ev["cost_basis_drift"] = drift
            line.cost_evidence_json = ev
            session.add(line)
    if drifts:
        _record_event(
            session,
            case_id=case.id,
            event_type="cost_basis_drift",
            actor=actor,
            payload={"drifts": drifts},
            user=user,
        )
    return drifts


# --- request bodies ----------------------------------------------------------


class CaseCreate(BaseModel):
    customer_id: int
    promotion_type: str
    window_start: date
    window_end: date
    case_code: str | None = None
    case_name: str | None = None
    roe_snapshot: float | None = None
    fx_proposed_rate: float | None = None
    fx_mode: str | None = None
    currency_code: str | None = None
    channel: str | None = None
    notes: str | None = None


class CasePatch(BaseModel):
    case_name: str | None = None
    promotion_type: str | None = None
    window_start: date | None = None
    window_end: date | None = None
    roe_snapshot: float | None = None
    fx_proposed_rate: float | None = None
    fx_mode: str | None = None
    fx_override_reason: str | None = None
    currency_code: str | None = None
    notes: str | None = None


class VoidLineBody(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class RestoreLineBody(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)


class LineCreate(BaseModel):
    product_id: int
    customer_id: int | None = Field(
        default=None, description="One of the case's customers. Default: the case's first customer."
    )
    distributor_id: int | None = None
    pod_quarter: str | None = None
    srp: float
    vat_rate: float | None = None
    dealer_margin_pct: float | None = None
    cost_basis: float | None = None
    cost_source: str | None = None
    estimate_qty: float
    cap_qty: float | None = None
    soh_snapshot: float | None = None
    remark: str | None = None
    accept_cost_suggestion: bool = True


class LinePatch(BaseModel):
    distributor_id: int | None = None
    pod_quarter: str | None = None
    srp: float | None = None
    vat_rate: float | None = None
    dealer_margin_pct: float | None = None
    cost_basis: float | None = None
    cost_source: str | None = None
    estimate_qty: float | None = None
    cap_qty: float | None = None
    soh_snapshot: float | None = None
    remark: str | None = None
    result_qty: float | None = None


class RejectBody(BaseModel):
    comment: str = Field(min_length=1)


class TransitionBody(BaseModel):
    action: str
    comment: str | None = None
    confirm_over_budget_reapproval: bool = False
    fx_rate: float | None = None
    fx_rate_reason: str | None = None


class LayerSplitBody(BaseModel):
    layers: list[dict[str, Any]] = Field(
        ...,
        description="Each item: {pod_quarter, estimate_qty?, cost_basis?, soh_snapshot?, distributor_id?}",
        min_length=1,
    )


class IntelligenceExcludeBody(BaseModel):
    exclude: bool
    confirm: bool = False


class SupersedePreviewBody(BaseModel):
    winner_case_id: int = Field(ge=1, description="Replacement case that supersedes this one")


class SupersedeBody(SupersedePreviewBody):
    confirm: bool = False
    reason: str | None = None


class SupersedeRestoreBody(BaseModel):
    confirm: bool = False
    reason: str | None = None


# --- case CRUD ---------------------------------------------------------------


def _apply_case_filters(
    session: Session,
    stmt: Any,
    *,
    status: str | None,
    customer_id: int | None,
    distributor_id: int | None,
    product_id: int | None,
    business_unit: str | None,
    window_from: date | None,
    window_to: date | None,
    test_data: str | None,
    q: str | None,
    evidence_basis: str | None,
    reporting_only: bool = False,
    official_promotion_types: bool = False,
    tenant_id: str = "default",
    promotion_family: str | None = None,
    open_only: bool = False,
    today: date | None = None,
) -> Any:
    """The case-list filters, shared by the list and the exact-count endpoint so they cannot drift.

    A customer filter keeps a case when any of its lines is that customer's.
    ``promotion_family`` keeps only that family's stored types (``promotion_type_vocab.PROMOTION_FAMILIES``);
    an unknown family is a 400. ``open_only`` keeps open statuses, current (not replaced) cases whose
    window has not ended before ``today`` (server date when not given).
    """
    mode = (test_data or "commercial").strip().lower()
    if mode not in {"commercial", "only", "all"}:
        raise HTTPException(status_code=400, detail="test_data must be commercial, only, or all")
    if mode == "commercial":
        stmt = stmt.where(where_commercial_intelligence())
    elif mode == "only":
        stmt = stmt.where(where_test_data_only())
    if status:
        if status not in CPOR_CASE_STATUS_SET:
            raise HTTPException(status_code=400, detail=f"Unknown status={status}")
        stmt = stmt.where(CporCase.status == status)
    if customer_id is not None:
        stmt = stmt.where(case_of_customer(customer_id))
    if distributor_id is not None:
        stmt = stmt.where(
            exists(
                select(CporCaseLine.id).where(
                    CporCaseLine.case_id == CporCase.id,
                    CporCaseLine.distributor_id == distributor_id,
                )
            )
        )
    if product_id is not None:
        stmt = stmt.where(
            exists(
                select(CporCaseLine.id).where(
                    CporCaseLine.case_id == CporCase.id,
                    CporCaseLine.product_id == product_id,
                )
            )
        )
    if business_unit and business_unit.strip():
        bu_needle = f"%{business_unit.strip()}%"
        stmt = stmt.where(
            exists(
                select(CporCaseLine.id)
                .join(DimProduct, DimProduct.id == CporCaseLine.product_id)
                .where(
                    CporCaseLine.case_id == CporCase.id,
                    or_(
                        DimProduct.business_unit.ilike(bu_needle),
                        DimProduct.product_line.ilike(bu_needle),
                    ),
                )
            )
        )
    if window_from is not None:
        stmt = stmt.where(CporCase.window_start >= window_from)
    if window_to is not None:
        stmt = stmt.where(CporCase.window_start <= window_to)
    if q and q.strip():
        needle = f"%{q.strip()}%"
        named = select(DimCustomer.id).where(or_(DimCustomer.code.ilike(needle), DimCustomer.name.ilike(needle)))
        stmt = stmt.where(
            or_(
                CporCase.case_code.ilike(needle),
                CporCase.case_name.ilike(needle),
                case_of_customers(lambda column: column.in_(named)),
            )
        )
    if _plain_param(reporting_only, False) is True:
        stmt = stmt.where(_where_reporting_customer())
    if _plain_param(official_promotion_types, False) is True:
        names = tenant_promotion_types(tenant_id)
        if names:
            stmt = stmt.where(CporCase.promotion_type.in_(tuple(names)))
        else:
            stmt = stmt.where(CporCase.id == -1)
    promotion_family = _plain_param(promotion_family, None)
    if promotion_family is not None:
        stmt = stmt.where(CporCase.promotion_type.in_(_family_types_or_400(promotion_family)))
    if _plain_param(open_only, False) is True:
        stmt = stmt.where(_where_open_case(today or date.today()))

    if evidence_basis:
        basis = evidence_basis.strip().lower()
        if basis not in EVIDENCE_BASES:
            raise HTTPException(
                status_code=400,
                detail=f"evidence_basis must be one of: {sorted(EVIDENCE_BASES)}",
            )
        claim_sub = select(CporClaimEvidenceLine.case_id).distinct()
        attested = load_source_attested_case_codes(session)
        if basis == CLAIM_EVIDENCED:
            stmt = stmt.where(CporCase.id.in_(claim_sub))
        elif basis == SOURCE_ATTESTED:
            if attested:
                stmt = stmt.where(
                    CporCase.case_code.in_(sorted(attested)),
                    ~CporCase.id.in_(claim_sub),
                )
            else:
                stmt = stmt.where(CporCase.id == -1)
        else:
            stmt = stmt.where(~CporCase.id.in_(claim_sub))
            if attested:
                stmt = stmt.where(~CporCase.case_code.in_(sorted(attested)))

    return stmt


@router.get("/cases")
def list_cases(
    status: str | None = Query(default=None),
    customer_id: int | None = Query(default=None),
    distributor_id: int | None = Query(default=None),
    product_id: int | None = Query(default=None),
    business_unit: str | None = Query(default=None, alias="bu"),
    window_from: date | None = Query(default=None),
    window_to: date | None = Query(default=None),
    test_data: str | None = Query(
        default=None,
        description="commercial (default) | only | all — fixture cases flagged intelligence_exclude",
    ),
    q: str | None = Query(default=None),
    page: int | None = Query(default=None, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=500),
    evidence_basis: str | None = Query(default=None),
    reporting_only: bool = Query(
        default=False,
        description="When true, only customers with CST Reports expected (not merged).",
    ),
    official_promotion_types: bool = Query(
        default=False,
        description="When true, only this tenant's saved promotion types.",
    ),
    promotion_family: str | None = Query(
        default=None,
        description="customer_sell_through | distributor_sell_out: only that family's promotion types. "
        "With a family, status_counts is that family's book too.",
    ),
    open_only: bool = Query(
        default=False,
        description="When true, only open cases: draft/proposed/approved/active, not replaced, window not ended.",
    ),
    user: dict = Depends(get_current_user),
):
    """List CPOR cases.

    Legacy: no page → JSON array (existing clients/tests).
    Paginated: page+page_size → {items, total, page, page_size} for MasterDataGridShell.
    """
    with SessionLocal() as session:
        stmt = (
            select(CporCase)
            .where(where_tenant(CporCase.tenant_id, user))
            .order_by(CporCase.id.desc())
        )
        stmt = _apply_case_filters(
            session,
            stmt,
            status=status,
            customer_id=customer_id,
            distributor_id=distributor_id,
            product_id=product_id,
            business_unit=business_unit,
            window_from=window_from,
            window_to=window_to,
            test_data=test_data,
            q=q,
            evidence_basis=evidence_basis,
            reporting_only=reporting_only,
            official_promotion_types=official_promotion_types,
            tenant_id=tenant_id_from_user(user),
            promotion_family=promotion_family,
            open_only=open_only,
        )

        paginate = page is not None and page_size is not None
        if paginate:
            count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
            total = int(session.scalar(count_stmt) or 0)
            stmt = stmt.offset((page - 1) * page_size).limit(page_size)
        else:
            total = None

        cases = list(session.scalars(stmt).all())
        customers_by = load_case_customers(session, cases)
        recon_by = load_payment_recon_by_case_id(session, cases)
        readiness_by = load_settle_readiness_by_case_id(session, cases)
        basis_by = load_evidence_basis_by_case(session, cases)
        line_agg = _case_line_aggregates(customers_by)
        claim_sale_by = _last_claim_sale_by_case_id(session, [c.id for c in cases])
        status_counts = _status_counts(
            session, user, promotion_family=promotion_family, reporting_only=reporting_only
        )
        no_support_due_counts = _status_counts(
            session,
            user,
            promotion_family=promotion_family,
            reporting_only=reporting_only,
            only_no_support_due=True,
        )
        test_data_count = _test_data_count(session, user)
        review_queue_count = _review_queue_count(session, user)

        out = []
        for case in cases:
            # List view: do not N+1 load every case line into JSON.
            # Support totals come from a set-based line aggregate (same grain as the workspace).
            # Owed/paid/outstanding stay on the payment-recon fields — they are not support.
            row = _case_json(case, customers=customers_by[int(case.id)])
            recon = recon_by.get(case.id) or {}
            agg = line_agg.get(case.id) or {}
            row["line_count"] = int(agg.get("line_count") or 0)
            row["estimate_qty_sum"] = agg.get("estimate_qty_sum")
            row["ttl_support_zar"] = agg.get("ttl_support")
            if agg.get("ttl_support_usd") is not None:
                row["ttl_support_usd"] = agg["ttl_support_usd"]
            row["payment_evidence_count"] = int(recon.get("payment_evidence_count") or 0)
            row["paid_amount_sum"] = recon.get("paid_amount")
            row["owed_amount"] = recon.get("owed_amount")
            # Shown beside owed, so in the same currency.
            row["no_support_due_calculated"] = recon.get("no_support_due_calculated")
            row["outstanding_amount"] = recon.get("outstanding_amount")
            row["recon_status"] = recon.get("recon_status")
            row["recon_flags"] = recon.get("flags") or []
            row["last_payment_date"] = recon.get("last_payment_date")
            row["latest_payment_status"] = recon.get("latest_payment_status")
            row["credit_note_ids"] = recon.get("credit_note_ids") or []
            row["settle_readiness"] = {
                **(readiness_by.get(
                    case.id,
                    build_settle_readiness(case, claim_row_count=0, open_assumption_count=0),
                )),
                "evidence_basis": basis_by.get(int(case.id), EVIDENCE_NONE),
            }
            row["evidence_basis"] = basis_by.get(int(case.id), EVIDENCE_NONE)
            sale = claim_sale_by.get(case.id)
            row["last_claim_sale_date"] = sale.isoformat() if sale is not None else None
            out.append(row)

        if paginate:
            return {
                "items": out,
                "total": total,
                "page": page,
                "page_size": page_size,
                "status_counts": status_counts,
                "no_support_due_counts": no_support_due_counts,
                "test_data_count": test_data_count,
                "review_queue_count": review_queue_count,
                "evidence_basis_counts": evidence_basis_counts(basis_by),
            }
        return out


@router.get("/cases/counts")
def count_cases(
    status: str | None = Query(default=None),
    exclude_status: list[str] = Query(
        default=[],
        description="Statuses to leave out (repeat the parameter), e.g. cancelled, rejected",
    ),
    customer_id: int | None = Query(default=None),
    distributor_id: int | None = Query(default=None),
    product_id: int | None = Query(default=None),
    business_unit: str | None = Query(default=None, alias="bu"),
    window_from: date | None = Query(default=None),
    window_to: date | None = Query(default=None),
    test_data: str | None = Query(default=None, description="commercial (default) | only | all"),
    q: str | None = Query(default=None),
    evidence_basis: str | None = Query(default=None),
    reporting_only: bool = Query(default=False),
    promotion_family: str | None = Query(default=None, description="customer_sell_through | distributor_sell_out"),
    open_only: bool = Query(default=False, description="Open cases only (same rule as GET /cases)"),
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Exact count of CURRENT cases (``superseded_by_case_id`` null) for the planner cards.

    Same tenant, fixture-case and filter rules as ``GET /cases`` (one shared helper). The list's
    ``total`` and ``status_counts`` still include replaced cases; this endpoint does not, and it is
    not capped by a page size. ``status_counts_current`` is the per-status split of the same set.
    """
    for excluded in exclude_status:
        if excluded not in CPOR_CASE_STATUS_SET:
            raise HTTPException(status_code=400, detail=f"Unknown exclude_status={excluded}")
    with SessionLocal() as session:
        stmt = (
            select(CporCase.status, func.count())
            .select_from(CporCase)
            .where(where_tenant(CporCase.tenant_id, user))
            .where(CporCase.superseded_by_case_id.is_(None))
            .group_by(CporCase.status)
        )
        stmt = _apply_case_filters(
            session,
            stmt,
            status=status,
            customer_id=customer_id,
            distributor_id=distributor_id,
            product_id=product_id,
            business_unit=business_unit,
            window_from=window_from,
            window_to=window_to,
            test_data=test_data,
            q=q,
            evidence_basis=evidence_basis,
            reporting_only=reporting_only,
            tenant_id=tenant_id_from_user(user),
            promotion_family=promotion_family,
            open_only=open_only,
        )
        if exclude_status:
            stmt = stmt.where(CporCase.status.notin_(exclude_status))
        by_status = {str(st): int(n) for st, n in session.execute(stmt).all()}
        nothing_due = sum(int(n) for _st, n in session.execute(stmt.where(whole_case_no_support_due_sql())).all())
    return {
        "total_current": sum(by_status.values()),
        "status_counts_current": by_status,
        # Part of the total: every line has no support due, so no decision or money waits on it.
        "no_support_due_current": nothing_due,
    }


@router.post("/cases", status_code=201)
def create_case(
    body: CaseCreate,
    user: dict = Depends(_require_cpor_planner),
):
    actor = _actor(user)
    tenant_id = tenant_id_from_user(user)
    try:
        promotion_type = require_promotion_type(tenant_id, body.promotion_type)
        channel = require_channel(tenant_id, body.channel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.window_end < body.window_start:
        raise HTTPException(status_code=400, detail="window_end must be >= window_start")
    fx_mode = (body.fx_mode or "booked").strip().lower() or "booked"
    if fx_mode not in FX_MODES:
        raise HTTPException(status_code=400, detail=f"fx_mode must be one of: {sorted(FX_MODES)}")
    currency_code = (body.currency_code or "").strip().upper() or tenant_currency_code(tenant_id)
    if not currency_code:
        raise HTTPException(status_code=400, detail="currency_not_configured")
    with SessionLocal() as session:
        cust = session.get(DimCustomer, body.customer_id)
        if not cust:
            raise HTTPException(status_code=400, detail=f"Unknown customer_id={body.customer_id}")
        if (getattr(cust, "tenant_id", None) or "default") != tenant_id_from_user(user):
            raise HTTPException(status_code=400, detail=f"Unknown customer_id={body.customer_id}")
        code = (body.case_code or "").strip() or _generate_case_code(session)
        case = CporCase(
            case_code=code,
            case_name=(body.case_name or "").strip() or None,
            tenant_id=tenant_id,
            customer_id=body.customer_id,
            promotion_type=promotion_type,
            window_start=body.window_start,
            window_end=body.window_end,
            status="draft",
            roe_snapshot=body.roe_snapshot,
            fx_mode=fx_mode,
            currency_code=currency_code,
            channel=channel,
            notes=body.notes,
            created_by=actor,
            export_version=1,
            workflow_status="draft",
        )
        session.add(case)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            raise HTTPException(status_code=409, detail="case_code already exists")
        apply_create_fx(
            session,
            case,
            actor=actor,
            proposed_override=body.fx_proposed_rate,
            explicit_roe=body.roe_snapshot,
        )
        _record_event(
            session, case_id=case.id, event_type="created", actor=actor, payload={"case_code": code}, user=user
        )
        session.commit()
        session.refresh(case)
        return _case_json(case, customer=cust, lines=[], include_lines=True)


@router.get("/cases/{case_id}")
def get_case(case_id: int, user: dict = Depends(get_current_user)):
    with SessionLocal() as session:
        case = _load_case(session, case_id, user=user)
        return _case_detail(session, case)


@router.get("/cases/{case_id}/margin")
def get_case_margin(case_id: int, user: dict = Depends(get_current_user)):
    """N-0080: margin vs PM controlled cost per line, with DAP and landed cost beside it. Read-only."""
    with SessionLocal() as session:
        case = _load_case(session, case_id, user=user)
        return build_case_margin(session, case)


@router.patch("/cases/{case_id}")
def patch_case(
    case_id: int,
    body: CasePatch,
    user: dict = Depends(_require_cpor_planner),
):
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        if case.status not in EDITABLE_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Case header not editable in status={case.status}; allowed={sorted(EDITABLE_STATUSES)}",
            )
        data = body.model_dump(exclude_unset=True)
        if not data:
            raise HTTPException(status_code=400, detail="No fields to update")
        if "promotion_type" in data:
            try:
                data["promotion_type"] = require_promotion_type(
                    case.tenant_id or tenant_id_from_user(user), data["promotion_type"]
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if "fx_mode" in data:
            mode = (data["fx_mode"] or "").strip().lower() if data["fx_mode"] is not None else None
            if mode is not None and mode not in FX_MODES:
                raise HTTPException(status_code=400, detail=f"fx_mode must be one of: {sorted(FX_MODES)}")
            data["fx_mode"] = mode
        if "fx_proposed_rate" in data:
            proposed_val = data.pop("fx_proposed_rate")
            if proposed_val is not None and not set_proposed(
                case, float(proposed_val), actor, source=SOURCE_OPERATOR
            ):
                raise HTTPException(status_code=400, detail="fx_proposed_rate must be a positive number")
        override_reason = (data.pop("fx_override_reason", None) or "").strip()
        if "roe_snapshot" in data and not fx_declared(case):
            roe_val = data.pop("roe_snapshot")
            if roe_val is not None and not set_proposed(case, float(roe_val), actor, source=SOURCE_OPERATOR):
                raise HTTPException(status_code=400, detail="roe_snapshot must be a positive number")
        if "roe_snapshot" in data:
            new_roe = data.pop("roe_snapshot")
            if new_roe is None or float(new_roe) <= 0:
                raise HTTPException(status_code=400, detail="roe_snapshot must be a positive number")
            if abs(float(new_roe) - float(case.roe_snapshot)) >= 1e-6:
                if not override_reason:
                    raise HTTPException(
                        status_code=400,
                        detail="Changing a booked rate is a manual override and needs fx_override_reason",
                    )
                old_rate = float(case.roe_snapshot)
                book_rate(
                    case, float(new_roe), actor, source=BOOKED_OVERRIDE, reason=override_reason
                )
                _record_event(
                    session,
                    case_id=case.id,
                    event_type="fx_override",
                    actor=actor,
                    payload={"from": old_rate, "to": float(new_roe), "reason": override_reason},
                    user=user,
                )
                data["roe_snapshot"] = float(new_roe)
        roe_changed = "roe_snapshot" in data
        fx_mode_changed = "fx_mode" in data
        old_window = (case.window_start, case.window_end)
        for k, v in data.items():
            setattr(case, k, v)
        if case.window_start is None or case.window_end is None:
            raise HTTPException(status_code=400, detail="window_start and window_end are required")
        if case.window_end < case.window_start:
            raise HTTPException(status_code=400, detail="window_end must be >= window_start")
        # Draft/rejected only (EDITABLE_STATUSES): lines on the case window follow it.
        follow_case_window(
            session,
            case.id,
            old_start=old_window[0],
            old_end=old_window[1],
            new_start=case.window_start,
            new_end=case.window_end,
        )
        if fx_declared(case) and not fx_mode_valid(case):
            raise HTTPException(
                status_code=400,
                detail="fx_mode (booked or floating) required when ROE is declared",
            )
        if fx_declared(case) and fx_mode_valid(case) and (roe_changed or fx_mode_changed):
            case.fx_declared_at = datetime.now(timezone.utc)
            case.fx_declared_by = actor
        session.add(case)
        _record_event(session, case_id=case.id, event_type="case_patched", actor=actor, payload=data, user=user)
        recompute_report = None
        if roe_changed:
            recompute_report = recompute_case(session, case, actor=actor, changed_input={RATE})
        session.commit()
        session.refresh(case)
        out = _case_detail(session, case)
        if recompute_report:
            out["recompute"] = recompute_report
        return out


@router.post("/cases/{case_id}/intelligence-exclude")
def set_intelligence_exclude(
    case_id: int,
    body: IntelligenceExcludeBody,
    user: dict = Depends(_require_cpor_planner),
):
    """Toggle intelligence exclusion. Never blocks settle. Requires confirm=true."""
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="confirm=true is required — intelligence exclusion is never silent",
        )
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id, user)
        if not body.exclude and (case.origin or "") == STOCK_ACTION_ORIGIN:
            raise HTTPException(
                status_code=409,
                detail=(
                    "stock_action_case_stays_excluded — a Move or Return case is logistics, "
                    "not a support claim, so it cannot join commercial intelligence"
                ),
            )
        case.intelligence_exclude = bool(body.exclude)
        session.add(case)
        _record_event(
            session,
            case_id=case.id,
            event_type="intelligence_exclude",
            actor=actor,
            payload={"exclude": bool(body.exclude)},
            user=user,
        )
        session.commit()
        return {
            "id": case.id,
            "case_code": case.case_code,
            "intelligence_exclude": bool(case.intelligence_exclude),
        }


# --- supersession (BACKLOG-138) ----------------------------------------------


@router.post("/cases/{case_id}/supersede/preview")
def preview_supersede_case(
    case_id: int,
    body: SupersedePreviewBody,
    user: dict = Depends(_require_cpor_planner),
):
    """What superseding this case by ``winner_case_id`` would do. No writes."""
    with SessionLocal() as session:
        loser = _load_case(session, case_id, user)
        winner = _load_case(session, int(body.winner_case_id), user)
        return preview_case_supersession(session, loser=loser, winner=winner)


@router.post("/cases/{case_id}/supersede")
def supersede_case_endpoint(
    case_id: int,
    body: SupersedeBody,
    user: dict = Depends(_require_cpor_planner),
):
    """Soft-supersede this case by ``winner_case_id``. Requires confirm=true; 409 on blockers."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm=true is required — supersession is never silent")
    actor = _actor(user)
    with SessionLocal() as session:
        loser = _load_case(session, case_id, user)
        winner = _load_case(session, int(body.winner_case_id), user)
        preview = preview_case_supersession(session, loser=loser, winner=winner)
        if preview["blockers"]:
            raise HTTPException(
                status_code=409,
                detail={"code": "supersede_blocked", "message": "Supersession refused", **preview},
            )
        result = supersede_case(
            session,
            loser=loser,
            winner=winner,
            actor=actor,
            reason=body.reason,
            actor_trail=_actor_trail(user),
        )
        session.commit()
        session.refresh(loser)
        with account_view():
            out = _case_json(loser, customers=load_case_customers(session, [loser])[int(loser.id)])
        out["supersession"] = result
        return out


@router.post("/cases/{case_id}/supersede/restore")
def restore_supersede_case(
    case_id: int,
    body: SupersedeRestoreBody,
    user: dict = Depends(_require_cpor_planner),
):
    """Clear ``superseded_by_case_id`` (soft reversal). Requires confirm=true."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm=true is required — restore is never silent")
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id, user)
        result = restore_case_supersession(
            session, case=case, actor=actor, reason=body.reason, actor_trail=_actor_trail(user)
        )
        session.commit()
        session.refresh(case)
        with account_view():
            out = _case_json(case, customers=load_case_customers(session, [case])[int(case.id)])
        out["supersession"] = result
        return out


# --- lines -------------------------------------------------------------------


@router.post("/cases/{case_id}/lines", status_code=201)
def create_line(
    case_id: int,
    body: LineCreate,
    user: dict = Depends(_require_cpor_planner),
):
    actor = _actor(user)
    from app.services.commercial_tenant_profile import configured_vat_rate_pct

    vat_rate = body.vat_rate
    if vat_rate is None:
        vat_rate = configured_vat_rate_pct(tenant_id_from_user(user))
    if vat_rate is None:
        raise HTTPException(status_code=400, detail="vat_rate_not_configured")
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        if case.status not in EDITABLE_STATUSES and case.status not in {"proposed", "approved", "active"}:
            # allow line edits in draft/rejected primarily; also active for estimate tweaks is U5 territory —
            # keep to editable for U3
            if case.status not in EDITABLE_STATUSES:
                raise HTTPException(status_code=409, detail=f"Lines not editable in status={case.status}")
        prod = session.get(DimProduct, body.product_id)
        if not prod:
            raise HTTPException(status_code=400, detail=f"Unknown product_id={body.product_id}")

        customer_id = body.customer_id if body.customer_id is not None else int(case.customer_id)
        on_case = {c["customer_id"] for c in load_case_customers(session, [case])[int(case.id)]}
        if customer_id not in on_case | {int(case.customer_id)}:
            raise HTTPException(status_code=400, detail=f"customer_id={customer_id} is not on this case")

        margin = body.dealer_margin_pct
        margin_source = "manual_override"
        if margin is None:
            default_m, src = resolve_default_margin(session, customer_id)
            if default_m is None:
                raise HTTPException(
                    status_code=400,
                    detail="No dealer_margin_pct provided and no commercial_customer_term default",
                )
            margin = float(default_m)
            margin_source = src or "customer_default"

        as_of = case.created_at.date() if case.created_at else date.today()
        cost_basis = body.cost_basis
        cost_source = body.cost_source
        cost_evidence: dict | None = None

        if cost_basis is not None and (cost_source == "manual" or body.accept_cost_suggestion is False):
            sug = suggest_cost_basis(
                session,
                customer_id=customer_id,
                product_id=body.product_id,
                as_of=as_of,
                exclude_case_id=case.id,
                manual_cost=cost_basis,
            )
            cost_source = "manual"
            cost_evidence = {**sug.evidence, "flags": sug.flags}
        elif body.accept_cost_suggestion:
            sug = suggest_cost_basis(
                session,
                customer_id=customer_id,
                product_id=body.product_id,
                as_of=as_of,
                exclude_case_id=case.id,
                manual_cost=cost_basis if cost_source == "manual" else None,
            )
            if cost_basis is None and sug.cost_basis is not None:
                cost_basis = float(sug.cost_basis)
                cost_source = sug.cost_source
            cost_evidence = {**sug.evidence, "flags": sug.flags}
            if cost_basis is None:
                cost_evidence = cost_evidence or {"flags": ["no_cost_evidence"]}

        line = CporCaseLine(
            case_id=case.id,
            customer_id=customer_id,
            product_id=body.product_id,
            distributor_id=body.distributor_id,
            pod_quarter=body.pod_quarter,
            srp=body.srp,
            vat_rate=vat_rate,
            dealer_margin_pct=margin,
            margin_source=margin_source,
            cost_basis=cost_basis,
            cost_source=cost_source,
            cost_evidence_json=cost_evidence,
            estimate_qty=body.estimate_qty,
            cap_qty=body.cap_qty,
            soh_snapshot=body.soh_snapshot,
            remark=body.remark,
        )
        line.window_start, line.window_end = default_line_window(case)
        session.add(line)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            raise HTTPException(
                status_code=409,
                detail="Line grain conflict (case × product × distributor × pod_quarter × window_start must be unique)",
            )
        rep = recompute_case_line(session, line, case=case, actor=actor, write_event=False)
        _record_event(
            session,
            case_id=case.id,
            event_type="line_created",
            actor=actor,
            payload={"line_id": line.id, "recompute_flags": rep["flags"]},
            user=user,
        )
        session.commit()
        session.refresh(line)
        return _line_json(
            line, prod, _customer_name(session, line), claims_back=claims_back_negative_support(case.tenant_id)
        )


@router.patch("/cases/{case_id}/lines/{line_id}")
def patch_line(
    case_id: int,
    line_id: int,
    body: LinePatch,
    user: dict = Depends(_require_cpor_planner),
):
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        if case.status not in EDITABLE_STATUSES:
            raise HTTPException(status_code=409, detail=f"Lines not editable in status={case.status}")
        line = _load_line(session, case, line_id)
        data = body.model_dump(exclude_unset=True)
        if not data:
            raise HTTPException(status_code=400, detail="No fields to update")
        changed_input = changed_inputs(line, data)
        if "dealer_margin_pct" in data:
            line.margin_source = "manual_override"
        if "cost_basis" in data:
            line.cost_source = data.get("cost_source") or "manual"
            sug = suggest_cost_basis(
                session,
                customer_id=line_customer_id(line, case),
                product_id=line.product_id,
                as_of=case.created_at.date() if case.created_at else date.today(),
                exclude_case_id=case.id,
                manual_cost=data["cost_basis"],
            )
            from app.services.store_dc.rules import keep_stock_action_evidence

            line.cost_evidence_json = keep_stock_action_evidence(
                line.cost_evidence_json, {**sug.evidence, "flags": sug.flags}
            )
        for k, v in data.items():
            if k == "cost_source" and "cost_basis" in data:
                continue
            setattr(line, k, v)
        mark_given(line, {SRP, MARGIN} & set(data))
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            raise HTTPException(status_code=409, detail="Line grain conflict")
        rep = recompute_case_line(
            session,
            line,
            case=case,
            actor=actor,
            write_event=False,
            changed_input=changed_input,
        )
        _record_event(
            session,
            case_id=case.id,
            event_type="line_patched",
            actor=actor,
            payload={"line_id": line.id, "fields": list(data.keys()), "flags": rep["flags"]},
            user=user,
        )
        session.commit()
        session.refresh(line)
        prod = session.get(DimProduct, line.product_id)
        return _line_json(
            line, prod, _customer_name(session, line), claims_back=claims_back_negative_support(case.tenant_id)
        )


@router.get("/cases/{case_id}/cip-quantities")
def get_cip_quantities(case_id: int, user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Suggested line quantities from the customer's sell-through run rate and cover. No write."""
    with SessionLocal() as session:
        case = _load_case(session, case_id, user)
        try:
            return preview_cip_quantities(
                session, case_id=int(case.id), tenant_id=tenant_id_from_user(user)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/cases/{case_id}/cip-quantities")
def post_cip_quantities(case_id: int, user: dict = Depends(_require_cpor_planner)) -> dict[str, Any]:
    """Fill empty estimates from the suggestion. A typed quantity is kept. Flags never block."""
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id, user)
        if case.status not in EDITABLE_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Lines not editable in status={case.status}",
            )
        try:
            result = apply_cip_quantities(
                session, case, tenant_id=tenant_id_from_user(user)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _record_event(
            session,
            case_id=case.id,
            event_type="cip_quantities_applied",
            actor=actor,
            payload={
                "line_count": len(result.get("lines") or []),
                "kept_line_ids": [row["line_id"] for row in result.get("kept") or []],
                "blocks": False,
            },
            user=user,
        )
        session.commit()
        return result


def _void_or_restore(case_id: int, line_id: int, user: dict, change: Any) -> dict[str, Any]:
    with SessionLocal() as session:
        case = _load_case(session, case_id, user)
        line = get_line(session, case, line_id)
        if line is None or not line_visible(line):
            raise HTTPException(status_code=404, detail="Line not found")
        try:
            change(session, case, line)
        except LineVoidRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return _case_detail(session, case)


@router.post("/cases/{case_id}/lines/{line_id}/void")
def void_case_line(
    case_id: int,
    line_id: int,
    body: VoidLineBody,
    user: dict = Depends(_require_cpor_planner),
):
    """Take a line out. It counts nowhere, keeps its figures, and shows who, when and why."""
    return _void_or_restore(
        case_id,
        line_id,
        user,
        lambda session, case, line: void_line(
            session, case, line, reason=body.reason, actor=_actor(user), trail=_actor_trail(user)
        ),
    )


@router.post("/cases/{case_id}/lines/{line_id}/restore")
def restore_case_line(
    case_id: int,
    line_id: int,
    body: RestoreLineBody | None = None,
    user: dict = Depends(_require_cpor_planner),
):
    """Put a voided line back with the figures it had."""
    return _void_or_restore(
        case_id,
        line_id,
        user,
        lambda session, case, line: restore_line(
            session, case, line, reason=body.reason if body else None, actor=_actor(user), trail=_actor_trail(user)
        ),
    )


@router.post("/cases/{case_id}/lines/{line_id}/split-layers", status_code=201)
def split_layers(
    case_id: int,
    line_id: int,
    body: LayerSplitBody,
    user: dict = Depends(_require_cpor_planner),
):
    """Clone a line into explicit POD-quarter layers (no FIFO fabrication)."""
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        if case.status not in EDITABLE_STATUSES:
            raise HTTPException(status_code=409, detail=f"Lines not editable in status={case.status}")
        src = _load_line(session, case, line_id)
        created = []
        for layer in body.layers:
            pq = layer.get("pod_quarter")
            if not pq:
                raise HTTPException(status_code=400, detail="Each layer requires pod_quarter")
            new_line = CporCaseLine(
                case_id=case.id,
                customer_id=src.customer_id,
                split_no=src.split_no,
                product_id=src.product_id,
                distributor_id=layer.get("distributor_id", src.distributor_id),
                pod_quarter=str(pq),
                srp=src.srp,
                vat_rate=src.vat_rate,
                dealer_margin_pct=src.dealer_margin_pct,
                margin_source=src.margin_source,
                cost_basis=layer.get("cost_basis", src.cost_basis),
                cost_source=src.cost_source if layer.get("cost_basis") is None else "manual",
                cost_evidence_json=src.cost_evidence_json,
                estimate_qty=layer.get("estimate_qty", src.estimate_qty),
                cap_qty=src.cap_qty,
                soh_snapshot=layer.get("soh_snapshot", src.soh_snapshot),
                remark=src.remark,
                window_start=src.window_start,
                window_end=src.window_end,
                source_snapshot_json=split_file_marks(src),
            )
            if new_line.source_snapshot_json is not None or float(src.support_unit or 0) < 0:
                # No waterfall for this layer: it keeps the file's figures per unit.
                new_line.dealer_price = src.dealer_price
                new_line.support_unit = src.support_unit
            session.add(new_line)
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                raise HTTPException(status_code=409, detail=f"Layer grain conflict for pod_quarter={pq}")
            # A new line: every figure is worked out, and with its own cost also the support per unit.
            recompute_case_line(
                session,
                new_line,
                case=case,
                write_event=False,
                changed_input={"estimate_qty", RATE} | ({"cost_basis"} if layer.get("cost_basis") is not None else set()),
            )
            created.append(new_line)
        # Soft-void source after split
        src.estimate_qty = 0
        src.remark = (src.remark or "") + " [split into layers]"
        recompute_case_line(session, src, case=case, write_event=False, changed_input={"estimate_qty"})
        _record_event(
            session,
            case_id=case.id,
            event_type="line_split_layers",
            actor=actor,
            payload={"source_line_id": src.id, "new_line_ids": [l.id for l in created]},
            user=user,
        )
        session.commit()
        prod = session.get(DimProduct, src.product_id)
        claims_back = claims_back_negative_support(case.tenant_id)
        return {
            "source": _line_json(src, prod, claims_back=claims_back),
            "layers": [_line_json(l, prod, claims_back=claims_back) for l in created],
        }


# --- utilities ---------------------------------------------------------------


@router.post("/cases/{case_id}/recompute")
def recompute(case_id: int, user: dict = Depends(_require_cpor_planner)):
    actor = _actor(user)
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        report = recompute_case(session, case, actor=actor)
        session.commit()
        return report


@router.get("/cases/{case_id}/lines/{line_id}/cost-suggest")
def cost_suggest(case_id: int, line_id: int):
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        line = _load_line(session, case, line_id)
        customer_id = line_customer_id(line, case)
        as_of = case.created_at.date() if case.created_at else date.today()
        sug = suggest_sellthrough_mac(
            session,
            customer_id=customer_id,
            product_id=line.product_id,
            tenant_id=case.tenant_id or "default",
        )
        apply_mac_vat, mac_vat = resolve_stored_mac_vat(
            session,
            cost_source=line.cost_source,
            cost_evidence=line.cost_evidence_json,
            cost_basis=line.cost_basis,
            customer_id=customer_id,
            product_id=line.product_id,
            as_of=as_of,
        )
        # A CST-sourced cost is still the raw file amount. A manual cost stays as entered.
        mac_vat_arg = {"derived_mac_vat": mac_vat} if apply_mac_vat else {}
        return {
            "line_id": line.id,
            "cost_basis": float(sug.cost_basis) if sug.cost_basis is not None else None,
            "cost_source": sug.cost_source,
            "evidence": sug.evidence,
            "flags": sug.flags,
            "stored_cost_basis": float(line.cost_basis) if line.cost_basis is not None else None,
            "drift": detect_cost_basis_drift(line.cost_basis, sug),
            "intake_weighted": _cost_suggestion_json(sug),
            "intake_weighted_drift": detect_cost_basis_drift(line.cost_basis, sug),
            # D-062 check on stored cost: customer SOH from CST (BACKLOG-135), never an input.
            "soh_check": customer_soh_check(
                session,
                customer_id=customer_id,
                product_id=line.product_id,
                as_of=as_of,
                derived_mac=line.cost_basis,
                tenant_id=case.tenant_id or "default",
                **mac_vat_arg,
            ),
        }


@router.get("/cases/{case_id}/events")
def list_events(case_id: int):
    with SessionLocal() as session:
        _load_case(session, case_id)
        # An event may name another customer's lines or figures: then its details stay out.
        hidden = bool(cases_with_hidden_lines(session, [case_id]))
        rows = session.scalars(
            select(CporCaseEvent).where(CporCaseEvent.case_id == case_id).order_by(CporCaseEvent.id.asc())
        ).all()
        return [
            {
                "id": e.id,
                "case_id": e.case_id,
                "event_type": e.event_type,
                "actor": e.actor,
                "payload_json": None if hidden else e.payload_json,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in rows
        ]


@router.get("/cases/{case_id}/pivot")
def case_pivot(case_id: int):
    """POD quarter × product_line → Ttl Support USD (sum of support_usd * estimate_qty)."""
    with SessionLocal() as session:
        case = _load_case(session, case_id)
        lines = list(session.scalars(select(CporCaseLine).where(CporCaseLine.case_id == case.id)).all())
        pmap = _products_map(session, [int(l.product_id) for l in lines])
        return build_case_pivot(session, case, lines, pmap)


# --- lifecycle ---------------------------------------------------------------


@router.post("/cases/{case_id}/transition")
def transition_case(
    case_id: int,
    body: TransitionBody,
    user: dict = Depends(_require_cpor_planner),
):
    actor = _actor(user)
    action = body.action.strip().lower()
    if action not in LIFECYCLE_ACTIONS:
        raise HTTPException(status_code=400, detail=f"Unknown action; allowed={sorted(LIFECYCLE_ACTIONS)}")
    if action == "reject" and not (body.comment and body.comment.strip()):
        raise HTTPException(status_code=400, detail="reject requires comment")

    with SessionLocal() as session:
        case = _load_case(session, case_id)
        if not can_transition(case.status, action):
            raise HTTPException(
                status_code=409,
                detail={
                    "message": f"Illegal transition {case.status} --{action}-->",
                    "current": case.status,
                    "action": action,
                    "allowed_next": allowed_next(case.status),
                    "allowed_actions": [a for a, t in LIFECYCLE_ACTIONS.items() if can_transition(case.status, a)],
                },
            )
        from app.services.cpor.lifecycle import STOCK_ACTION_ALLOWED_ACTIONS, support_step_refused

        if support_step_refused(getattr(case, "origin", None), action):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "not_a_support_claim",
                    "message": (
                        "A move or return is a stock action, not a support claim. "
                        "It can only be cancelled."
                    ),
                    "current": case.status,
                    "action": action,
                    "allowed_actions": sorted(
                        a for a in STOCK_ACTION_ALLOWED_ACTIONS if can_transition(case.status, a)
                    ),
                },
            )

        drifts: list[dict] = []
        end_reconciliation: dict | None = None
        end_gap: str | None = None
        end_reason: str | None = None
        now = datetime.now(timezone.utc)
        from_status = case.status
        new_status = target_status(action)

        from app.services.cpor.budget_reapproval import (
            apply_reapproval_flag,
            evaluate_money_position,
        )

        if action in ("propose", "resend"):
            # Include this case in committed draw once it becomes proposed.
            pos = evaluate_money_position(session, case_id=case.id, include_this_case=True)
            apply_reapproval_flag(session, case, money_over=bool(pos.get("money_over")))

        if action == "approve":
            pos = evaluate_money_position(session, case_id=case.id, include_this_case=True)
            apply_reapproval_flag(session, case, money_over=bool(pos.get("money_over")))
            # Caps flag and never block. The flag stays on the case for the operator.

        if action == "propose":
            case.status = "proposed"
            case.submitted_at = now
            case.last_comment = None
        elif action == "approve":
            case.status = "approved"
            case.decided_at = now
            case.decided_by = actor
            case.last_comment = None
            case.needs_reapproval = False
            try:
                fx_outcome = book_on_approve(
                    session, case, actor=actor, override=body.fx_rate, reason=body.fx_rate_reason
                )
            except FxOverrideReasonRequired as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            except FxRateFixed as exc:
                raise HTTPException(status_code=409, detail=str(exc))
            _record_event(
                session,
                case_id=case.id,
                event_type="fx_booked",
                actor=actor,
                payload={"fx_date": case_rate_date().isoformat(), **fx_outcome.as_json()},
                user=user,
            )
            drifts = _run_drift_check(session, case, actor, user)
        elif action == "reject":
            case.status = "rejected"
            case.decided_at = now
            case.decided_by = actor
            case.last_comment = body.comment
        elif action == "resend":
            case.status = "proposed"
            case.export_version = int(case.export_version or 1) + 1
            case.submitted_at = now
            case.decided_at = None
            case.decided_by = None
            case.last_comment = None
        elif action == "activate":
            case.status = "active"
            drifts = _run_drift_check(session, case, actor, user)
        elif action == "end":
            from app.services.cpor import promotion_type_vocab as vocab
            from app.services.cpor.close_for_review import reconcile_case_window, sales_window_gap

            reason = (body.comment or "").strip()
            if vocab.promotion_family(case.promotion_type) == vocab.CUSTOMER_SELL_THROUGH:
                end_reconciliation = reconcile_case_window(session, case)
                gap = sales_window_gap(end_reconciliation)
                # Warren, 27 Nov: ending before sales cover the window is allowed.
                # The reason is required, the actor is the event actor, and the gap
                # flag stays on this event for settlement.
                if gap and not reason:
                    raise HTTPException(
                        status_code=400,
                        detail={
                            "code": "end_reason_required",
                            "message": "Ending this promotion before sales cover the window requires a reason.",
                            "flag": gap,
                        },
                    )
                if gap:
                    case.last_comment = reason
                    end_gap = gap
                    end_reason = reason
            case.status = "ended"
        elif action == "settle":
            if settle_fx_blocked(case):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "fx_blocked",
                        "message": "Settle refused: declare positive ROE and fx_mode (booked or floating) before settling.",
                        "missing_roe": case_missing_roe(case),
                        "fx_mode": getattr(case, "fx_mode", None),
                        "fx_basis_line": build_settle_readiness(
                            case,
                            claim_row_count=load_claim_counts_by_case_id(session, [case.id]).get(int(case.id), 0),
                            open_assumption_count=0,
                        ).get("fx_basis_line"),
                    },
                )
            case.status = "settled"
            case.decided_by = actor
            case.decided_at = now
        elif action == "cancel":
            case.status = "cancelled"

        # BACKLOG-139: one projection for every transition (activate/end/settle/cancel used to leave it stale).
        case.workflow_status = workflow_status_for(case.status)
        session.add(case)
        if action in {"approve", "cancel", "settle"}:
            from app.services.budget_ledger import apply_case_transition

            apply_case_transition(session, case, action, actor=actor)
        _record_event(
            session,
            case_id=case.id,
            event_type=f"transition_{action}",
            actor=actor,
            payload={
                "from": from_status,
                "to": new_status,
                "action": action,
                "comment": body.comment,
                "export_version": case.export_version,
                "drifts": drifts,
                "confirm_over_budget_reapproval": body.confirm_over_budget_reapproval,
                "needs_reapproval": bool(case.needs_reapproval),
                "fx_rate": body.fx_rate,
                "roe_snapshot": float(case.roe_snapshot) if case.roe_snapshot is not None else None,
                **(
                    {"trigger": "manual", "reconciliation": end_reconciliation}
                    if end_reconciliation
                    else {}
                ),
                **(
                    {"sales_window_gap": end_gap, "reason": end_reason, "actor": actor}
                    if end_gap
                    else {}
                ),
            },
            user=user,
        )
        # Fix payload 'from' — we already mutated status; re-read from event is fine for U3
        session.commit()
        session.refresh(case)
        out = _case_detail(session, case)
        out["drifts"] = drifts
        out["budget_gate"] = evaluate_money_position(session, case_id=case.id, include_this_case=True)
        return out


def tenant_profile_hard_enforce() -> bool:
    from app.services import commercial_tenant_profile as tenant_profile

    return bool(tenant_profile.HARD_ENFORCE_BUDGET)


@router.get("/settlement/book")
def cpor_settlement_book(user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """NS-4 book read model: regime totals, shape segments, concentration."""
    with SessionLocal() as session:
        return build_settlement_book_read_model(session, tenant_id=tenant_id_from_user(user))


@router.get("/intelligence/portfolio")
def cpor_portfolio_intelligence() -> dict[str, Any]:
    """A2-U1: support spend, delivery rate, support per unit sold (USD + ZAR display).

    Also includes BACKLOG-089 incremental unit cost summary (FLAG when baseline weak).
    """
    with SessionLocal() as session:
        return build_portfolio_intelligence(session)


@router.get("/intelligence/incremental-unit-cost")
def cpor_incremental_unit_cost() -> dict[str, Any]:
    """BACKLOG-089: cost per incremental unit vs sell-through baseline (null when weak)."""
    from app.services.cpor.incremental_unit_cost import build_portfolio_incremental_summary

    with SessionLocal() as session:
        return build_portfolio_incremental_summary(session)


@router.get("/intelligence/norms")
def cpor_support_norms(
    trailing_quarters: int | None = Query(default=None, ge=1, le=16),
) -> dict[str, Any]:
    """A2-04: trailing-quarter support norms (absolute USD/ZAR + % of SRP)."""
    with SessionLocal() as session:
        return build_support_norms(session, trailing_quarters=trailing_quarters)


@router.get("/intelligence/comparable-cases")
def cpor_comparable_cases(
    case_id: int = Query(..., ge=1),
    limit: int = Query(25, ge=1, le=200),
) -> dict[str, Any]:
    """A2-05: ranked comparable cases (customer → BU → promo → quarter → volume)."""
    with SessionLocal() as session:
        return build_comparable_cases(session, case_id=case_id, limit=limit)


@router.get("/intelligence/support-bias")
def cpor_support_bias(
    period_start: date | None = Query(default=None),
    period_end: date | None = Query(default=None),
    customer_id: int | None = Query(default=None, ge=1),
    case_id: int | None = Query(default=None, ge=1),
    limit_cases: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    """A1-09: planned campaign reservation (derived_from_profit) vs actual CPOR support USD."""
    with SessionLocal() as session:
        return build_support_bias(
            session,
            period_start=period_start,
            period_end=period_end,
            customer_id=customer_id,
            case_id=case_id,
            limit_cases=limit_cases,
        )


@router.get("/cases/{case_id}/promo-load-recon")
def cpor_promo_load_recon(case_id: int) -> dict[str, Any]:
    """BACKLOG-093: CST vs approved case terms (promo load). Not settlement claim recon."""
    with SessionLocal() as session:
        _load_case(session, case_id)
        try:
            return build_promo_load_recon(session, case_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/cases/{case_id}/payment-recon")
def cpor_payment_recon(
    case_id: int,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """BACKLOG-092: paid vs owed. Owed = line ttl_support; paid = mapped evidence."""
    with SessionLocal() as session:
        case = _load_case(session, case_id, user)
        customers = load_case_customers(session, [case])[int(case.id)]
        recon = load_payment_recon_by_case_id(
            session, [case], customers={case.customer_id: shown_as_customer(customers)}
        )
        return recon[case.id]


def _plan_window(start: date | None, end: date | None) -> tuple[date, date] | None:
    """Both dates or neither. Without them the planner uses the quarter and says so."""
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise HTTPException(status_code=400, detail="Give both a start and an end date")
    if end < start:
        raise HTTPException(status_code=400, detail="window_end must be >= window_start")
    return start, end


@router.get("/intelligence/promo-plan-draft")
def cpor_promo_plan_draft(
    seed_case_id: int | None = Query(default=None, ge=1),
    product_id: int | None = Query(default=None),
    customer_id: int | None = Query(default=None),
    planned_support_usd: float | None = Query(default=None, ge=0),
    planned_revenue_usd: float | None = Query(default=None, ge=0),
    period_label: str | None = Query(default=None),
    horizon_weeks: int = Query(default=13, ge=1, le=52),
    comparable_limit: int = Query(default=10, ge=1, le=50),
    window_start: date | None = Query(default=None),
    window_end: date | None = Query(default=None),
    promotion_type: str | None = Query(default=None),
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Compose a promo plan: seed case (B4) or customer_id + period_label.

    Price, cost, stock and run rate come from the customer's own sell-through. A figure it does
    not carry is ``null`` with a reason in each line's ``missing``. Each line's ``intelligence``
    holds the suggested price and quantity with ranges and evidence. ``comparable_limit`` is
    accepted and unused.
    """
    plan_window = _plan_window(window_start, window_end)
    with SessionLocal() as session:
        try:
            return build_promo_plan_draft(
                session,
                seed_case_id=seed_case_id,
                product_id=product_id,
                customer_id=customer_id,
                planned_support_usd=planned_support_usd,
                planned_revenue_usd=planned_revenue_usd,
                period_label=period_label,
                horizon_weeks=horizon_weeks,
                comparable_limit=comparable_limit,
                tenant_id=tenant_id_from_user(user),
                plan_window=plan_window,
                promotion_type=promotion_type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


class PromoPlanDraftLineSpec(BaseModel):
    product_id: int = Field(ge=1)
    distributor_id: int | None = None
    pod_quarter: str | None = None
    srp: float | None = None
    estimate_qty: float | None = None
    cover_override: float | None = Field(default=None, ge=0, le=52)
    seed_line_id: int | None = None


class PromoPlanRecomputeBody(BaseModel):
    seed_case_id: int | None = Field(default=None, ge=1)
    product_id: int | None = None
    customer_id: int | None = None
    planned_support_usd: float | None = Field(default=None, ge=0)
    planned_revenue_usd: float | None = Field(default=None, ge=0)
    period_label: str | None = None
    horizon_weeks: int = Field(default=13, ge=1, le=52)
    comparable_limit: int = Field(default=10, ge=1, le=50)
    window_start: date | None = None
    window_end: date | None = None
    promotion_type: str | None = None
    lines: list[PromoPlanDraftLineSpec] = Field(default_factory=list)


@router.post("/intelligence/promo-plan-draft/recompute")
def cpor_promo_plan_recompute(
    body: PromoPlanRecomputeBody,
    user: dict = Depends(_require_cpor_planner),
) -> dict[str, Any]:
    """Recompute per-line suggestions for the given identities. Dirty merge is client-owned (D-052)."""
    plan_window = _plan_window(body.window_start, body.window_end)
    with SessionLocal() as session:
        try:
            return build_promo_plan_draft(
                session,
                seed_case_id=body.seed_case_id,
                product_id=body.product_id,
                customer_id=body.customer_id,
                planned_support_usd=body.planned_support_usd,
                planned_revenue_usd=body.planned_revenue_usd,
                period_label=body.period_label,
                horizon_weeks=body.horizon_weeks,
                comparable_limit=body.comparable_limit,
                line_specs=[row.model_dump() for row in body.lines] if body.lines else None,
                tenant_id=tenant_id_from_user(user),
                plan_window=plan_window,
                promotion_type=body.promotion_type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


class PromoPlanCreateLineBody(BaseModel):
    product_id: int = Field(ge=1)
    distributor_id: int | None = None
    srp: float = Field(gt=0)
    estimate_qty: float = Field(gt=0)
    cost_basis: float | None = None
    cost_source: str | None = None
    pod_quarter: str | None = None
    cover_override: float | None = Field(default=None, ge=0, le=52)
    dirty_fields: list[str] = Field(default_factory=list)
    seed_line_id: int | None = None


class PromoPlanCreateFromDraftBody(BaseModel):
    seed_case_id: int | None = Field(default=None, ge=1)
    customer_id: int | None = None
    promotion_type: str | None = None
    channel: str | None = None
    product_id: int | None = None
    period_label: str | None = None
    planned_support_usd: float | None = Field(default=None, ge=0)
    planned_revenue_usd: float | None = Field(default=None, ge=0)
    horizon_weeks: int = Field(default=13, ge=1, le=52)
    confirm_over_budget: bool = False
    window_start: date | None = None
    window_end: date | None = None
    lines: list[PromoPlanCreateLineBody] | None = None


@router.post("/intelligence/promo-plan-draft/create-case", status_code=201)
def cpor_promo_plan_create_case(
    body: PromoPlanCreateFromDraftBody,
    user: dict = Depends(_require_cpor_planner),
) -> dict[str, Any]:
    """B4 — write a draft CPOR case from compose output (existing case/line path)."""
    actor = _actor(user)
    plan_window = _plan_window(body.window_start, body.window_end)

    def _record_event_for_user(
        session,
        *,
        case_id: int,
        event_type: str,
        actor: str | None,
        payload: dict | None = None,
    ) -> None:
        _record_event(
            session,
            case_id=case_id,
            event_type=event_type,
            actor=actor,
            payload=payload,
            user=user,
        )

    with SessionLocal() as session:
        try:
            return create_case_from_promo_draft(
                session,
                seed_case_id=body.seed_case_id,
                customer_id=body.customer_id,
                promotion_type=body.promotion_type,
                channel=body.channel,
                tenant_id=tenant_id_from_user(user),
                product_id=body.product_id,
                period_label=body.period_label,
                planned_support_usd=body.planned_support_usd,
                planned_revenue_usd=body.planned_revenue_usd,
                horizon_weeks=body.horizon_weeks,
                confirm_over_budget=body.confirm_over_budget,
                actor=actor,
                lines=[row.model_dump() for row in body.lines] if body.lines is not None else None,
                plan_window=plan_window,
                generate_case_code=_generate_case_code,
                record_event=_record_event_for_user,
                recompute_case_line=recompute_case_line,
                resolve_default_margin=resolve_default_margin,
                suggest_cost_basis=suggest_cost_basis,
            )
        except ValueError as exc:
            msg = str(exc)
            code = 400
            if msg.startswith("seed_case_not_found") or msg.startswith("customer_not_found"):
                code = 404
            raise HTTPException(status_code=code, detail=msg) from exc


class AgedStockActionBody(BaseModel):
    customer_id: int = Field(ge=1)
    product_id: int = Field(ge=1)
    action: str
    site_label: str | None = None
    period_label: str | None = None


class AgedStockAutoProposeBody(BaseModel):
    customer_id: int | None = Field(default=None, ge=1)
    period_label: str | None = None


def _draft_case_writers(user: dict):
    def _record_event_for_user(
        session,
        *,
        case_id: int,
        event_type: str,
        actor: str | None,
        payload: dict | None = None,
    ) -> None:
        _record_event(
            session,
            case_id=case_id,
            event_type=event_type,
            actor=actor,
            payload=payload,
            user=user,
        )

    return {
        "generate_case_code": _generate_case_code,
        "record_event": _record_event_for_user,
        "recompute_case_line": recompute_case_line,
        "resolve_default_margin": resolve_default_margin,
        "suggest_cost_basis": suggest_cost_basis,
    }


@router.get("/intelligence/promo-plan-draft/aged-stock")
def cpor_aged_stock(
    customer_id: int | None = Query(default=None, ge=1),
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Slow and unsold lines, each with a stock value where a cost exists, plus ``valuation``.

    Value = units on hand x the customer's reported unit MAC (else unit cost), ex-VAT; lines with no
    cost have no value and are counted in ``lines_without_cost``. Reading does not create a case.
    """
    with SessionLocal() as session:
        return list_aged_stock(
            session,
            tenant_id=tenant_id_from_user(user),
            customer_id=customer_id,
            with_value=True,
        )


@router.post("/intelligence/promo-plan-draft/auto-propose")
def cpor_aged_stock_auto_propose(
    body: AgedStockAutoProposeBody,
    user: dict = Depends(_require_cpor_planner),
) -> dict[str, Any]:
    """One draft promotion per customer from slow or unsold stock."""
    with SessionLocal() as session:
        return auto_propose_from_intelligence(
            session,
            tenant_id=tenant_id_from_user(user),
            actor=_actor(user),
            customer_id=body.customer_id,
            period_label=body.period_label,
            **_draft_case_writers(user),
        )


@router.post("/intelligence/promo-plan-draft/aged-stock-action")
def cpor_aged_stock_action(
    body: AgedStockActionBody,
    user: dict = Depends(_require_cpor_planner),
) -> dict[str, Any]:
    """Promote, move, or return one slow or unsold line. Move and return are not claims."""
    with SessionLocal() as session:
        try:
            return execute_aged_stock_action(
                session,
                tenant_id=tenant_id_from_user(user),
                customer_id=body.customer_id,
                product_id=body.product_id,
                action=body.action,
                actor=_actor(user),
                site_label=body.site_label,
                period_label=body.period_label,
                **_draft_case_writers(user),
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="customer_not_found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/meta/promotion-types")
def promotion_types(
    family: str | None = Query(
        default=None,
        description="customer_sell_through | distributor_sell_out: only that family's types, in vocabulary "
        "order (the first is the default for a new case).",
    ),
    user: dict = Depends(get_current_user),
):
    """Unfiltered list is the tenant's saved types (Warren, 27 Nov). A family returns that family's stored names."""
    family = _plain_param(family, None)
    if family is None:
        tenant_id = tenant_id_from_user(user) if isinstance(user, dict) else "default"
        return {"promotion_types": list(tenant_promotion_types(tenant_id))}
    return {"promotion_types": list(_family_types_or_400(family)), "family": family.strip()}


@router.get("/meta/promotion-types/used")
def promotion_types_used(user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Types stored on this tenant's own cases that are not in its saved list yet. Saves nothing."""
    tenant_id = tenant_id_from_user(user)
    saved = list(tenant_promotion_types(tenant_id))
    with SessionLocal() as session:
        used = used_promotion_types(session, tenant_id=tenant_id)
    return {
        "saved": saved,
        "suggested": [row for row in used if row["promotion_type"] not in saved],
    }


# --- settlement (U5) ---------------------------------------------------------


@router.get("/cases/{case_id}/settlement")
def get_settlement(case_id: int):
    with SessionLocal() as session:
        _load_case(session, case_id)
        return build_settlement_consolidation(session, case_id)


@router.post("/cases/{case_id}/claim-evidence/import")
async def import_claim_evidence(
    case_id: int,
    file: UploadFile = File(...),
    include_out_of_window: bool = Form(default=False),
    user: dict = Depends(_require_cpor_planner),
):
    """Case-scoped claim evidence upload → upsert cpor_claim_evidence_line + rollup."""
    actor = _actor(user)
    raw = await file.read()
    with SessionLocal() as session:
        _load_case(session, case_id)
        result = apply_claim_evidence_to_case(
            session,
            case_id=case_id,
            filename=file.filename or "claim.csv",
            raw_bytes=raw,
            include_out_of_window=bool(include_out_of_window),
        )
        if not result.get("ok"):
            raise HTTPException(status_code=422, detail=result)
        rollup = rollup_result_qty_from_claims(session, case_id, actor=actor)
        _record_event(
            session,
            case_id=case_id,
            event_type="claim_evidence_imported",
            actor=actor,
            payload={"import": result, "rollup": rollup},
            user=user,
        )
        session.commit()
        with account_view():
            consolidation = build_settlement_consolidation(session, case_id)
        return {"import": result, "rollup": rollup, "settlement": consolidation}


@router.post("/cases/{case_id}/settlement/rollup")
def post_settlement_rollup(
    case_id: int,
    user: dict = Depends(_require_cpor_planner),
):
    actor = _actor(user)
    with SessionLocal() as session:
        _load_case(session, case_id)
        rollup = rollup_result_qty_from_claims(session, case_id, actor=actor)
        session.commit()
        with account_view():
            return {"rollup": rollup, "settlement": build_settlement_consolidation(session, case_id)}


@router.get("/meta/lifecycle")
def lifecycle_meta():
    return {
        "statuses": sorted(CPOR_CASE_STATUS_SET),
        "actions": LIFECYCLE_ACTIONS,
        "transitions": {k: sorted(v) for k, v in LIFECYCLE_TRANSITIONS.items()},
    }

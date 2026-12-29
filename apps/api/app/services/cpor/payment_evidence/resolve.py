"""Matching of staged payments: customer and distributor by exact or approved name, case by its code.

The same rules as the historical CPOR cases, and nothing by similarity. What a person took back is
not matched again by itself. Suggestions for the rest are in :mod:`...names_view`.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app.models.cpor import CporCase
from app.models.cpor_payment import ImportCporPaymentStagingLine
from app.models.ingestion import ImportJob
from app.services.cpor.historical_import.ignored_names import PAYMENTS, write_rows
from app.services.cpor.historical_import.product_versions import undone_target
from app.services.cpor.historical_import.resolve import _norm as party_key
from app.services.cpor.historical_import.resolve import party_indexes
from app.services.cpor.payment_evidence.case_link import find_fits
from app.services.imports.provisional_entity_identity import customer_source_token_alias_key

_Line = ImportCporPaymentStagingLine


def link_open_cases(db: Session, job: ImportJob) -> int:
    """Give every open case code the one case that fits it. Several that fit are left to a person."""
    rows = db.execute(
        select(_Line.id, _Line.external_case_code, _Line.flags_json).where(
            _Line.import_job_id == job.id, PAYMENTS.is_open("case")
        )
    ).all()
    fits = find_fits(db, job.tenant_id, {r.external_case_code for r in rows})
    by_case: dict[int, list[int]] = {}
    for row in rows:
        found = fits.get((row.external_case_code or "").strip(), [])
        if len(found) == 1 and undone_target(row.flags_json, "case") != found[0].case_id:
            by_case.setdefault(found[0].case_id, []).append(int(row.id))
    for case_id, ids in by_case.items():
        write_rows(db, ids, {_Line.linked_case_id: case_id}, PAYMENTS)
    return sum(map(len, by_case.values()))


def resolve_payment_staging(db: Session, import_job_id: int) -> dict[str, Any]:
    """Fill what has exactly one answer. A name approved for this source counts as exact."""
    job = db.get(ImportJob, import_job_id)
    if job is None:
        raise ValueError("Import job not found")
    linked = link_open_cases(db, job)
    lines = list(
        db.scalars(
            select(_Line)
            .where(_Line.import_job_id == import_job_id)
            .options(defer(_Line.raw_source_row))
            .execution_options(populate_existing=True)
        )
    )
    customers, _, distributors, _, aliases = party_indexes(
        db, job,
        {ln.customer_token for ln in lines if ln.customer_token},
        {ln.distributor_token for ln in lines if ln.distributor_token},
    )
    cust_n = dist_n = 0
    for ln in lines:
        if ln.customer_token and ln.resolved_customer_id is None:
            matches = set(customers.get(party_key(ln.customer_token), []))
            alias = aliases.get(customer_source_token_alias_key(ln.customer_token))
            if alias is not None:
                matches.add(alias)
            if len(matches) == 1 and matches != {undone_target(ln.flags_json, "customer")}:
                ln.resolved_customer_id = matches.pop()
                cust_n += 1
        if ln.distributor_token and ln.resolved_distributor_id is None:
            ids = distributors.get(party_key(ln.distributor_token), [])
            if len(ids) == 1 and undone_target(ln.flags_json, "distributor") != ids[0]:
                ln.resolved_distributor_id = ids[0]
                dist_n += 1
    db.flush()
    return {"linked_cases": linked, "customers": cust_n, "distributors": dist_n}


def payment_job_summary(db: Session, import_job_id: int) -> dict[str, Any]:
    """Counts of the staged file. Rows a person left out are counted with the file, not with the open names."""
    open_ = _Line.skip_apply.is_(False)
    case_open = PAYMENTS.is_open("case")
    row = db.execute(
        select(
            func.count(),
            func.count().filter(_Line.linked_case_id.is_not(None)),
            func.count().filter(_Line.linked_case_id.is_(None)),
            func.count().filter(_Line.create_shell_case),
            func.count().filter(_Line.resolved_customer_id.is_not(None)),
            func.count().filter(open_, _Line.customer_token.is_not(None), _Line.resolved_customer_id.is_(None)),
            func.count().filter(_Line.resolved_distributor_id.is_not(None)),
            func.count().filter(
                open_, _Line.distributor_token.is_not(None), _Line.resolved_distributor_id.is_(None)
            ),
            func.count(func.distinct(_Line.external_case_code)),
            func.count().filter(_Line.skip_apply),
            func.count().filter(open_, case_open),
        ).where(_Line.import_job_id == import_job_id)
    ).one()
    keys = (
        "row_count", "linked_case_count", "unlinked_case_count", "shell_marked_count",
        "customer_resolved_count", "customer_unresolved_count", "distributor_resolved_count",
        "distributor_unresolved_count", "distinct_case_codes", "left_out_count", "without_case_count",
    )
    amounts = {
        str(currency or ""): float(total or 0)
        for currency, total in db.execute(
            select(func.upper(func.trim(_Line.currency_code)), func.sum(_Line.amount))
            .where(_Line.import_job_id == import_job_id)
            .group_by(func.upper(func.trim(_Line.currency_code)))
        )
    }
    return {
        **dict(zip(keys, (int(v) for v in row), strict=True)),
        "amounts": amounts,
        "cip_case_count": int(db.scalar(select(func.count(CporCase.id))) or 0),
        "match_rule": "the same case code, or an exact part of a combined code",
    }

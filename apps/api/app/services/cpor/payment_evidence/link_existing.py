"""Payments that are in CIP without a case, and the cases that fit them now.

A payment gets its case while its own file is imported. When the case comes later, it is found here.
Nothing links by itself: a person sees the counts and the amounts first and then links with one
action. A second time finds nothing to do, so nothing changes and nothing counts twice.

A case that was made only to hold payments gives way: when the real case is in CIP, its payments are
offered to be moved there.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import BigInteger, String, case, column, exists, func, literal, or_, select, update, values
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.core.my_accounts import account_view
from app.models.cpor import CporCase, CporCaseLine
from app.models.cpor_payment import CporPaymentEvidence, ImportCporPaymentStagingLine
from app.models.dimensions import DimCustomer
from app.services.budget_ledger import sync_paid_evidence
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.case_customers import payments_shown
from app.services.cpor.payment_evidence.apply_sync import LINK_KEY
from app.services.cpor.payment_evidence.case_link import SHELL_ORIGIN, Fit, find_fits, parties_of_cases
from app.services.cpor.payment_recon import PAID_STATUSES
from app.services.imports.dsi_steward_candidate_ops import StewardOpError
from app.services.steward_audit import record_steward_audit_sync

_Paid = CporPaymentEvidence
MOVE = "move"
#: Advisory lock: one linking at a time per tenant.
_LINK_LOCK = "cpor-link-payments"
SHOWN_CASES = 200
LIST_CHANGED = "The payments or the cases changed since this was shown, so nothing was linked. Look at it again."


@dataclass
class _Sum:
    payments: int = 0
    codes: set[str] = field(default_factory=set)
    cases: set[int] = field(default_factory=set)
    amounts: Counter[str] = field(default_factory=Counter)
    paid: Counter[str] = field(default_factory=Counter)

    def add(self, row: Any, currency: str, case_id: int | None = None) -> None:
        self.payments += int(row.n)
        self.codes.add(row.external_case_code)
        if case_id is not None:
            self.cases.add(case_id)
        self.amounts[currency] += float(row.amount or 0)
        if (row.payment_status or "").lower() in PAID_STATUSES:
            self.paid[currency] += float(row.amount or 0)

    def answer(self) -> dict[str, Any]:
        return {
            "payments": self.payments,
            "codes": len(self.codes),
            "cases": len(self.cases),
            "amounts": {c: round(v, 4) for c, v in sorted(self.amounts.items())},
            # Of these amounts, what counts as paid.
            "paid_amounts": {c: round(v, 4) for c, v in sorted(self.paid.items())},
        }


@dataclass
class _Plan:
    #: code and the case it has now -> the one case that fits.
    links: dict[tuple[str, int | None], Fit]
    several: dict[tuple[str, int | None], list[Fit]]
    rows: list[Any]
    currency: str
    token: str


def _payments(db: Session, tenant_id: str) -> list[Any]:
    """Payments without a case, or on a case made for payments: added up per code by the database."""
    shells = select(CporCase.id).where(
        CporCase.tenant_id == tenant_id,
        CporCase.origin == SHELL_ORIGIN,
        ~exists().where(CporCaseLine.case_id == CporCase.id).correlate(CporCase),
    )
    keys = (_Paid.external_case_code, _Paid.case_id, _Paid.customer_id, _Paid.currency_code, _Paid.payment_status)
    return list(
        db.execute(
            select(*keys, func.count().label("n"), func.sum(_Paid.amount).label("amount"))
            .where(_Paid.tenant_id == tenant_id, payments_shown(), or_(_Paid.case_id.is_(None), _Paid.case_id.in_(shells)))
            .group_by(*keys)
        )
    )


def _plan(db: Session, tenant_id: str) -> _Plan:
    with account_view():
        rows = _payments(db, tenant_id)
        fits = find_fits(db, tenant_id, {r.external_case_code for r in rows})
    links: dict[tuple[str, int | None], Fit] = {}
    several: dict[tuple[str, int | None], list[Fit]] = {}
    for row in rows:
        now = None if row.case_id is None else int(row.case_id)
        found = fits.get(row.external_case_code.strip(), [])
        if now is not None and (not found or any(f.shell for f in found)):
            continue  # It is on the only case there is for it.
        if len(found) == 1:
            links[row.external_case_code, now] = found[0]
        elif found:
            several[row.external_case_code, now] = found
    said = sorted(
        (r.external_case_code, r.case_id or 0, r.customer_id or 0, str(r.currency_code), str(r.payment_status), int(r.n),
         str(r.amount), [f.case_id for f in fits.get(r.external_case_code.strip(), [])])
        for r in rows
    )
    token = hashlib.sha256(repr(said).encode()).hexdigest()[:32]
    return _Plan(links, several, rows, tenant_currency_code(tenant_id) or "?", token)


def preview_links(db: Session, tenant_id: str) -> dict[str, Any]:
    """What would be linked, per rule. Reads only."""
    plan = _plan(db, tenant_id)
    groups: dict[str, _Sum] = defaultdict(_Sum)
    by_case: dict[tuple[int, str], _Sum] = defaultdict(_Sum)
    by_code: dict[tuple[str, int | None], _Sum] = defaultdict(_Sum)
    fit_ids = {f.case_id for f in plan.links.values()} | {f.case_id for found in plan.several.values() for f in found}
    parties = parties_of_cases(db, fit_ids)
    not_on_case = 0
    for row in plan.rows:
        key = (row.external_case_code, None if row.case_id is None else int(row.case_id))
        currency = (row.currency_code or "").strip().upper() or plan.currency
        if fit := plan.links.get(key):
            rule = MOVE if row.case_id is not None else fit.rule
            for name in (rule, "total"):
                groups[name].add(row, currency, fit.case_id)
            by_case[fit.case_id, rule].add(row, currency, fit.case_id)
            if row.customer_id is not None and row.customer_id not in parties.get(fit.case_id, (set(), set()))[0]:
                not_on_case += int(row.n)
        elif key in plan.several:
            groups["several"].add(row, currency)
            by_code[key].add(row, currency)
        elif row.case_id is None:
            groups["none"].add(row, currency)
    of = {f.case_id: f for f in (*plan.links.values(), *(f for found in plan.several.values() for f in found))}
    customers = {c for p in parties.values() for c in p[0]}
    names: dict[int, str] = {}
    if customers:
        names = {
            int(i): str(n) for i, n in db.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(customers)))
        }

    def described(case_id: int) -> dict[str, Any]:
        f = of[case_id]
        return {
            "case_id": case_id,
            "case_code": f.code,
            "case_name": f.name,
            "status": f.status,
            "customers": sorted(names[c] for c in parties.get(case_id, (set(), set()))[0] if c in names),
        }

    order = {MOVE: 0, "part": 1, "exact": 2}
    shown = sorted(by_case.items(), key=lambda i: (order[i[0][1]], -i[1].payments, of[i[0][0]].code))
    return {
        "token": plan.token,
        "groups": {name: groups[name].answer() for name in ("exact", "part", MOVE, "total", "several", "none")},
        # For information: the payment keeps its own customer.
        "customer_not_on_case": not_on_case,
        "cases": [{**described(c), "rule": rule, **s.answer()} for (c, rule), s in shown[:SHOWN_CASES]],
        "cases_total": len(shown),
        "several": [
            {"code": code, **by_code[code, now].answer(), "fits": [described(f.case_id) for f in plan.several[code, now]]}
            for code, now in sorted(by_code, key=lambda k: (k[0], k[1] or 0))
        ],
    }


def link_payments(
    db: Session, tenant_id: str, user: dict[str, Any], *, token: str, choices: Mapping[str, int] | None = None
) -> dict[str, Any]:
    """Link what the preview showed, and the codes with several cases that a person chose one for.
    All of it or nothing. The caller commits."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"{_LINK_LOCK}:{tenant_id}"))))
    plan = _plan(db, tenant_id)
    if plan.token != token:
        raise StewardOpError(LIST_CHANGED, status_code=409)
    links = dict(plan.links)
    for code, case_id in (choices or {}).items():
        found = [
            (key, f) for key, fits in plan.several.items() if key[0] == code for f in fits if f.case_id == case_id
        ]
        if not found:
            raise StewardOpError(f"This case does not fit code {code}. Look at it again.", status_code=409)
        links.update(found)
    who = str(user.get("display_name") or user.get("email") or user.get("id") or "") or None
    batch = uuid4().hex
    said = {"by": who, "at": datetime.now(UTC).isoformat(timespec="seconds"), "batch": batch}
    ids: list[int] = []
    pairs = [
        (code, now or 0, fit.case_id, MOVE if now else ("chosen" if (code, now) in plan.several else fit.rule))
        for (code, now), fit in links.items()
    ]
    for i in range(0, len(pairs), 1000):
        new = values(
            column("code", String), column("now", BigInteger), column("case_id", BigInteger), column("rule", String),
            name="new",
        ).data(pairs[i : i + 1000])
        kept = case((func.jsonb_typeof(_Paid.evidence_json) == "object", _Paid.evidence_json), else_=literal({}, JSONB))
        link = func.jsonb_build_object("rule", new.c.rule, "from_case_id", func.nullif(new.c.now, 0))
        with account_view():
            ids += db.scalars(
                update(_Paid)
                .where(
                    _Paid.tenant_id == tenant_id,
                    _Paid.external_case_code == new.c.code,
                    func.coalesce(_Paid.case_id, 0) == new.c.now,
                    payments_shown(),
                )
                .values(
                    case_id=new.c.case_id,
                    evidence_json=kept.op("||", return_type=JSONB)(
                        func.jsonb_build_object(LINK_KEY, link.op("||", return_type=JSONB)(literal(said, JSONB)))
                    ),
                    updated_at=func.now(),
                )
                .returning(_Paid.id)
                .execution_options(synchronize_session=False)
            ).all()
    line = ImportCporPaymentStagingLine
    for i in range(0, len(ids), 5000):
        # The file the payment came from says the same, so applying it again changes nothing.
        db.execute(
            update(line)
            .where(
                line.source_key == _Paid.source_key,
                line.external_case_code == _Paid.external_case_code,
                _Paid.id.in_(ids[i : i + 5000]),
            )
            .values(linked_case_id=_Paid.case_id, create_shell_case=False)
            .execution_options(synchronize_session=False)
        )
    ledger = sync_paid_evidence(db, ids, actor=who)
    result = {
        "payments": len(ids),
        "cases": len({p[2] for p in pairs}),
        "moved": sum(1 for p in pairs if p[1]),
        "ledger_payments_written": ledger,
    }
    if ids:
        record_steward_audit_sync(
            {**user, "tenant_id": tenant_id}, db=db, action="link_payments", importer="cpor_payment",
            entity_type="case", target_dim="case",
            payload={**result, "batch": batch, "payment_ids": sorted(ids), "choices": dict(choices or {})},
        )
    return result

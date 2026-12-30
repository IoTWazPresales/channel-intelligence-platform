"""Proposed commercial terms, worked out from the tenant's own cases and line-ups.

Nothing is saved here. Each proposal is one value with its evidence, for a person to confirm.
An unknown stays ``None`` with a reason; it is never 0 (Warren 2026-12-26).

Where a value is read:

* **Customer margin**: dealer margin of customer sell-through promotion lines (``line_margin``),
  and of current line-up lines when the file gave it. Stock, SPIV and distributor sell-out cases
  are left out: their margin is often solved for one deal.
* **Customer rebate** and **distributor margin**: the rate the file gave on case lines and on
  current line-up lines. A default the importer filled in is never evidence, and neither is a
  rate of 0: the older imports stored 0 for a blank cell, so the two cannot be told apart.
* **Target cover**: the stock the customer has actually held. It is a starting point, not a target
  anyone has set.

A deal is one case or one line-up and counts once, however many lines it has. A value is proposed
as the standing one when it leads clearly over the last year, no other value is common, and cases
and line-ups agree.
Otherwise the terms vary deal by deal, and the last similar case is offered instead.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupCase, CommercialLineupLine
from app.models.commercial_planner import CommercialCustomerTerm, CommercialDistributorTerm
from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer, DimDistributor
from app.models.fact_customer_sellthrough import FactCustomerSellthrough as ST
from app.models.fact_customer_sellthrough import reported_units
from app.services.cpor.intelligence_scope import where_commercial_intelligence
from app.services.cpor.line_file_values import line_margin
from app.services.cpor.planner_sellthrough import _weekly_clause
from app.services.cpor.promotion_type_vocab import CUSTOMER_SELL_THROUGH, promotion_family
from app.services.customer_reporting import reporting_customer_ids_select

CASE = "case"
LINEUP = "lineup"

BASIS_LEADING = "leading_value"
BASIS_LAST_CASE = "last_case"
BASIS_LAST_LINEUP = "last_lineup"
BASIS_OBSERVED = "observed_stock_cover"

NO_EVIDENCE = "no_evidence"
FEW_DEALS = "few_deals"
VARIES = "varies_by_deal"

LOOKBACK_DAYS = 365
MIN_DEALS = 3
LEADING_SHARE = 0.6
COMMON_SHARE = 1 / 3
COVER_WEEKS_READ = 13
MIN_COVER_WEEKS = 4
MAX_VALUES_SHOWN = 5
_DEAD_CASES = ("draft", "rejected", "cancelled")


@dataclass(frozen=True)
class Evidence:
    value: float
    kind: str
    deal_id: int
    label: str
    on: date


def _leader(deals: dict[Any, Counter[float]]) -> tuple[float, float, int]:
    """(value, share of deals, deals that hold it). Each deal weighs one, split over its lines."""
    share: dict[float, float] = defaultdict(float)
    held: Counter[float] = Counter()
    for counts in deals.values():
        lines = sum(counts.values())
        for value, n in counts.items():
            share[value] += n / lines
            held[value] += 1
    value = max(share, key=lambda v: (share[v], held[v], -v))
    return value, share[value] / len(deals), held[value]


def propose(evidence: Iterable[Evidence]) -> dict[str, Any]:
    rows = list(evidence)
    empty: dict[str, Any] = {
        "value": None,
        "basis": None,
        "note": NO_EVIDENCE,
        "values": [],
        "deals": 0,
        "lines": 0,
        "from": None,
        "to": None,
        "last": None,
    }
    if not rows:
        return empty
    newest = max(r.on for r in rows)
    recent = [r for r in rows if r.on > newest - timedelta(days=LOOKBACK_DAYS)]
    deals: dict[tuple[str, int], Counter[float]] = defaultdict(Counter)
    for r in recent:
        deals[(r.kind, r.deal_id)][round(r.value, 4)] += 1
    value, share, held = _leader(deals)
    agree = True
    for kind in (CASE, LINEUP):
        own = {k: v for k, v in deals.items() if k[0] == kind}
        if len(own) >= MIN_DEALS and _leader(own)[0] != value:
            agree = False

    # The last similar case; a line-up only when there is no case.
    pool = [r for r in recent if r.kind == CASE] or recent
    last_row = max(pool, key=lambda r: (r.on, r.deal_id))
    last_counts = deals[(last_row.kind, last_row.deal_id)]
    last_value = max(last_counts, key=lambda v: (last_counts[v], -v))

    held_by = Counter(v for counts in deals.values() for v in counts)
    distinct = set(held_by)
    rival = max((n for v, n in held_by.items() if v != value), default=0) / len(deals)
    if held >= MIN_DEALS and share >= LEADING_SHARE and rival < COMMON_SHARE and agree:
        chosen, basis, note = value, BASIS_LEADING, None
    else:
        chosen = last_value
        basis = BASIS_LAST_CASE if last_row.kind == CASE else BASIS_LAST_LINEUP
        note = VARIES if len(distinct) > 1 else FEW_DEALS
    per_value = [
        {
            "value": v,
            "deals": held_by[v],
            "lines": sum(counts[v] for counts in deals.values()),
        }
        for v in distinct
    ]
    return {
        "value": chosen,
        "basis": basis,
        "note": note,
        "values": sorted(per_value, key=lambda r: (-r["deals"], -r["lines"], r["value"]))[
            :MAX_VALUES_SHOWN
        ],
        "deals": len(deals),
        "lines": len(recent),
        "from": min(r.on for r in recent).isoformat(),
        "to": newest.isoformat(),
        "last": {
            "value": last_value,
            "label": last_row.label,
            "date": last_row.on.isoformat(),
            "kind": last_row.kind,
        },
    }


def _number(raw: Any) -> float | None:
    """A rate a file gave, as a fraction of 1. Blank, 0, unreadable or out of range is no evidence."""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if 0 < value < 1 else None


def _read_evidence(session: Session, tenant_id: str) -> dict[str, dict[int, list[Evidence]]]:
    out: dict[str, dict[int, list[Evidence]]] = {
        key: defaultdict(list) for key in ("margin", "rebate", "distributor_margin")
    }

    def add(key: str, entity_id: int | None, raw: Any, deal: tuple[str, int, str, date]) -> None:
        value = _number(raw)
        if entity_id is not None and value is not None:
            out[key][int(entity_id)].append(Evidence(value, *deal))

    snap = CporCaseLine.source_snapshot_json
    for row in session.execute(
        select(
            CporCase.id,
            CporCase.case_code,
            CporCaseLine.customer_id,
            CporCase.promotion_type,
            CporCase.window_start,
            CporCaseLine.distributor_id,
            CporCaseLine.dealer_margin_pct,
            CporCaseLine.not_in_file,
            snap["rebate_pct"].astext.label("rebate_pct"),
            snap["disti_margin_pct"].astext.label("disti_margin_pct"),
        )
        .join(CporCaseLine, CporCaseLine.case_id == CporCase.id)
        .where(
            CporCase.tenant_id == tenant_id,
            where_commercial_intelligence(),
            CporCase.superseded_by_case_id.is_(None),
            CporCase.status.not_in(_DEAD_CASES),
        )
    ).all():
        deal = (CASE, int(row.id), str(row.case_code), row.window_start)
        if promotion_family(row.promotion_type) == CUSTOMER_SELL_THROUGH:
            line = SimpleNamespace(
                dealer_margin_pct=row.dealer_margin_pct, not_in_file=row.not_in_file
            )
            add("margin", row.customer_id, line_margin(line), deal)
        add("rebate", row.customer_id, row.rebate_pct, deal)
        add("distributor_margin", row.distributor_id, row.disti_margin_pct, deal)

    chain = CommercialLineupLine.pricing_chain_json
    for row in session.execute(
        select(
            CommercialLineupCase.id,
            CommercialLineupCase.period_label,
            CommercialLineupCase.inferred_period_start,
            CommercialLineupLine.customer_id,
            CommercialLineupLine.distributor_id,
            *[
                part[name].astext.label(f"{prefix}_{name}")
                for prefix, part in (("in", chain["inputs"]), ("src", chain["sources"]))
                for name in ("dealer_margin_pct", "rebate_pct", "distributor_margin_pct")
            ],
        )
        .join(CommercialLineupLine, CommercialLineupLine.case_id == CommercialLineupCase.id)
        .where(
            CommercialLineupCase.superseded_by_case_id.is_(None),
            CommercialLineupCase.inferred_period_start.is_not(None),
        )
    ).all():
        deal = (
            LINEUP,
            int(row.id),
            f"Line-up {row.period_label or row.id}",
            row.inferred_period_start,
        )
        for key, entity_id, name in (
            ("margin", row.customer_id, "dealer_margin_pct"),
            ("rebate", row.customer_id, "rebate_pct"),
            ("distributor_margin", row.distributor_id, "distributor_margin_pct"),
        ):
            if getattr(row, f"src_{name}") == "file":
                add(key, entity_id, getattr(row, f"in_{name}"), deal)
    return out


def _observed_cover(
    session: Session, tenant_id: str, customer_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """Median weeks of stock each customer held over its latest reported weeks."""
    if not customer_ids:
        return {}
    has_site = func.coalesce(func.btrim(ST.site_label), "") != ""
    latest = (
        select(ST.customer_id, func.max(ST.period_start_date).label("latest"))
        .where(ST.tenant_id == tenant_id, ST.customer_id.in_(customer_ids), _weekly_clause())
        .group_by(ST.customer_id)
        .subquery()
    )

    def grain(column: Any) -> Any:
        # When a row names a site, rows with no site are the collapsed grain and are left out.
        return func.coalesce(func.sum(column).filter(has_site), func.sum(column))

    product_week = (
        select(
            ST.customer_id,
            ST.period_start_date.label("week"),
            grain(reported_units(ST)).label("units"),
            grain(ST.reported_soh).label("soh"),
        )
        .join(latest, latest.c.customer_id == ST.customer_id)
        .where(
            ST.tenant_id == tenant_id,
            _weekly_clause(),
            ST.period_start_date > latest.c.latest - timedelta(weeks=COVER_WEEKS_READ),
        )
        .group_by(ST.customer_id, ST.product_id, ST.period_start_date)
        .subquery()
    )
    weeks: dict[int, list[tuple[date, float, float | None]]] = defaultdict(list)
    for cid, week, units, soh in session.execute(
        select(
            product_week.c.customer_id,
            product_week.c.week,
            func.sum(product_week.c.units),
            func.sum(product_week.c.soh),
        ).group_by(product_week.c.customer_id, product_week.c.week)
    ).all():
        if units is not None:  # a week with stock only says nothing about sales
            weeks[int(cid)].append((week, float(units), None if soh is None else float(soh)))
    out: dict[int, dict[str, Any]] = {}
    for cid, rows in weeks.items():
        rate = sum(units for _w, units, _s in rows) / len(rows)
        held = [soh / rate for _w, _u, soh in rows if soh is not None and rate > 0]
        if len(held) < MIN_COVER_WEEKS:
            continue
        out[cid] = {
            "value": min(round(median(held) * 2) / 2, 52.0),
            "basis": BASIS_OBSERVED,
            "note": None,
            "low": round(min(held), 1),
            "high": round(max(held), 1),
            "weeks": len(held),
            "from": min(w for w, _u, _s in rows).isoformat(),
            "to": max(w for w, _u, _s in rows).isoformat(),
        }
    return out


def build_term_proposals(session: Session, *, tenant_id: str = "default") -> dict[str, Any]:
    """Every reporting customer and every distributor with evidence or saved terms."""
    evidence = _read_evidence(session, tenant_id)
    customers = session.execute(
        select(DimCustomer.id, DimCustomer.code, DimCustomer.name)
        .where(DimCustomer.id.in_(reporting_customer_ids_select()))
        .order_by(DimCustomer.name)
    ).all()
    customer_terms = {
        int(t.customer_id): t for t in session.scalars(select(CommercialCustomerTerm)).all()
    }
    cover = _observed_cover(session, tenant_id, [int(c.id) for c in customers])
    distributor_terms = {
        int(t.distributor_id): t for t in session.scalars(select(CommercialDistributorTerm)).all()
    }
    named = set(distributor_terms) | set(evidence["distributor_margin"])
    distributors = session.execute(
        select(DimDistributor.id, DimDistributor.code, DimDistributor.name)
        .where(DimDistributor.id.in_(named))
        .order_by(DimDistributor.name)
    ).all()

    def _saved(term: Any, name: str) -> float | None:
        raw = getattr(term, name, None)
        return None if raw is None else float(raw)

    customer_rows = []
    for c in customers:
        cid = int(c.id)
        term = customer_terms.get(cid)
        customer_rows.append(
            {
                "customer_id": cid,
                "customer_code": c.code,
                "customer_name": c.name,
                "term_id": None if term is None else int(term.id),
                "saved": {
                    "customer_margin_pct": _saved(term, "customer_margin_pct"),
                    "customer_rebate_pct": _saved(term, "customer_rebate_pct"),
                    "target_cover_weeks": _saved(term, "target_cover_weeks"),
                },
                "proposed": {
                    "customer_margin_pct": propose(evidence["margin"].get(cid, [])),
                    "customer_rebate_pct": propose(evidence["rebate"].get(cid, [])),
                    "target_cover_weeks": cover.get(
                        cid, {"value": None, "basis": None, "note": NO_EVIDENCE}
                    ),
                },
            }
        )
    distributor_rows = []
    for d in distributors:
        did = int(d.id)
        term = distributor_terms.get(did)
        distributor_rows.append(
            {
                "distributor_id": did,
                "distributor_code": d.code,
                "distributor_name": d.name,
                "term_id": None if term is None else int(term.id),
                "saved": {"distributor_margin_pct": _saved(term, "distributor_margin_pct")},
                "proposed": {
                    "distributor_margin_pct": propose(evidence["distributor_margin"].get(did, []))
                },
            }
        )
    return {"customers": customer_rows, "distributors": distributor_rows}


def used_promotion_types(session: Session, *, tenant_id: str = "default") -> list[dict[str, Any]]:
    """Promotion types stored on the tenant's own cases, most used first."""
    rows = session.execute(
        select(CporCase.promotion_type, func.count(CporCase.id))
        .where(CporCase.tenant_id == tenant_id, where_commercial_intelligence())
        .group_by(CporCase.promotion_type)
    ).all()
    counts: Counter[str] = Counter()
    for name, n in rows:
        if name and name.strip():
            counts[name.strip()] += int(n)
    return [
        {"promotion_type": name, "cases": n}
        for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

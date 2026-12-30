"""Which version of a product a row means, when several products share the name it gives.

Shared by any import that knows a customer, a distributor and a date range. It never matches names:
the caller passes the products that already match the name exactly, and this only chooses between
them. BACKLOG-307.

What counts
-----------
A record counts only when it says itself which version it is: a barcode, a SKU or part number, or a
name only one of the products has. A distributor report that gives just the shared model name does
not count. CIP gave those rows a version by a rule for the whole tenant, so reading them back as
history would confirm the rule with itself (45% of such distributor sales on ``cip``, Dec 2026).

Sources, strongest first. The first one with units decides; units are never added across sources,
because the same unit is landed, then sold by the distributor, then sold by the customer.

1. ``customer``: what the customer sold, plus what it still had at its last stock count. Units sold
   after that count were in it, so they are not added again.
2. ``distributor_sales``: what this distributor sold to this customer.
3. ``distributor``: what landed at this distributor, or its stock. The larger of the two, not the
   sum: the stock is part of what landed.

Nothing dated after the promotion ended is read. Units lose weight with age before its first day.

Catalogue launch and retirement dates do not reject a version. On ``cip`` only one in five sales
proven by barcode falls inside them, and many retirement dates are before the launch date. A
version was available then when a record dated by then shows units of it.

Levels
------
``high`` is the only level that may be applied without a person, and only for the sources listed in
``Cutoffs.high_sources``. ``scripts/ops/measure_product_version_confidence.py`` measures both on
sell-through rows whose barcode proves the version. Do not change a cut-off without running it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Boolean, and_, func, inspect, literal_column, or_, select
from sqlalchemy.orm import Session

HIGH, MEDIUM, LOW = "high", "medium", "low"

CUSTOMER = "customer"
DISTRIBUTOR_SALES = "distributor_sales"
DISTRIBUTOR = "distributor"
SOURCES = (CUSTOMER, DISTRIBUTOR_SALES, DISTRIBUTOR)

#: Sell-through match tiers where the row's own code named the product.
_CODE_TIERS = ("ean", "upc", "ean_upc", "barcode_override", "part_number", "sku")


@dataclass(frozen=True)
class Cutoffs:
    """Set from ``cip`` by the measuring script (27 Dec 2026), not by judgement: of the settings that
    reach 98% on the tuning half, the one that covers most cases, and the strictest share on a tie."""

    half_life_days: int = 90
    lookback_days: int = 365
    #: Goods land months before they are promoted, so landings are looked for further back.
    landed_lookback_days: int = 730
    stock_max_age_days: int = 60
    #: Weighted units the leading version needs, and its share of all versions' weighted units.
    min_units: float = 1.0
    high_share: float = 0.95
    medium_share: float = 0.6
    #: High needs this many weighted units: on one or two units alone the measured share right was 97.8%.
    high_min_units: float = 3.0
    #: High needs a record of the leading version this close to the first day of the promotion.
    high_max_age_days: int = 90
    high_sources: tuple[str, ...] = (CUSTOMER,)


CUTOFFS = Cutoffs()


@dataclass(frozen=True, slots=True)
class Units:
    """Units over a period, or on one day (``start == end``)."""

    start: date
    end: date
    units: float


@dataclass
class VersionEvidence:
    """Proven records only, keyed by owner and product."""

    customer_sold: dict[tuple[int, int], list[Units]] = field(default_factory=dict)
    customer_stock: dict[tuple[int, int], list[Units]] = field(default_factory=dict)
    #: (distributor, customer, product)
    distributor_sold: dict[tuple[int, int, int], list[Units]] = field(default_factory=dict)
    distributor_stock: dict[tuple[int, int], list[Units]] = field(default_factory=dict)
    landed: dict[tuple[int, int], list[Units]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Scope:
    customer_id: int | None
    distributor_id: int | None
    start: date | None
    end: date | None


@dataclass(frozen=True, slots=True)
class VersionUnits:
    """One version's units in the deciding source."""

    product_id: int
    units: float  # as recorded, not weighted
    score: float  # weighted by nearness to the promotion
    first: date | None = None
    last: date | None = None
    stock: float = 0.0
    stock_day: date | None = None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "product_id": self.product_id,
            "units": round(self.units, 2),
            "weighted_units": round(self.score, 2),
            "from": self.first.isoformat() if self.first else None,
            "to": self.last.isoformat() if self.last else None,
        }
        if self.stock_day:
            out["stock"] = round(self.stock, 2)
            out["stock_day"] = self.stock_day.isoformat()
        return out


@dataclass(frozen=True)
class VersionDecision:
    level: str
    product_id: int | None
    source: str | None
    versions: tuple[VersionUnits, ...]
    reason: str

    @property
    def share(self) -> float:
        total = sum(v.score for v in self.versions)
        if not self.versions or total <= 0:
            return 0.0
        if self.product_id is None:
            return self.versions[0].score / total
        # Receipts or an earlier choice can put another version first than the one with most units.
        return sum(v.score for v in self.versions if v.product_id == self.product_id) / total

    def to_json(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "product_id": self.product_id,
            "source": self.source,
            "share": round(self.share, 4),
            "reason": self.reason,
            "versions": [v.to_json() for v in self.versions],
        }


# --------------------------------------------------------------------------- scoring


def _weight(age_days: int, half_life: int, lookback: int) -> float:
    """1 during the promotion, half after every ``half_life`` days before it, 0 past ``lookback``."""
    if age_days <= 0:
        return 1.0
    return 0.0 if age_days > lookback else 0.5 ** (age_days / half_life)


def _flow(
    pid: int, records: Iterable[Units], scope: Scope, cut: Cutoffs, lookback: int
) -> VersionUnits:
    units = score = 0.0
    first = last = None
    for r in records:
        if r.end > scope.end:  # a period that runs past the promotion is not read either
            continue
        w = _weight((scope.start - r.end).days, cut.half_life_days, lookback)
        if not w or not r.units:
            continue
        units += r.units
        score += r.units * w
        if r.units > 0:
            first = min(first or r.start, r.start)
            last = max(last or r.end, r.end)
    # Returns are negative: they cancel sales and never leave a version below nothing.
    return VersionUnits(pid, max(0.0, units), max(0.0, score), first, last)


def _last_stock(records: Iterable[Units], scope: Scope, cut: Cutoffs) -> tuple[date, float] | None:
    """The newest count by the end of the promotion. Counts repeat the same units: never summed."""
    by_day: dict[date, float] = defaultdict(float)
    for r in records:
        if r.end <= scope.end and (scope.start - r.end).days <= cut.stock_max_age_days:
            by_day[r.end] += r.units
    if not by_day:
        return None
    day = max(by_day)
    return (day, by_day[day]) if by_day[day] > 0 else None


def _customer(pid: int, ev: VersionEvidence, scope: Scope, cut: Cutoffs) -> VersionUnits:
    sold = ev.customer_sold.get((scope.customer_id, pid), ())
    out = _flow(pid, sold, scope, cut, cut.lookback_days)
    count = _last_stock(ev.customer_stock.get((scope.customer_id, pid), ()), scope, cut)
    if count is None:
        return out
    day, stock = count
    sold_since = sum(r.units for r in sold if day < r.end <= scope.end and r.units > 0)
    left = max(0.0, stock - sold_since)
    w = _weight((scope.start - day).days, cut.half_life_days, cut.stock_max_age_days)
    return replace(out, score=out.score + left * w, stock=stock, stock_day=day)


def _distributor(pid: int, ev: VersionEvidence, scope: Scope, cut: Cutoffs) -> VersionUnits:
    key = (scope.distributor_id, pid)
    out = _flow(pid, ev.landed.get(key, ()), scope, cut, cut.landed_lookback_days)
    count = _last_stock(ev.distributor_stock.get(key, ()), scope, cut)
    if count is None:
        return out
    day, stock = count
    w = _weight((scope.start - day).days, cut.half_life_days, cut.stock_max_age_days)
    return replace(out, score=max(out.score, stock * w), stock=stock, stock_day=day)


def _measure(source: str, pid: int, ev: VersionEvidence, scope: Scope, cut: Cutoffs) -> VersionUnits:
    if source == CUSTOMER:
        return _customer(pid, ev, scope, cut)
    if source == DISTRIBUTOR_SALES:
        key = (scope.distributor_id, scope.customer_id, pid)
        return _flow(pid, ev.distributor_sold.get(key, ()), scope, cut, cut.lookback_days)
    return _distributor(pid, ev, scope, cut)


def _available(source: str, scope: Scope) -> bool:
    needs_customer = source in (CUSTOMER, DISTRIBUTOR_SALES)
    needs_distributor = source in (DISTRIBUTOR_SALES, DISTRIBUTOR)
    return not (needs_customer and scope.customer_id is None) and not (
        needs_distributor and scope.distributor_id is None
    )


def first_on_record(evidence: VersionEvidence) -> dict[int, date]:
    """The first day any loaded record shows units of each version, whoever reported it."""
    out: dict[int, date] = {}
    for source in (evidence.customer_sold, evidence.customer_stock, evidence.distributor_sold,
                   evidence.distributor_stock, evidence.landed):
        for key, records in source.items():
            for r in records:
                if r.units > 0 and (key[-1] not in out or r.end < out[key[-1]]):
                    out[key[-1]] = r.end
    return out


def decide_version(
    product_ids: Sequence[int],
    scope: Scope,
    evidence: VersionEvidence,
    cutoffs: Cutoffs = CUTOFFS,
    on_record: dict[int, date] | None = None,
) -> VersionDecision:
    """Choose between products that already match the name, for one customer, distributor and period.

    ``on_record`` (:func:`first_on_record` over everyone's records) only adds a sentence for the
    person who confirms: it does not raise the level.
    """
    ids = list(dict.fromkeys(int(i) for i in product_ids))
    if scope.start is None or scope.end is None or scope.end < scope.start:
        return VersionDecision(
            LOW, None, None, (), "The promotion dates are missing or reversed, so history cannot be read."
        )
    missing = [
        name
        for name, value in (("customer", scope.customer_id), ("distributor", scope.distributor_id))
        if value is None
    ]
    decided = None
    leaders: dict[str, int] = {}
    for source in SOURCES:
        if not _available(source, scope):
            continue
        ranked = sorted(
            (_measure(source, pid, evidence, scope, cutoffs) for pid in ids),
            key=lambda v: (-v.score, ids.index(v.product_id)),
        )
        if ranked[0].score < cutoffs.min_units:
            continue
        leaders[source] = ranked[0].product_id
        if decided is None:
            decided = (source, tuple(ranked))
    if decided is None:
        return VersionDecision(LOW, None, None, (), _with_missing(_NO_HISTORY, missing))

    source, versions = decided
    draft = VersionDecision(LOW, versions[0].product_id, source, versions, "")
    newest = max(d for d in (versions[0].last, versions[0].stock_day) if d is not None)
    recent = (scope.start - newest).days <= cutoffs.high_max_age_days
    # The distributor's own record of selling to this customer is about the same goods. If it names
    # another version, the two contradict each other and a person decides.
    contradicted = source == CUSTOMER and leaders.get(DISTRIBUTOR_SALES, draft.product_id) != draft.product_id
    if draft.share < cutoffs.medium_share:
        level = LOW
    elif (
        draft.share >= cutoffs.high_share
        and source in cutoffs.high_sources
        and recent
        and versions[0].score >= cutoffs.high_min_units
        and not contradicted
        and not missing
    ):
        level = HIGH
    else:
        level = MEDIUM
    text = _describe(source, versions)
    if not recent:
        text += " Nothing newer near this promotion."
    elif source == CUSTOMER and versions[0].score < cutoffs.high_min_units:
        text += " Too few units to be sure."
    if contradicted:
        text += " The distributor's sales to this customer name another version."
    if source == DISTRIBUTOR and on_record is not None:
        elsewhere = [i for i in ids if i != draft.product_id and i in on_record and on_record[i] <= scope.end]
        text += (
            " Another version was on record elsewhere by then."
            if elsewhere
            else " No other version was on record anywhere by then."
        )
    return replace(draft, level=level, reason=_with_missing(text, missing))


# --------------------------------------------------------------------------- plain words

_NO_HISTORY = "No sales, stock or shipments that name one version by the end of this promotion."


def _with_missing(text: str, missing: list[str]) -> str:
    if not missing:
        return text
    names = " and ".join(missing)
    verb = "is" if len(missing) == 1 else "are"
    return f"The {names} {verb} not matched yet. Match {'it' if len(missing) == 1 else 'them'} first and this is worked out again. {text}"


def _count(n: float) -> str:
    return f"{n:,.0f}" if abs(n - round(n)) < 0.005 else f"{n:,.2f}"


def _when(first: date | None, last: date | None) -> str:
    if first is None or last is None:
        return ""
    if (first.year, first.month) == (last.year, last.month):
        return f" in {last:%b %Y}"
    left = f"{first:%b}" if first.year == last.year else f"{first:%b %Y}"
    return f" {left} to {last:%b %Y}"


def _describe(source: str, versions: Sequence[VersionUnits]) -> str:
    top, others = versions[0], versions[1:]
    count = f"{_count(top.units)} unit{'' if top.units == 1 else 's'}"
    if source == CUSTOMER:
        text = f"{count} sold here{_when(top.first, top.last)}" if top.units else "Not sold here yet"
        if top.stock_day:
            text += f", {_count(top.stock)} in stock here on {top.stock_day.day} {top.stock_day:%b %Y}"
    elif source == DISTRIBUTOR_SALES:
        text = f"The distributor sold this customer {count}{_when(top.first, top.last)}"
    elif top.units:
        text = f"{count} landed at the distributor{_when(top.first, top.last)}"
    else:
        text = f"{_count(top.stock)} in stock at the distributor on {top.stock_day.day} {top.stock_day:%b %Y}"

    def other(v: VersionUnits) -> str:
        amount = v.units or v.stock
        if not amount:
            return "none"
        last = v.last or v.stock_day
        return _count(amount) + (f" (last in {last:%b %Y})" if last else "")

    if len(others) == 1:
        text += f"; the other version {other(others[0])}."
    elif not any(v.units or v.stock for v in others):
        text += f"; the other {len(others)} versions none."
    else:
        text += f"; the other versions {', '.join(other(v) for v in others)}."
    return text


# --------------------------------------------------------------------------- loading


#: (distributor, product, shipped, landed, units)
Shipment = tuple[int | None, int, date | None, date | None, float]


def load_shipments(db: Session, tenant_id: str) -> list[Shipment]:
    """Every shipped line that names its product, added up per day, for all products of the tenant.

    The current state of a shipment line is worked out over the whole table, so all products take as
    long as one. Whoever asks again for other products can pass this on.
    """
    from app.models.ingestion import ImportJob
    from app.services.imports.shipment_evidence_read import shipment_evidence_read_model
    from app.services.imports.tenant_mapping_scope import tenant_scope_predicate

    ship = shipment_evidence_read_model()
    if not inspect(db.connection()).has_table(ship.__tablename__):
        return []
    days = (ship.distributor_id, ship.product_id, ship.ship_confirm_date, ship.pod_date)
    stmt = (
        select(*days, func.sum(ship.quantity))
        .join(ImportJob, ImportJob.id == ship.import_job_id)
        .where(tenant_scope_predicate(ImportJob, tenant_id), *_shipped_and_named(ship))
        .group_by(*days)
    )
    return [(did, pid, shipped, landed, float(units)) for did, pid, shipped, landed, units in db.execute(stmt)]


def _shipped_and_named(ship: Any) -> tuple[Any, ...]:
    from app.services.imports.shipment_evidence_read import sent_line

    return (
        sent_line(ship),
        ship.product_id.is_not(None),
        ship.line_state == "shipped",
        ship.quantity > 0,
        ship.product_resolution_status.in_(("resolved", "resolved_unique")),
    )


def load_shipments_and_receipts(db: Session, tenant_id: str) -> tuple[list[Shipment], list[Any]]:
    """:func:`load_shipments` and the receipt lines of every distributor, for who needs both: working
    out the current state of the lines takes most of the time, and is done once here."""
    from app.models.ingestion import ImportJob
    from app.services.imports.dsi_distributor_receipt_disambiguation import (
        RECEIPT_COLUMNS_SQL,
        RECEIPT_LINE_SQL,
    )
    from app.services.imports.shipment_evidence_read import shipment_evidence_read_model
    from app.services.imports.tenant_mapping_scope import tenant_scope_predicate

    ship = shipment_evidence_read_model()
    own_jobs = select(ImportJob.id).where(tenant_scope_predicate(ImportJob, tenant_id))
    shipped = and_(ship.import_job_id.in_(own_jobs), *_shipped_and_named(ship))
    receipt = literal_column(f"({RECEIPT_LINE_SQL})", Boolean)
    stmt = select(
        shipped, receipt, ship.ship_confirm_date, ship.pod_date, ship.quantity,
        *(literal_column(column) for column in RECEIPT_COLUMNS_SQL),
    ).where(or_(shipped, receipt))
    units: dict[tuple[Any, ...], Any] = defaultdict(int)
    receipts = []
    for is_shipped, is_receipt, sent, landed, quantity, *line in db.execute(stmt):
        if is_shipped:
            units[line[0], line[1], sent, landed] += quantity
        if is_receipt:
            receipts.append(line)
    return [(*key, float(total)) for key, total in units.items()], receipts


def load_version_evidence(
    db: Session,
    *,
    tenant_id: str,
    product_ids: Iterable[int],
    names_product: Callable[[str], int | None],
    customers: Iterable[int] | None = None,
    distributors: Iterable[int] | None = None,
    until: date | None = None,
    shipments: Iterable[Shipment] | None = None,
) -> VersionEvidence:
    """Read each source once, keeping only records that name their product by themselves.

    ``names_product`` gives the one product a report's own text identifies, or None when it fits
    several (a shared model name) or none. ``customers``/``distributors`` None means all.
    ``shipments`` (:func:`load_shipments`) saves reading them again.
    """
    from app.models.fact_customer_sellthrough import FactCustomerSellthrough as St
    from app.models.facts import FactInventoryDistributor as Inv
    from app.models.facts import FactSalesSellout as Sale
    from app.models.import_customer_sellthrough_staging import (
        ImportCustomerSellthroughStagingLine as StLine,
    )
    from app.models.import_distributor_si import ImportDistributorSiStagingLine as SiLine
    from app.models.ingestion import ImportJob
    from app.services.imports.parsers.customer_sell_through_grain import period_end
    from app.services.imports.shipment_evidence_read import shipment_evidence_read_model
    from app.services.imports.tenant_mapping_scope import tenant_scope_predicate

    out = VersionEvidence()
    pids = sorted({int(p) for p in product_ids})
    if not pids:
        return out
    cids = None if customers is None else sorted({int(c) for c in customers})
    dids = None if distributors is None else sorted({int(d) for d in distributors})
    has = inspect(db.connection()).has_table
    known: dict[str, int | None] = {}

    def proves(token: str | None, pid: int) -> bool:
        if not token:
            return False
        if token not in known:
            known[token] = names_product(token)
        return known[token] == pid

    def add(target: dict, key: tuple, record: Units) -> None:
        target.setdefault(key, []).append(record)

    if cids != [] and has(St.__tablename__) and has(StLine.__tablename__):
        # The lines of these products first: joined line by line, PostgreSQL reads the whole table by index.
        lines = (
            select(
                StLine.fact_sellthrough_row_id, StLine.resolved_product_id, StLine.product_match_tier,
                func.coalesce(StLine.raw_barcode_token, StLine.raw_part_number_token,
                              StLine.raw_product_token, StLine.raw_sales_model_token).label("token"),
            )
            .where(StLine.resolved_product_id.in_(pids), StLine.fact_sellthrough_row_id.is_not(None))
            .cte("lines")
            .prefix_with("MATERIALIZED")
        )
        tier = lines.c.product_match_tier
        by_code = func.bool_or(tier.in_(_CODE_TIERS))
        token = func.min(lines.c.token).filter(or_(tier.is_(None), tier == "sales_model_name"))
        stmt = (
            select(St.customer_id, St.product_id, St.period_start_date, St.period_type, St.period_grain,
                   St.units_sold, St.is_mtd_estimate, St.reported_soh, by_code, token)
            .join(lines, and_(lines.c.fact_sellthrough_row_id == St.id,
                              lines.c.resolved_product_id == St.product_id))
            .where(tenant_scope_predicate(St, tenant_id), St.product_id.in_(pids))
            .group_by(St.id)
        )
        if cids is not None:
            stmt = stmt.where(St.customer_id.in_(cids))
        if until is not None:
            stmt = stmt.where(St.period_start_date <= until)
        for cid, pid, start, kind, grain, units, estimate, soh, coded, text in db.execute(stmt):
            if not coded and not proves(text, pid):
                continue
            end = period_end(start, grain or ("day" if kind == "daily" else "week"))
            if units and not estimate:
                add(out.customer_sold, (cid, pid), Units(start, end, float(units)))
            if soh is not None:
                add(out.customer_stock, (cid, pid), Units(end, end, float(soh)))

    if dids != [] and has(SiLine.__tablename__):
        if cids != [] and has(Sale.__tablename__):
            stmt = (
                select(Sale.distributor_id, Sale.customer_id, Sale.product_id, Sale.transaction_date,
                       Sale.units, SiLine.raw_product_token)
                .join(SiLine, SiLine.id == Sale.staging_line_id)
                .where(tenant_scope_predicate(Sale, tenant_id), Sale.product_id.in_(pids))
            )
            if cids is not None:
                stmt = stmt.where(Sale.customer_id.in_(cids))
            if dids is not None:
                stmt = stmt.where(Sale.distributor_id.in_(dids))
            if until is not None:
                stmt = stmt.where(Sale.transaction_date <= until)
            for did, cid, pid, day, units, text in db.execute(stmt):
                if did is not None and proves(text, pid):
                    add(out.distributor_sold, (did, cid, pid), Units(day, day, float(units)))
        if has(Inv.__tablename__):
            stmt = (
                select(Inv.distributor_id, Inv.product_id, Inv.as_of_date, Inv.on_hand_units,
                       func.min(SiLine.raw_product_token), func.max(SiLine.raw_product_token))
                .join(SiLine, and_(SiLine.fact_inventory_row_id == Inv.id,
                                   SiLine.resolved_product_id == Inv.product_id))
                .where(tenant_scope_predicate(Inv, tenant_id), Inv.product_id.in_(pids))
                .group_by(Inv.id)
            )
            if dids is not None:
                stmt = stmt.where(Inv.distributor_id.in_(dids))
            if until is not None:
                stmt = stmt.where(Inv.as_of_date <= until)
            for did, pid, day, units, low, high in db.execute(stmt):
                if proves(low, pid) and proves(high, pid):
                    add(out.distributor_stock, (did, pid), Units(day, day, float(units)))

    ship = shipment_evidence_read_model()
    if shipments is not None:
        wanted = set(pids)
        by_day: dict[tuple[int, int, date], float] = defaultdict(float)
        for did, pid, shipped, landed, units in shipments:
            if (
                did is not None and pid in wanted and shipped and landed and landed >= shipped
                and (dids is None or did in dids) and (until is None or landed <= until)
            ):
                by_day[did, pid, landed] += units
        for (did, pid, landed), units in by_day.items():
            add(out.landed, (did, pid), Units(landed, landed, units))
    elif dids != [] and has(ship.__tablename__):
        # Shipment lines carry the item code, so a uniquely resolved line names its version.
        stmt = (
            select(ship.distributor_id, ship.product_id, ship.pod_date, func.sum(ship.quantity))
            .join(ImportJob, ImportJob.id == ship.import_job_id)
            .where(
                tenant_scope_predicate(ImportJob, tenant_id),
                ship.product_id.in_(pids),
                ship.line_state == "shipped",
                ship.quantity > 0,
                ship.product_resolution_status.in_(("resolved", "resolved_unique")),
                ship.pod_date.is_not(None),
                ship.pod_date >= ship.ship_confirm_date,
            )
            .group_by(ship.distributor_id, ship.product_id, ship.pod_date)
        )
        if dids is not None:
            stmt = stmt.where(ship.distributor_id.in_(dids))
        if until is not None:
            stmt = stmt.where(ship.pod_date <= until)
        for did, pid, day, units in db.execute(stmt):
            if did is not None:
                add(out.landed, (did, pid), Units(day, day, float(units)))
    return out


def hide_customer(evidence: VersionEvidence, customer_id: int) -> VersionEvidence:
    """The same evidence as if this customer never reported: for measuring the other sources."""
    return replace(
        evidence,
        customer_sold={k: v for k, v in evidence.customer_sold.items() if k[0] != customer_id},
        customer_stock={k: v for k, v in evidence.customer_stock.items() if k[0] != customer_id},
    )


def hide_period(
    evidence: VersionEvidence, customer_id: int, product_ids: Iterable[int], start: date, end: date
) -> VersionEvidence:
    """Without what this customer reported for one period: the row under test and its siblings."""
    sold, stock = dict(evidence.customer_sold), dict(evidence.customer_stock)
    for pid in product_ids:
        for source in (sold, stock):
            key = (customer_id, pid)
            if key in source:
                source[key] = [r for r in source[key] if r.end < start or r.start > end]
    return replace(evidence, customer_sold=sold, customer_stock=stock)


def promotion_ending(end: date, days: int = 28) -> tuple[date, date]:
    """A promotion of the usual length that ends on ``end``."""
    return end - timedelta(days=days - 1), end


def exact_namer(index: Any) -> Callable[[str], int | None]:
    """``names_product`` for a loaded product index: one exact code, never an alias or a shortened code."""
    from app.services.imports.product_resolution_standard import (
        MATCH_EXACT,
        SLOT_ANY,
        resolve_product_by_identifiers,
    )

    def name(token: str) -> int | None:
        outcomes = resolve_product_by_identifiers(
            index, {SLOT_ANY: token}, use_steward_alias=False
        ).outcomes
        hit = outcomes[0] if outcomes else None
        if hit is None or hit.match != MATCH_EXACT or len(hit.product_ids) != 1:
            return None
        return int(hit.product_ids[0])

    return name

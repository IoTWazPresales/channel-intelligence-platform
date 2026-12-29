"""Cost and reserve values of a product in a quarter. Every reader gets them here.

The value of each field is the first that is filled in:

1. this customer in this quarter
2. this quarter
3. a row saved before values had a quarter, shown as "no quarter"

Another quarter's value is never used. It is only named, as "last known: 2026Q2". An empty value is
unknown: never 0, never a default.

PM cost, landed cost and the exchange rate belong to one currency. When the first cost found is in
another currency than a rate or landed cost, that rate or landed cost is not used with it.

``load_values`` reads every row for a page in one query. ``ValueBook.get`` answers from memory.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import Integer, and_, any_, func, insert, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models.commercial_planner import CommercialSkuAssumption as Row
from app.models.dimensions import DimCustomer, DimProduct
from app.services.commercial_planner.lineup_period_canonical import normalize_period_label

FROM_CUSTOMER = "customer"
FROM_QUARTER = "quarter"
NO_QUARTER = "no_quarter"

COST_FIELDS = ("controlled_cost_amount", "landed_cost_amount", "fx_plan_currency_per_cost_currency")
CURRENCY = "controlled_cost_currency_code"
RATE_FIELDS = ("vat_rate_pct", "reserve_total_pct", "promo_reserve_split_pct")
VALUE_FIELDS = (*COST_FIELDS, *RATE_FIELDS)
# What a line-up product needs. Landed cost is only shown, so it may stay empty.
REQUIRED_FIELDS = (
    "controlled_cost_amount",
    "reserve_total_pct",
    "promo_reserve_split_pct",
    "vat_rate_pct",
    "fx_plan_currency_per_cost_currency",
)
RESERVATION_FIELDS = ("reserve_total_pct", "vat_rate_pct", "fx_plan_currency_per_cost_currency")

_QUARTER = re.compile(r"\d{4}Q[1-4]")


def quarter_of(label: str | None = None, start: date | None = None) -> str | None:
    """``2026Q3`` from a stored label, else from a start date. None when neither says a quarter."""
    known = normalize_period_label(label)
    if known is not None:
        known = known.replace("-", "")
        if _QUARTER.fullmatch(known):
            return known
    if start is not None:
        return f"{start.year}Q{(start.month - 1) // 3 + 1}"
    return None


@dataclass(frozen=True)
class ProductValues:
    """What applies to one product. The names are the table's; every value may be None."""

    product_id: int
    controlled_cost_amount: float | None = None
    controlled_cost_currency_code: str | None = None
    landed_cost_amount: float | None = None
    fx_plan_currency_per_cost_currency: float | None = None
    vat_rate_pct: float | None = None
    reserve_total_pct: float | None = None
    promo_reserve_split_pct: float | None = None
    # field -> customer | quarter | no_quarter, for every field that has a value
    sources: dict[str, str] = field(default_factory=dict)

    def missing(self, fields: Iterable[str] = REQUIRED_FIELDS) -> list[str]:
        return missing_fields(self, fields)


def missing_fields(values: ProductValues | None, fields: Iterable[str] = REQUIRED_FIELDS) -> list[str]:
    return [f for f in fields if values is None or getattr(values, f) is None]


@dataclass(frozen=True)
class StoredValues:
    """One current row, as saved."""

    id: int
    product_id: int
    period_label: str | None
    customer_id: int | None
    controlled_cost_currency_code: str | None
    controlled_cost_amount: float | None
    landed_cost_amount: float | None
    fx_plan_currency_per_cost_currency: float | None
    vat_rate_pct: float | None
    reserve_total_pct: float | None
    promo_reserve_split_pct: float | None


_COLUMNS = (Row.id, Row.product_id, Row.period_label, Row.customer_id, getattr(Row, CURRENCY)) + tuple(
    getattr(Row, f) for f in VALUE_FIELDS[:3] + RATE_FIELDS
)


def _stored(row: Any) -> StoredValues:
    head = tuple(row[:4])
    currency = (row[4] or "").strip().upper() or None
    return StoredValues(*head, currency, *(None if v is None else float(v) for v in row[5:]))


def _combine(product_id: int, layers: list[tuple[str, StoredValues]]) -> ProductValues:
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}

    def take(name: str, currency: str | None = None) -> str | None:
        """First filled-in value. With ``currency``, only from a row in that currency."""
        for source, row in layers:
            value = getattr(row, name)
            if value is None or (currency and row.controlled_cost_currency_code != currency):
                continue
            values[name], sources[name] = value, source
            return row.controlled_cost_currency_code
        return None

    # The cost says the currency. Without one, the rate does, then the landed cost.
    currency = take("controlled_cost_amount")
    currency = currency or take("fx_plan_currency_per_cost_currency") or take("landed_cost_amount")
    if currency:
        for name in COST_FIELDS:
            if name not in values:
                take(name, currency)
        values[CURRENCY] = currency
    for name in RATE_FIELDS:
        take(name)
    return ProductValues(product_id=product_id, **values, sources=sources)


class ValueBook:
    """The current rows of some products, ready to answer for any quarter and customer."""

    def __init__(self, rows: Iterable[StoredValues] = ()) -> None:
        self._rows: dict[int, dict[tuple[str | None, int | None], StoredValues]] = defaultdict(dict)
        self._memo: dict[tuple[int, str | None, int | None], ProductValues | None] = {}
        for row in rows:
            self._rows[row.product_id][(row.period_label, row.customer_id)] = row

    def stored(self, product_id: int, quarter: str | None, customer_id: int | None = None) -> StoredValues | None:
        """The row saved for exactly this quarter and customer. For the upload's comparison only."""
        return self._rows.get(int(product_id), {}).get((quarter, customer_id))

    def get(
        self, product_id: int | None, quarter: str | None, customer_id: int | None = None
    ) -> ProductValues | None:
        """What applies. None when no row does."""
        if product_id is None:
            return None
        key = (int(product_id), quarter, None if customer_id is None else int(customer_id))
        if key not in self._memo:
            rows = self._rows.get(key[0], {})
            layers: list[tuple[str, StoredValues]] = []
            if quarter is not None:
                if key[2] is not None and (quarter, key[2]) in rows:
                    layers.append((FROM_CUSTOMER, rows[(quarter, key[2])]))
                if (quarter, None) in rows:
                    layers.append((FROM_QUARTER, rows[(quarter, None)]))
            if (None, None) in rows:
                layers.append((NO_QUARTER, rows[(None, None)]))
            self._memo[key] = _combine(key[0], layers) if layers else None
        return self._memo[key]

    def last_known(self, product_id: int, quarter: str | None) -> tuple[str, StoredValues] | None:
        """The newest earlier quarter with a value. To show, never to calculate with."""
        if quarter is None:
            return None
        earlier = [
            (label, row)
            for (label, customer), row in self._rows.get(int(product_id), {}).items()
            if label is not None and customer is None and label < quarter
        ]
        return max(earlier, key=lambda pair: pair[0]) if earlier else None

    def describe(self, product_id: int | None, quarter: str | None, customer_id: int | None = None) -> dict[str, Any]:
        """For a screen: which quarter was asked, where each value came from, what is missing."""
        values = self.get(product_id, quarter, customer_id)
        known = self.last_known(product_id, quarter) if product_id is not None else None
        return {
            "period_label": quarter,
            "sources": dict(values.sources) if values is not None else {},
            "missing": missing_fields(values),
            "last_known": known[0] if known else None,
        }

    def product_ids(self) -> list[int]:
        return sorted(self._rows)


def _among(column: Any, ids: Iterable[int]) -> Any:
    """``column IN ids``. A long list is one array, so it never reaches the driver's limit."""
    wanted = sorted({int(i) for i in ids})
    return column.in_(wanted) if len(wanted) <= 5000 else column == any_(literal(wanted, ARRAY(Integer)))


def _current(*where: Any) -> Any:
    return select(*_COLUMNS).where(Row.superseded_at.is_(None), *where)


def _values_query(product_ids: Iterable[int | None], customer_ids: Iterable[int | None]) -> Any | None:
    products = {int(p) for p in product_ids if p is not None}
    if not products:
        return None
    customers = {int(c) for c in customer_ids if c is not None}
    whose = Row.customer_id.is_(None)
    if customers:
        whose = or_(whose, _among(Row.customer_id, customers))
    return _current(_among(Row.product_id, products), whose)


def load_values(
    session: Session, product_ids: Iterable[int | None], *, customer_ids: Iterable[int | None] = ()
) -> ValueBook:
    """Every current value of these products, in one query.

    ``customer_ids``: whose own values are needed. Without it only whole-quarter values are read.
    """
    stmt = _values_query(product_ids, customer_ids)
    return ValueBook() if stmt is None else ValueBook(map(_stored, session.execute(stmt).all()))


async def load_values_async(
    db: AsyncSession, product_ids: Iterable[int | None], *, customer_ids: Iterable[int | None] = ()
) -> ValueBook:
    stmt = _values_query(product_ids, customer_ids)
    return ValueBook() if stmt is None else ValueBook(map(_stored, (await db.execute(stmt)).all()))


def load_quarter(session: Session, quarter: str | None, customer_id: int | None = None) -> ValueBook:
    """Every product with a value that applies to this quarter (and customer)."""
    whose = Row.customer_id.is_(None)
    if customer_id is not None:
        whose = or_(whose, Row.customer_id == int(customer_id))
    when = Row.period_label.is_(None)
    if quarter is not None:
        when = or_(when, and_(Row.period_label == quarter, whose))
    return ValueBook(map(_stored, session.execute(_current(when)).all()))


async def products_with_values(db: AsyncSession) -> int:
    """How many products have any value at all."""
    stmt = select(func.count(Row.product_id.distinct())).where(Row.superseded_at.is_(None))
    return int((await db.execute(stmt)).scalar() or 0)


# --- saving ------------------------------------------------------------------


class ValuesChanged(ValueError):
    """The row to replace is no longer the current one."""


def save_versions(
    session: Session, rows: list[dict[str, Any]], *, saved_by: str, source_file: str | None = None
) -> list[int]:
    """Save new versions in two statements. The caller commits.

    Each row: ``product_id``, ``period_label``, ``customer_id``, every value field, and ``replaces``
    (the id of the current row it takes over from, or None). The older row stays, marked with when
    and by whom it was replaced.
    """
    if not rows:
        return []
    replaced = [int(r["replaces"]) for r in rows if r.get("replaces") is not None]
    if replaced:
        supersede(session, replaced, by=saved_by)
    names = ("product_id", "period_label", "customer_id", CURRENCY, *VALUE_FIELDS)
    new = [
        {**{n: r.get(n) for n in names}, "saved_by": saved_by, "source_file": source_file} for r in rows
    ]
    return list(session.scalars(insert(Row).returning(Row.id), new).all())


def supersede(session: Session, ids: Iterable[int], *, by: str) -> None:
    """Take current rows out of use. They are kept, never deleted."""
    wanted = {int(i) for i in ids}
    done = session.execute(
        update(Row)
        .where(_among(Row.id, wanted), Row.superseded_at.is_(None))
        .values(superseded_at=func.now(), superseded_by=by)
        .execution_options(synchronize_session=False)
    )
    if done.rowcount != len(wanted):
        raise ValuesChanged("These values were changed by someone else. Load them again.")


def current_row(session: Session, row_id: int) -> StoredValues | None:
    row = session.execute(_current(Row.id == int(row_id))).one_or_none()
    return None if row is None else _stored(row)


def current_row_for(
    session: Session, product_id: int, quarter: str | None, customer_id: int | None
) -> StoredValues | None:
    row = session.execute(
        _current(
            Row.product_id == int(product_id),
            Row.period_label.is_not_distinct_from(quarter),
            Row.customer_id.is_not_distinct_from(customer_id),
        )
    ).one_or_none()
    return None if row is None else _stored(row)


# --- lists for the screens ---------------------------------------------------


def list_rows(
    session: Session,
    *,
    q: str | None = None,
    product_id: int | None = None,
    quarter: str | None = None,
    customer_id: int | None = None,
    row_id: int | None = None,
    include_old: bool = False,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Saved rows as they are, newest quarter first. Never more than ``limit``."""
    stmt = (
        select(
            *_COLUMNS,
            DimProduct.sku,
            DimProduct.name,
            DimCustomer.name,
            Row.saved_by,
            Row.source_file,
            Row.created_at,
            Row.superseded_at,
            Row.superseded_by,
        )
        .join(DimProduct, DimProduct.id == Row.product_id)
        .outerjoin(DimCustomer, DimCustomer.id == Row.customer_id)
        .order_by(DimProduct.sku, Row.period_label.desc().nulls_last(), Row.customer_id, Row.id.desc())
        .limit(max(1, min(int(limit), 2000)))
    )
    if not include_old:
        stmt = stmt.where(Row.superseded_at.is_(None))
    if row_id is not None:
        stmt = stmt.where(Row.id == int(row_id))
    if product_id is not None:
        stmt = stmt.where(Row.product_id == int(product_id))
    if quarter is not None:
        stmt = stmt.where(Row.period_label == quarter)
    if customer_id is not None:
        stmt = stmt.where(Row.customer_id == int(customer_id))
    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(or_(DimProduct.sku.ilike(needle), DimProduct.name.ilike(needle)))
    n = len(_COLUMNS)
    out = []
    for row in session.execute(stmt).all():
        stored = _stored(row[:n])
        sku, name, customer, saved_by, source_file, saved_at, old_at, old_by = row[n:]
        out.append(
            {
                **{f: getattr(stored, f) for f in StoredValues.__dataclass_fields__},
                "product_sku": sku or "",
                "product_name": name or "",
                "customer_name": customer,
                "saved_by": saved_by,
                "source_file": source_file,
                "saved_at": saved_at.isoformat() if saved_at else None,
                "superseded_at": old_at.isoformat() if old_at else None,
                "superseded_by": old_by,
            }
        )
    return out


def list_uploads(
    session: Session, *, quarter: str | None = None, customer_id: int | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    """Who saved values for a quarter, when, from which file, and how many still apply."""
    stmt = (
        select(
            Row.period_label,
            DimCustomer.name,
            Row.created_at,
            Row.saved_by,
            Row.source_file,
            func.count(),
            func.count().filter(Row.superseded_at.is_(None)),
        )
        .outerjoin(DimCustomer, DimCustomer.id == Row.customer_id)
        .where(Row.period_label.is_not(None))
        .group_by(Row.period_label, Row.customer_id, DimCustomer.name, Row.created_at, Row.saved_by, Row.source_file)
        .order_by(Row.created_at.desc())
        .limit(limit)
    )
    if quarter is not None:
        stmt = stmt.where(Row.period_label == quarter)
    if customer_id is not None:
        stmt = stmt.where(Row.customer_id == int(customer_id))
    return [
        {
            "period_label": label,
            "customer_name": customer,
            "saved_at": at.isoformat(),
            "saved_by": by,
            "source_file": file,
            "products": n,
            "in_use": live,
        }
        for label, customer, at, by, file, n, live in session.execute(stmt).all()
    ]

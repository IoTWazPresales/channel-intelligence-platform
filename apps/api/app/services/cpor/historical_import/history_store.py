"""Sales, stock and shipment history for CPOR suggestions, read once and reused while it is unchanged.

Two readings: the units that prove a product version (``product_version_evidence``) and the earliest
days shown next to suggestions (``product_evidence``). Both are read for every customer and
distributor of the products asked for, so matching a customer or distributor needs no new reading.
Setting a name back to open asks for its products, and only those are read then. Shipments are read once
for all products, because one product takes as long.
More products or a later end date than asked for never change an answer: each question names its
products and its own last day.

How a change is noticed: PostgreSQL counts the rows written to each table. The counts are compared
on every use, and a difference reads the history again. A commit reaches the counts within about ten
seconds, so a suggestion can be that much behind an import that finishes in the same moment. Applying
uses a new store (:class:`HistoryStore` made for that one apply), so it always reads fresh.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import fields
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.cpor.historical_import.product_evidence import SupportHistory, load_support_history
from app.services.cpor.historical_import.received_versions import ReceivedVersions
from app.services.imports.distributor_sales_inventory import ProductResolutionIndex
from app.services.imports.product_version_evidence import (
    Shipment,
    VersionEvidence,
    exact_namer,
    first_on_record,
    load_shipments_and_receipts,
    load_version_evidence,
)
from app.services.imports.provisional_entity_consolidation import build_distributor_id_to_canonical_key
from app.services.imports.received_products import ReceivedProducts

#: Every table the two readings use, also the ones behind ``shipment_evidence_current``.
HISTORY_TABLES = (
    "fact_customer_sellthrough",
    "import_customer_sellthrough_staging_line",
    "fact_sales_sellout",
    "import_distributor_si_staging_line",
    "fact_inventory_distributor",
    "fact_inventory_customer",
    "shipment_evidence_observation",
    "shipment_evidence_line",
)

_VERSION_SQL = text(
    """
    select s.relname, s.relid::bigint, s.n_tup_ins, s.n_tup_upd, s.n_tup_del,
           x.n_tup_ins + x.n_tup_upd + x.n_tup_del as mine
    from pg_stat_user_tables s join pg_stat_xact_user_tables x on x.relid = s.relid
    where s.relname = any(:tables) and s.schemaname = 'public'
    order by s.relname
    """
)


def history_version(db: Session) -> tuple[Any, ...] | None:
    """A value that changes when any history table is written. None: this transaction wrote to one
    itself, so nothing may be reused or kept."""
    rows = db.execute(_VERSION_SQL, {"tables": list(HISTORY_TABLES)}).all()
    if any(r.mine for r in rows):
        return None
    return tuple(tuple(r)[:5] for r in rows)


class HistoryStore:
    """One tenant's history as one user may see it. Safe to share between threads."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._version: tuple[Any, ...] | None = None
        self._checked = False
        self._index: ProductResolutionIndex | None = None
        self._tables: Any = None
        self._clear()

    def _clear(self) -> None:
        self._shipments: list[Shipment] | None = None
        self._receipts: list[Any] = []
        self._received: ReceivedVersions | None = None
        self._evidence: VersionEvidence | None = None
        self._evidence_products: frozenset[int] = frozenset()
        self._evidence_until: date | None = None
        self._on_record: dict[int, date] = {}
        self._support: SupportHistory | None = None
        self._support_products: frozenset[int] = frozenset()
        self._sellout_products: frozenset[int] = frozenset()
        self._support_until: date | None = None
        #: Decisions already made from this evidence: (products, scope) -> decision.
        self.decisions: dict[Any, Any] = {}

    def check(self, db: Session) -> None:
        """Drop what was read if any source changed. Called at the start of every use."""
        version = history_version(db)
        with self._lock:
            if version is None or version != self._version:
                self._clear()
            self._version = version

    def catalogue(self, index: ProductResolutionIndex) -> ProductResolutionIndex:
        """The catalogue already in use when this one says the same. It is reloaded every few minutes
        (for a restricted user on every request), mostly without a change."""
        with self._lock:
            if index is not self._index and index != self._index:
                # A name proves a version through the catalogue, so another catalogue is other evidence.
                self._index, self._tables, self._evidence = index, None, None
            return self._index or index

    def known_catalogue(self) -> ProductResolutionIndex | None:
        """The catalogue the screen was last worked out from. A save follows from that screen, so it
        need not wait for a new one to load."""
        with self._lock:
            return self._index

    def _shipped(self, db: Session, tenant_id: str) -> list[Shipment]:
        if self._shipments is None:
            self._shipments, self._receipts = load_shipments_and_receipts(db, tenant_id)
        return self._shipments

    def received_versions(
        self, db: Session, tenant_id: str, index: ProductResolutionIndex
    ) -> ReceivedVersions:
        """What each distributor received, read once. A distributor that got another name reads it again."""
        with self._lock:
            index = self.catalogue(index)
            read = self._received.received if self._received is not None else None
            if read is None or not read.still_holds_for(build_distributor_id_to_canonical_key(db)):
                self._shipped(db, tenant_id)
                read = ReceivedProducts(db, self._receipts).read_now()
            if self._received is None or self._received.received is not read or self._received.index is not index:
                self._received = ReceivedVersions(read, index)
            return self._received

    def name_tables(self, index: ProductResolutionIndex, build: Callable[[ProductResolutionIndex], Any]) -> Any:
        """What matching derives from the catalogue, built once for it."""
        with self._lock:
            if self.catalogue(index) is not index:
                return build(index)
            if self._tables is None:
                self._tables = build(index)
            return self._tables

    def version_evidence(
        self,
        db: Session,
        *,
        tenant_id: str,
        product_ids: Iterable[int],
        index: ProductResolutionIndex,
        until: date | None,
    ) -> tuple[VersionEvidence, dict[int, date], dict[Any, Any]]:
        """The evidence, the first day each version is on record, and the decisions made from it."""
        wanted = frozenset(int(p) for p in product_ids)
        with self._lock:
            index = self.catalogue(index)
            known = self._evidence
            if known is not None and self._evidence_until is not None and (
                until is None or until > self._evidence_until
            ):
                known = None
            missing = wanted if known is None else wanted - self._evidence_products
            if known is None or missing:
                read_until = until if known is None else self._evidence_until
                more = load_version_evidence(
                    db,
                    tenant_id=tenant_id,
                    product_ids=missing,
                    names_product=exact_namer(index),
                    until=read_until,
                    shipments=self._shipped(db, tenant_id),
                )
                if known is None:
                    self._evidence, self._evidence_products, self._evidence_until = more, wanted, until
                    self.decisions = {}
                else:
                    # Every record is kept under its product, so nothing decided before changes.
                    self._evidence = VersionEvidence(
                        **{f.name: {**getattr(known, f.name), **getattr(more, f.name)} for f in fields(more)}
                    )
                    self._evidence_products |= missing
                self._on_record = first_on_record(self._evidence)
            return self._evidence, self._on_record, self.decisions

    def support_history(
        self,
        db: Session,
        *,
        tenant_id: str,
        product_ids: Iterable[int],
        sellout_ids: Iterable[int],
        until: date,
    ) -> SupportHistory:
        """Earliest days for ``product_ids``; for ``sellout_ids`` only distributor sales are needed."""
        products, sellout = frozenset(product_ids), frozenset(sellout_ids)
        with self._lock:
            if (
                self._support is None
                or not products <= self._support_products
                or not sellout <= self._sellout_products
                or self._support_until is None
                or until > self._support_until
            ):
                # Names come and go while a person works: keep the products already asked for.
                products |= self._support_products
                sellout |= self._sellout_products
                until = max(until, self._support_until or until)
                self._support = load_support_history(
                    db, tenant_id, product_ids=products, sellout_ids=sellout, until=until,
                    shipped_lines=self._shipped(db, tenant_id),
                )
                self._support_products, self._sellout_products = products, sellout
                self._support_until = until
            return self._support


class Shared:
    """The last few values by key, made on first use."""

    def __init__(self, make: Callable[[], Any], size: int = 4) -> None:
        self._make, self._size = make, size
        self._lock = threading.Lock()
        self._items: OrderedDict[Any, Any] = OrderedDict()

    def get(self, key: Any) -> Any:
        with self._lock:
            value = self._items.pop(key, None)
            if value is None:
                value = self._make()
            self._items[key] = value
            while len(self._items) > self._size:
                self._items.popitem(last=False)
            return value

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def read_scope() -> tuple[Any, ...]:
    """Who is asking. The database hides rows by product line and role, so nothing read for one
    scope is ever used for another."""
    from app.core.product_line_scope import request_product_lines, request_role
    from app.core.tenant_scope import request_tenant_id

    return request_tenant_id.get(), request_role.get(), request_product_lines.get()


_stores = Shared(HistoryStore)


def shared_history(db: Session, tenant_id: str) -> HistoryStore:
    """This process's store for the tenant and the current scope, checked against the sources."""
    store: HistoryStore = _stores.get((tenant_id, read_scope()))
    store.check(db)
    return store


def clear_shared_history() -> None:
    _stores.clear()

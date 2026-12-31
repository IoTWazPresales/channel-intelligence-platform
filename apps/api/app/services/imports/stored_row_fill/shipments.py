"""Shipments: open lines of loaded reports that would get a product now.

The product comes from the import's own ``resolve_product_for_evidence``. A shipment figure exists
before its product is known, so nothing is added: the stored shipment gets its product.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any

from sqlalchemy import select, true, update
from sqlalchemy.orm import Session

from app.models.facts import FactInboundShipment
from app.models.ingestion import ImportJob
from app.models.shipment_evidence import ShipmentEvidenceLine as Line
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.imports.shipment_evidence_import import coalesce_shipment_evidence_date, resolve_product_for_evidence
from app.services.imports.shipment_evidence_rows import latest_observation_lateral
from app.services.imports.stored_row_fill.base import (
    CHANGED_SINCE,
    REPLACED,
    CodeFill,
    FillError,
    Found,
    Other,
    Scope,
    in_chunks,
)
from app.services.imports.stored_row_fill.sell_through import ids_in

_CODES = (("Part number", "item_code"), ("Barcode", "ean_code"), ("Barcode", "upc_code"), ("Model name", "sales_model_name"))
_DATES = ("pod_date", "est_pod_date", "promise_date", "schedule_ship_date", "ship_confirm_date", "erd_date", "exwork_date")


def read_lines(db: Session, tenant_id: str, *where: Any) -> list[Any]:
    """Lines of loaded reports with the codes and dates of their newest observation."""
    lateral, seen = latest_observation_lateral()
    jobs = select(ImportJob.id).where(
        ImportJob.tenant_id == tenant_id, ImportJob.stage == "loaded", ImportJob.status != "running"
    )
    return db.execute(
        select(
            Line.id, Line.import_job_id, Line.corpus_superseded_at, Line.product_id, Line.product_resolution_detail,
            *(getattr(seen, c) for _label, c in _CODES), *(getattr(seen, d) for d in _DATES),
        )
        .join(lateral, true())
        .where(Line.import_job_id.in_(jobs), *where)
    ).all()


def match_line(index: Any, line: Any, memo: dict[Any, Any]) -> tuple[int | None, str, str | None, str | None]:
    day = coalesce_shipment_evidence_date(**{d: getattr(line, d) for d in _DATES})
    codes = {c: getattr(line, c) for _label, c in _CODES}
    asked = (*codes.values(), day)
    if asked not in memo:
        memo[asked] = resolve_product_for_evidence(index, **codes, evidence_date=day)
    return memo[asked]


class Shipments:
    key = "shipments"
    label = "Shipments"

    def find(self, db: Session, tenant_id: str) -> Found:
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        memo: dict[Any, Any] = {}
        left_out: Counter[str] = Counter()
        fills: dict[str, CodeFill] = {}
        fill_of: dict[int, CodeFill] = {}
        matches: dict[int, tuple[Any, ...]] = {}
        open_rows = 0
        for row in read_lines(db, tenant_id, Line.product_id.is_(None)):
            replaced = row.corpus_superseded_at is not None
            open_rows += not replaced
            product, status, token, detail = match_line(index, row, memo)
            if product is None:
                continue
            if replaced:
                left_out[REPLACED] += 1
                continue
            step, shown = next(
                ((label, getattr(row, c)) for label, c in _CODES if getattr(row, c) == token), ("Product code", token)
            )
            key = f"{_product_token_key(token)}|{product}"
            fill = fills.get(key)
            if fill is None:
                fill = fills[key] = CodeFill(
                    key=key, code=shown or "", step=step, product_id=product,
                    # "product_resolved_part_number" says what ``step`` says.
                    note=None if (detail or "").startswith("product_resolved_") else detail,
                )
            i = int(row.id)
            fill.line_ids.append(i)
            fill.job_ids.add(int(row.import_job_id))
            fill_of[i], matches[i] = fill, (product, status, token, detail)
        for chunk in in_chunks(fill_of):
            for fact, line, quantity in db.execute(
                select(
                    FactInboundShipment.id, FactInboundShipment.shipment_evidence_line_id, FactInboundShipment.quantity
                ).where(
                    ids_in(FactInboundShipment.shipment_evidence_line_id, chunk), FactInboundShipment.product_id.is_(None)
                )
            ):
                # Every weekly report repeats a shipment: its units count once, from the stored shipment.
                fill_of[int(line)].facts_changed.add(str(fact))
                fill_of[int(line)].units += float(quantity or 0)
        return Found(list(fills.values()), dict(left_out), open_rows, matches)

    def account_names(self, db: Session, ids: set[int]) -> dict[int, str]:
        return {}

    def others(self, db: Session, tenant_id: str) -> Iterator[Other]:
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        memo: dict[Any, Any] = {}
        for row in read_lines(db, tenant_id, Line.product_id.is_not(None), Line.corpus_superseded_at.is_(None)):
            product, _status, token, _detail = match_line(index, row, memo)
            if product is not None and product != row.product_id:
                yield Other(token or "", int(row.product_id), product, 1, int(row.import_job_id))

    def scopes(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> list[Scope]:
        lines = {i for fill in picked for i in fill.line_ids}
        facts = {int(f) for fill in picked for f in fill.facts_changed}
        fact = FactInboundShipment.__table__
        return [Scope(fact, (ids_in(fact.c.id, facts),)), Scope(Line.__table__, (ids_in(Line.id, lines),))]

    def fill(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> None:
        groups: dict[tuple[Any, ...], set[int]] = {}
        for fill in picked:
            for i in fill.line_ids:
                groups.setdefault(found.context[i], set()).add(i)
        for (product, status, token, detail), ids in groups.items():
            values = {
                "product_id": product, "product_resolution_status": status,
                "product_resolution_token": token, "product_resolution_detail": detail,
            }
            changed = db.execute(
                update(Line)
                .where(ids_in(Line.id, ids), Line.product_id.is_(None), Line.corpus_superseded_at.is_(None))
                .values(**values).execution_options(synchronize_session=False)
            ).rowcount
            if changed != len(ids):
                raise FillError(CHANGED_SINCE)
            db.execute(
                update(FactInboundShipment)
                .where(
                    ids_in(FactInboundShipment.shipment_evidence_line_id, ids), FactInboundShipment.product_id.is_(None)
                )
                .values(**values).execution_options(synchronize_session=False)
            )
        db.expire_all()

    def after_undo(self, db: Session, tenant_id: str, gone: dict[str, list[dict[str, Any]]]) -> list[dict[str, int]]:
        return []

    def rework_derived(self, db: Session, tenant_id: str, touched: list[dict[str, int]]) -> None:
        """Nothing is worked out from a shipment's product and stored."""

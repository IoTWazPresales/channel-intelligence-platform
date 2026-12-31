"""Line-ups: open rows of the versions in use that would get a product now.

The product comes from the import's own ``lineup_row_product``. The row itself is the figure.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.commercial_lineup import CommercialLineupCase as Case
from app.models.commercial_lineup import CommercialLineupLine as Line
from app.models.ingestion import ImportJob
from app.services.commercial_planner.lineup_business_unit_resolution import lineup_row_product
from app.services.commercial_planner.lineup_entity_resolution import refresh_diagnostics_after_entity_update
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.imports.product_resolution_standard import (
    FLAG_PART_NUMBER_OVER_MODEL,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
    deciding_token,
    match_note,
)
from app.services.imports.distributor_sales_inventory import _product_token_key
from app.services.imports.received_products import ReceivedProducts
from app.services.imports.stored_row_fill.base import CHANGED_SINCE, REPLACED, CodeFill, FillError, Found, Other, Scope
from app.services.imports.stored_row_fill.sell_through import ids_in

_STEP = {SLOT_PART_NUMBER: "Part number", SLOT_SALES_MODEL: "Model name"}


def rows_of(db: Session, tenant_id: str, *where: Any) -> list[tuple[Line, Case]]:
    return [
        (line, case)
        for line, case in db.execute(
            select(Line, Case)
            .join(Case, Case.id == Line.case_id)
            .outerjoin(ImportJob, ImportJob.id == Case.import_job_id)
            .where(or_(ImportJob.tenant_id == tenant_id, ImportJob.id.is_(None)), *where)
            .order_by(Line.id)
        )
    ]


def in_use(case: Case) -> bool:
    return case.commercial_status != "superseded" and case.superseded_by_case_id is None


def match_row(index: Any, received: ReceivedProducts, line: Line, case: Case) -> Any:
    day = case.inferred_period_start
    return lineup_row_product(
        index, sku=line.sku_raw, part_number=line.part_number_raw, model=line.model_raw, as_of=day,
        tie_break=received.tie_break(line.distributor_id, day) if line.distributor_id is not None else None,
    )


class LineUps:
    key = "line_ups"
    label = "Line-ups"

    def find(self, db: Session, tenant_id: str) -> Found:
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        received = ReceivedProducts(db)
        left_out: Counter[str] = Counter()
        fills: dict[str, CodeFill] = {}
        context: dict[int, tuple[Line, Any]] = {}
        open_rows = 0
        for line, case in rows_of(db, tenant_id, Line.product_id.is_(None)):
            open_rows += in_use(case)
            match = match_row(index, received, line, case)
            if match.product_id is None:
                continue
            if not in_use(case):
                left_out[REPLACED] += 1
                continue
            product, token = int(match.product_id), deciding_token(match) or ""
            slot = next((o.slot for o in match.outcomes if o.token == token and product in o.product_ids), None)
            key = f"{_product_token_key(token)}|{product}"
            fill = fills.setdefault(
                key,
                CodeFill(key=key, code=token, step=_STEP.get(slot, "Product code"), product_id=product,
                         note=match_note(match, index)),
            )
            fill.line_ids.append(int(line.id))
            if case.import_job_id is not None:
                fill.job_ids.add(int(case.import_job_id))
            fill.units += float(line.quantity_units or 0)
            fill.facts_changed.add(str(line.id))
            context[int(line.id)] = (line, match)
        return Found(list(fills.values()), dict(left_out), open_rows, context)

    def account_names(self, db: Session, ids: set[int]) -> dict[int, str]:
        return {}

    def others(self, db: Session, tenant_id: str) -> Iterator[Other]:
        index = get_product_resolution_index(db, tenant_id=tenant_id)
        received = ReceivedProducts(db)
        for line, case in rows_of(db, tenant_id, Line.product_id.is_not(None)):
            if not in_use(case):
                continue
            match = match_row(index, received, line, case)
            if match.product_id is not None and int(match.product_id) != line.product_id:
                yield Other(deciding_token(match) or "", int(line.product_id), int(match.product_id), 1, case.import_job_id)

    def scopes(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> list[Scope]:
        return [Scope(Line.__table__, (ids_in(Line.id, {i for fill in picked for i in fill.line_ids}),))]

    def fill(self, db: Session, found: Found, picked: list[CodeFill], tenant_id: str) -> None:
        wanted = {i: fill.product_id for fill in picked for i in fill.line_ids}
        still_open = set(
            db.scalars(select(Line.id).where(ids_in(Line.id, wanted), Line.product_id.is_(None)).with_for_update())
        )
        if still_open != set(wanted):
            raise FillError(CHANGED_SINCE)
        for i, product in wanted.items():
            line, match = found.context[i]
            line.product_id = product
            if any(f.get("code") == FLAG_PART_NUMBER_OVER_MODEL for f in match.flags):
                line.diagnostic_codes = [*(line.diagnostic_codes or []), FLAG_PART_NUMBER_OVER_MODEL]
            refresh_diagnostics_after_entity_update(line)
        db.flush()

    def after_undo(self, db: Session, tenant_id: str, gone: dict[str, list[dict[str, Any]]]) -> list[dict[str, int]]:
        return []

    def rework_derived(self, db: Session, tenant_id: str, touched: list[dict[str, int]]) -> None:
        """Nothing is worked out from a line-up row and stored."""

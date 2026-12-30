"""The product of a distributor sales or stock line (D-068, Warren 2026-12-29).

The one product matcher decides; this module only gives it the tie-break for rows that name a
distributor. When several products are left, what that distributor received comes before the
catalogue dates. The steps, in order, and each only among the products left:

1. received in the month of the line (``received_that_month``);
2. receipts of the distributor that cover the date and the quantity (``receipts``);
3. the period in which each product was in stock (``stock_period``);
4. what people chose for this code in the two last weekly files (``earlier_weekly_files``).

Import, validate, the weekly paths and the re-check after import all call ``resolve`` on one
context per job. Everything is loaded once per job: no query per row or per code.

A code a person ignored on the job stays ignored, also when the catalogue names a product for it
now. A link a person saved is part of the matcher itself.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.import_distributor_si import ImportEntityMappingCandidate
from app.models.ingestion import ImportJob
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionEvidence,
    ProductResolutionIndex,
    _norm_key,
    _product_snapshot_for_dsi_context,
    _product_token_key,
)
from app.services.imports.dsi_product_shipment_tiebreak import product_received_in_month
from app.services.imports.product_resolution_standard import (
    DECIDED_DATES,
    DECIDED_SAVED_LINK,
    FLAG_OUTSIDE_LIFECYCLE,
    FLAG_PART_NUMBER_OVER_MODEL,
    RESULT_UNMATCHED,
    SLOT_ANY,
    STATUS_NO_MATCH,
    ProductIdentifierMatch,
    TieBreak,
    match_note,
    resolve_product_by_identifiers,
)

STEP_MONTH = "received_that_month"
STEP_RECEIPTS = "receipts"
STEP_STOCK_PERIOD = "stock_period"
STEP_EARLIER_FILES = "earlier_weekly_files"

ERROR_SEVERAL = "ambiguous_product_match"
ERROR_UNKNOWN = "unresolved_product"
ERROR_NO_CODE = "missing_product_token"
#: A person ignored the code on this job, and the catalogue names a product for it now.
ERROR_IGNORED = "product_ignored_by_person"
TAG_EARLIER_FILES = "product_resolved_weekly_auto"
TAG_DATES = "product_resolved_catalogue_dates"
#: Diagnostic with the plain words of a part number that decided over a model name.
NOTE_PREFIX = "product_match_note:"

_Prior = tuple[int, int, int | None]  # (import job, product, distributor)
#: The stored quantity has four decimals; the re-check reads that one, so the import uses it too.
_STORED_QUANTITY = Decimal("0.0001")


@dataclass(frozen=True)
class DsiProductResult:
    product_id: int | None
    error: str | None
    #: The diagnostic code that says which step decided; None without a product.
    tag: str | None
    evidence: ProductResolutionEvidence | None = None
    match: ProductIdentifierMatch | None = None
    #: Information for a person, never a task.
    notes: tuple[str, ...] = ()
    #: Why a person left this code out of the job; the row then never gets a product.
    ignored_reason: str | None = None

    @property
    def outside_dates(self) -> bool:
        """The product is retired or outside its catalogue dates."""
        return self.match is not None and any(f.get("code") == FLAG_OUTSIDE_LIFECYCLE for f in self.match.flags)

    def diagnostics(self) -> list[str]:
        """The codes this decision adds to the line."""
        return [c for c in (self.error or self.tag, *self.notes) if c]


@dataclass
class DsiProductMatchContext:
    """What one job needs to match its lines. ``db`` is only for a single line without a cache."""

    index: ProductResolutionIndex
    corr_cache: Any = None
    receipt_index: Any = None
    window_index: Any = None
    #: Reads the receipts and stock periods, when the caller did not: once, and only when a line needs them.
    load_received: Callable[[], tuple[Any, Any]] | None = None
    dist_id_to_canonical: dict[int, str] = field(default_factory=dict)
    priors: dict[str, list[_Prior]] = field(default_factory=dict)
    #: Codes a person ignored on this job, with the reason.
    ignored: dict[str, str] = field(default_factory=dict)
    db: Session | None = None
    _memo: dict[tuple, DsiProductResult] = field(default_factory=dict)
    _needs_quantity: set[tuple] = field(default_factory=set)

    def received(self) -> tuple[Any, Any]:
        """The receipts and the stock periods per distributor."""
        if self.load_received is not None:
            self.receipt_index, self.window_index = self.load_received()
            self.load_received = None
        return self.receipt_index, self.window_index

    def resolve(
        self,
        raw: str | None,
        second: str | None = None,
        *,
        evidence_date: date | None,
        distributor_id: int | None,
        qty_sold: Any = None,
        had_product: bool = False,
    ) -> DsiProductResult:
        """``second`` is the line's other product code, when its file has two product columns.

        ``had_product``: the row already had a product when a person ignored the code; ignoring only
        ever covered the rows without one.
        """
        code = _norm_key(raw)
        if not code:
            return DsiProductResult(None, ERROR_NO_CODE, None)
        found = self._resolve(str(raw), second, evidence_date, distributor_id, qty_sold)
        reason = self.ignored.get(code[:512]) if self.ignored and not had_product else None
        if reason is None:
            return found
        return replace(
            found, product_id=None, error=found.error or ERROR_IGNORED, tag=None, notes=(), ignored_reason=reason
        )

    def _resolve(
        self,
        raw: str,
        second: str | None,
        evidence_date: date | None,
        distributor_id: int | None,
        qty_sold: Any,
    ) -> DsiProductResult:
        stored = Decimal(str(qty_sold)).quantize(_STORED_QUANTITY, ROUND_HALF_UP) if qty_sold is not None else None
        quantity = float(stored) if stored is not None and stored > 0 else None
        # The codes as the matcher reads them: two saved links may differ only in their spaces.
        key = (_product_token_key(raw), _product_token_key(second), evidence_date, distributor_id)
        full = (*key, quantity) if key in self._needs_quantity else key
        held = self._memo.get(full)
        if held is None:
            asked = _Asked(self, raw, evidence_date, distributor_id, quantity)
            held = self._decide(raw, second, evidence_date, asked)
            if asked.quantity_mattered:
                self._needs_quantity.add(key)
                full = (*key, quantity)
            self._memo[full] = held
        return held

    def _decide(
        self, raw: str, second: str | None, evidence_date: date | None, asked: _Asked
    ) -> DsiProductResult:
        if second and resolve_product_by_identifiers(self.index, [(SLOT_ANY, raw)]).decided_by == DECIDED_SAVED_LINK:
            second = None  # what a person chose for the first code stays, whatever the other column says
        match = resolve_product_by_identifiers(
            self.index, [(SLOT_ANY, raw), (SLOT_ANY, second)], as_of=evidence_date, tie_break=asked
        )
        if match.product_id is not None:
            notes: tuple[str, ...] = ()
            if any(f.get("code") == FLAG_PART_NUMBER_OVER_MODEL for f in match.flags):
                notes = (FLAG_PART_NUMBER_OVER_MODEL, NOTE_PREFIX + str(match_note(match, self.index)))
            return DsiProductResult(int(match.product_id), None, asked.tag or _tag(match), None, match, notes)
        if match.result == RESULT_UNMATCHED:
            # No catalogue product has the code, but people chose the same product for it twice.
            pick = asked.earlier_files(None)
            if pick is not None:
                return DsiProductResult(pick.product_id, None, TAG_EARLIER_FILES, None, match)
            evidence = (
                ProductResolutionEvidence(prior_resolution_conflict=asked.prior_conflict) if asked.prior_conflict else None
            )
            return DsiProductResult(None, ERROR_UNKNOWN, None, evidence, match)
        ids = match.suggested_product_ids or tuple(
            sorted({p for o in match.outcomes for p in o.product_ids})
        )
        evidence = ProductResolutionEvidence(
            ambiguous_eligible=_products_left(self.index, match, ids),
            receipt_disambiguation=asked.receipts,
            temporal_supersession=asked.stock_periods,
            prior_resolution_conflict=asked.prior_conflict,
        )
        return DsiProductResult(None, ERROR_SEVERAL, None, evidence, match)


class _Asked:
    """The tie-break of one line; keeps what each step found."""

    def __init__(
        self,
        ctx: DsiProductMatchContext,
        raw: str,
        evidence_date: date | None,
        distributor_id: int | None,
        quantity: float | None,
    ) -> None:
        self.ctx, self.raw = ctx, raw
        self.day, self.distributor_id, self.quantity = evidence_date, distributor_id, quantity
        self.tag: str | None = None
        self.receipts: dict[str, Any] | None = None
        self.stock_periods: dict[str, Any] | None = None
        self.prior_conflict: list[dict[str, Any]] | None = None
        self.quantity_mattered = False

    def __call__(self, ids: tuple[int, ...], codes: tuple[str, ...]) -> TieBreak | None:
        if self.distributor_id is not None and self.day is not None:
            pick = self._month(ids, codes) or self._receipts(ids, codes) or self._stock_period(ids)
            if pick is not None:
                return pick
        pick = self.earlier_files(ids)
        if pick is not None:
            self.tag = TAG_EARLIER_FILES
        return pick

    def _month(self, ids: tuple[int, ...], codes: tuple[str, ...]) -> TieBreak | None:
        for code in codes:
            pick, scope = product_received_in_month(
                self.ctx.db, self.distributor_id, self.day, code, list(ids), corr_cache=self.ctx.corr_cache
            )
            if pick is not None:
                self.tag = f"product_resolved_{_tier(self.ctx.index, code)}_shipment_disambiguated"
                return TieBreak(int(pick), STEP_MONTH, {"code": code, "scope": scope})
        return None

    def _receipts(self, ids: tuple[int, ...], codes: tuple[str, ...]) -> TieBreak | None:
        from app.services.imports.dsi_distributor_receipt_disambiguation import try_receipt_disambiguate_product

        for code in codes:
            def ask(quantity: float | None) -> Any:
                return try_receipt_disambiguate_product(
                    self.ctx.received()[0],
                    distributor_id=self.distributor_id,
                    dist_id_to_canonical=self.ctx.dist_id_to_canonical,
                    raw_product_token=code,
                    eligible_product_ids=list(ids),
                    evidence_date=self.day,
                    ambiguous_eligible={"product_ids": list(ids)},
                    sell_out_qty=quantity,
                )

            found = ask(self.quantity)
            self.receipts = found.evidence or self.receipts
            survivors = (found.evidence or {}).get("overlap_refine_survivors")
            self.quantity_mattered = self.quantity_mattered or survivors is not None
            if found.product_id is not None and found.resolve_reason:
                self.tag = found.resolve_reason
                return TieBreak(int(found.product_id), STEP_RECEIPTS, {"code": code, "reason": found.resolve_reason})
        return None

    def _stock_period(self, ids: tuple[int, ...]) -> TieBreak | None:
        from app.services.imports.dsi_temporal_supersession import try_temporal_supersession_product

        found = try_temporal_supersession_product(
            self.ctx.received()[1],
            distributor_id=self.distributor_id,
            dist_id_to_canonical=self.ctx.dist_id_to_canonical,
            eligible_product_ids=list(ids),
            evidence_date=self.day,
            ambiguous_eligible={"product_ids": list(ids)},
        )
        self.stock_periods = found.evidence or self.stock_periods
        if found.product_id is None or not found.resolve_reason:
            return None
        self.tag = found.resolve_reason
        return TieBreak(int(found.product_id), STEP_STOCK_PERIOD, {"reason": found.resolve_reason})

    def earlier_files(self, ids: tuple[int, ...] | None) -> TieBreak | None:
        """The product chosen for this code in both of the last two weekly files; ``ids`` limits it."""
        chosen: list[_Prior] = []
        for prior in self.ctx.priors.get(_norm_key(self.raw)[:512], ()):
            # Never what was chosen for another distributor, nor when only one of the two is known.
            if prior[2] != (int(self.distributor_id) if self.distributor_id is not None else None):
                continue
            if chosen and chosen[0][0] == prior[0]:
                continue
            chosen.append(prior)
            if len(chosen) == 2:
                break
        if len(chosen) < 2:
            return None
        if chosen[0][1] != chosen[1][1]:
            self.prior_conflict = [
                {"import_job_id": j, "product_id": p, "distributor_id": d} for j, p, d in chosen
            ]
            return None
        if ids is not None and chosen[0][1] not in ids:
            return None
        return TieBreak(chosen[0][1], STEP_EARLIER_FILES, {"import_job_ids": [chosen[0][0], chosen[1][0]]})


def _tier(index: ProductResolutionIndex, code: str) -> str:
    """The catalogue field that holds ``code``."""
    outcomes = resolve_product_by_identifiers(index, [(SLOT_ANY, code)], use_steward_alias=False).outcomes
    return (outcomes[0].tier if outcomes else None) or "sales_model_name"


def _tag(match: ProductIdentifierMatch) -> str:
    if match.decided_by == DECIDED_SAVED_LINK:
        return "product_resolved_steward_alias"
    if match.decided_by == DECIDED_DATES:
        return TAG_DATES
    return f"product_resolved_{match.tier}"


def _products_left(
    index: ProductResolutionIndex, match: ProductIdentifierMatch, ids: tuple[int, ...]
) -> dict[str, Any]:
    named = next((o for o in match.outcomes if o.status != STATUS_NO_MATCH and o.tier), None)
    rows = [index.products_by_id[i] for i in ids if i in index.products_by_id]
    return {
        "tier": named.tier if named is not None else "sales_model_name",
        "product_ids": list(ids),
        "eligible_products": [_product_snapshot_for_dsi_context(p) for p in rows[:12]],
    }


def products_left_for_code(
    index: ProductResolutionIndex, raw: str | None, evidence_date: date | None
) -> dict[str, Any] | None:
    """The products a code leaves open before any tie-break or date, or None when it names one or none."""
    left: list[tuple[int, ...]] = []

    def note(ids: tuple[int, ...], _codes: tuple[str, ...]) -> None:
        left.append(ids)

    match = resolve_product_by_identifiers(index, [(SLOT_ANY, raw)], as_of=evidence_date, tie_break=note)
    return _products_left(index, match, left[0]) if left else None


def product_for_code(
    index: ProductResolutionIndex,
    raw: str | None,
    evidence_date: date | None = None,
    *,
    distributor_id: int | None = None,
    db: Session | None = None,
) -> DsiProductResult:
    """One code outside a job's rows (the mapping plan). With ``db`` and a distributor also the month step."""
    return DsiProductMatchContext(index=index, db=db).resolve(
        raw, evidence_date=evidence_date, distributor_id=distributor_id
    )


def second_product_code(raw: str | None, first_cell: str | None, second_cell: str | None) -> str | None:
    """The line's other product code: both product columns are filled and differ."""
    if not first_cell or not second_cell or _norm_key(second_cell) == _norm_key(raw):
        return None
    return second_cell


def _earlier_weekly_choices(db: Session, job: ImportJob) -> dict[str, list[_Prior]]:
    """Per code, the products people chose in earlier weekly files of this source, newest file first."""
    from app.services.imports.dsi_weekly_auto_resolution import intelligence_tier_from_job, weekly_auto_resolution_active

    if job.source_id is None or not weekly_auto_resolution_active(job) or intelligence_tier_from_job(job) != "automatic":
        return {}
    c = ImportEntityMappingCandidate
    rows = db.execute(
        select(
            c.normalized_key, c.import_job_id, c.suggested_entity_id,
            c.context["dominant_unresolved_distributor_id"], c.context["unresolved_distributor_ids"],
        )
        .join(ImportJob, ImportJob.id == c.import_job_id)
        .where(
            c.entity_type == "product_identifier",
            c.source_definition_id == int(job.source_id),
            # Not a later file: the re-check of this one must find what its import found.
            c.import_job_id < int(job.id),
            func.lower(func.btrim(ImportJob.staged_metadata["dsi_workflow_mode"].astext)) == "weekly",
            c.status == "resolved",
            c.suggested_entity_id.isnot(None),
        )
        .order_by(ImportJob.completed_at.desc().nullslast(), c.id.desc())
    ).all()
    out: dict[str, list[_Prior]] = defaultdict(list)
    for code, job_id, product_id, only, several in rows:
        if len(out[code]) < 50:
            distributors = [only] if only is not None else several or [None]
            out[code].extend((int(job_id), int(product_id), int(d) if d is not None else None) for d in distributors)
    return dict(out)


def build_dsi_product_match_context(
    db: Session,
    job: ImportJob,
    *,
    index: ProductResolutionIndex | None = None,
    corr_cache: Any = None,
    receipt_index: Any = None,
    window_index: Any = None,
    dist_id_to_canonical: dict[int, str] | None = None,
    ignored: dict[str, str] | None = None,
) -> DsiProductMatchContext:
    """Load once per job what the steps need; pass what the caller already holds."""
    from app.services.imports.dsi_distributor_receipt_disambiguation import DistributorReceiptProductIndex
    from app.services.imports.dsi_temporal_supersession import ProductShipmentWindowIndex
    from app.services.imports.product_resolution_index_cache import get_product_resolution_index
    from app.services.imports.provisional_entity_consolidation import build_distributor_id_to_canonical_key

    canonical = dist_id_to_canonical if dist_id_to_canonical is not None else build_distributor_id_to_canonical_key(db)
    return DsiProductMatchContext(
        index=index if index is not None else get_product_resolution_index(db, tenant_id=job.tenant_id),
        corr_cache=corr_cache,
        receipt_index=receipt_index,
        window_index=window_index,
        load_received=None
        if receipt_index is not None and window_index is not None
        else lambda: (
            DistributorReceiptProductIndex.load(db, canonical),
            ProductShipmentWindowIndex.load(db, canonical),
        ),
        dist_id_to_canonical=canonical,
        priors=_earlier_weekly_choices(db, job),
        ignored=dict(ignored or {}),
        db=db if corr_cache is None else None,
    )

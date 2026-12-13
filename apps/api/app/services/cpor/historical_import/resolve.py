"""Deterministic entity resolution for historical CPOR staging (never auto-create)."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.dimensions import DimCustomer, DimDistributor
from app.services.cpor.claim_evidence import load_product_resolution_index, resolve_claim_product_id
from app.services.cpor.historical_import.token_surrogate import (
    get_or_create_token_surrogate,
    load_token_surrogate_ids,
    surrogate_key,
)
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    ProductResolutionProductRow,
    _product_token_key,
)
from app.services.imports.dsi_product_running_change import (
    IGNORE_REASON_NO_CATALOGUE,
    STEWARD_IGNORED_LINE_DIAG_PREFIX,
    steward_ignored_line_diagnostic,
)
from app.services.imports.dsi_product_token_identity import product_identity_lookup_keys

PlanClass = Literal["ready_to_map", "ambiguous_eligible", "no_match", "needs_review"]

# Align with web confidenceBand / AI_AUTO_RESOLVE_THRESHOLD.
_HIGH_SCORE = 0.90
_MEDIUM_SCORE = 0.70
_MAX_SUGGESTIONS = 5
_MIN_PREFIX_LEN = 3

PLAN_CLASS_ORDER: tuple[PlanClass, ...] = (
    "ready_to_map",
    "ambiguous_eligible",
    "needs_review",
    "no_match",
)


def _norm(token: str | None) -> str:
    return " ".join(str(token or "").strip().upper().split())


def _load_party_token_index(
    db: Session, *, model: type[DimCustomer] | type[DimDistributor]
) -> tuple[dict[str, list[int]], dict[int, str]]:
    from app.services.merge_redirect import build_redirect_map

    merged_col = (
        DimCustomer.merged_into_customer_id
        if model is DimCustomer
        else DimDistributor.merged_into_distributor_id
    )
    rows = list(db.execute(select(model.id, model.code, model.name, merged_col)).all())
    redirect = build_redirect_map((int(did), mid) for did, _code, _name, mid in rows)
    idx: dict[str, list[int]] = defaultdict(list)
    labels: dict[int, str] = {}
    raw_labels: dict[int, str] = {}
    for did, code, name, _mid in rows:
        dim_id = int(did)
        raw_labels[dim_id] = str(name or "").strip() or str(code or "").strip() or str(dim_id)
    for dim_id, label in raw_labels.items():
        tid = int(redirect.get(dim_id, dim_id))
        labels.setdefault(tid, raw_labels.get(tid, label))
    for did, code, name, _mid in rows:
        tid = int(redirect.get(int(did), int(did)))
        for raw in (code, name):
            key = _norm(raw)
            if key and tid not in idx[key]:
                idx[key].append(tid)
    return idx, labels


def _load_customer_token_index(db: Session) -> dict[str, list[int]]:
    idx, _labels = _load_party_token_index(db, model=DimCustomer)
    return idx


def _load_distributor_token_index(db: Session) -> dict[str, list[int]]:
    idx, _labels = _load_party_token_index(db, model=DimDistributor)
    return idx


def _product_label(row: ProductResolutionProductRow | None, dim_id: int) -> str:
    if row is None:
        return str(dim_id)
    return (
        (row.sales_model_name or "").strip()
        or (row.marketing_name or "").strip()
        or (row.model_name or "").strip()
        or (row.sku or "").strip()
        or str(dim_id)
    )


def _suggestion(dim_id: int, label: str, score: float, reason: str) -> dict[str, Any]:
    return {
        "dim_id": int(dim_id),
        "label": label,
        "score": round(float(score), 4),
        "reason": reason,
    }


def _score_fuzzy_key(token_key: str, index_key: str) -> tuple[float, str] | None:
    """Deterministic prefix / similarity score. None = below medium bar."""
    if not token_key or not index_key or token_key == index_key:
        return None
    if len(token_key) >= _MIN_PREFIX_LEN and (
        index_key.startswith(token_key) or token_key.startswith(index_key)
    ):
        return 0.92, "prefix_match"
    ratio = SequenceMatcher(None, token_key, index_key).ratio()
    if ratio >= _HIGH_SCORE:
        return float(ratio), "fuzzy_high"
    if ratio >= _MEDIUM_SCORE:
        return float(ratio), "fuzzy_medium"
    return None


class _FuzzyTable:
    """An index's keys, once, in the index's order, with what the exact pruning needs: a
    character-count matrix (for difflib's ``quick_ratio`` bound) and sorted keys (for prefixes)."""

    __slots__ = ("keys", "ids", "_lengths", "_counts", "_column", "_sorted", "_positions")

    # Past this many matrix cells (keys x distinct characters) no matrix is built and every key is
    # scored, as before D-069: the pruning is an optimisation, never a change of result.
    MAX_CELLS = 25_000_000

    def __init__(self, key_to_ids: dict[str, list[int]] | dict[str, tuple[int, ...]]) -> None:
        import numpy as np

        self.keys = [str(k) for k in key_to_ids]
        self.ids = [tuple(v) for v in key_to_ids.values()]
        self._column: dict[str, int] = {}
        for key in self.keys:
            for ch in key:
                self._column.setdefault(ch, len(self._column))
        self._counts = None
        if len(self.keys) * max(1, len(self._column)) <= self.MAX_CELLS:
            counts = np.zeros((len(self.keys), max(1, len(self._column))), dtype=np.int32)
            for row, key in enumerate(self.keys):
                for ch, n in Counter(key).items():
                    counts[row, self._column[ch]] = n
            self._counts = counts
        self._lengths = np.fromiter((len(k) for k in self.keys), dtype=np.int64, count=len(self.keys))
        self._sorted = sorted((k, i) for i, k in enumerate(self.keys))
        self._positions: dict[str, list[int]] = defaultdict(list)
        for i, k in enumerate(self.keys):
            self._positions[k].append(i)

    def _prefix_positions(self, token_key: str) -> set[int]:
        """Keys that start with the token, or that the token starts with."""
        from bisect import bisect_left

        out: set[int] = set()
        i = bisect_left(self._sorted, (token_key, -1))
        while i < len(self._sorted) and self._sorted[i][0].startswith(token_key):
            out.add(self._sorted[i][1])
            i += 1
        for n in range(1, len(token_key) + 1):
            out.update(self._positions.get(token_key[:n], ()))
        return out

    def positions(self, token_key: str) -> list[int]:
        """Positions, in index order, of the keys :func:`_score_fuzzy_key` may score for this
        token. A key is left out only when its ``SequenceMatcher(None, token, key).ratio()`` is
        provably below ``_MEDIUM_SCORE``: difflib's ``quick_ratio`` (shared characters) is an
        upper bound on ``ratio`` with the same denominator. Prefix matches are always kept."""
        import numpy as np

        if not token_key or not self.keys:
            return []
        if self._counts is None:
            return list(range(len(self.keys)))
        matches = np.zeros(len(self.keys), dtype=np.int64)
        for ch, n in Counter(token_key).items():
            col = self._column.get(ch)
            if col is not None:
                matches += np.minimum(self._counts[:, col], n)
        total = self._lengths + len(token_key)
        keep = set(np.flatnonzero((2.0 * matches) / total >= _MEDIUM_SCORE).tolist())
        if len(token_key) >= _MIN_PREFIX_LEN:
            keep |= self._prefix_positions(token_key)
        return sorted(keep)


def _fuzzy_table(key_to_ids: dict[str, list[int]] | dict[str, tuple[int, ...]]) -> _FuzzyTable:
    return _FuzzyTable(key_to_ids)


def _fuzzy_suggestions_from_index(
    *,
    token_key: str,
    key_to_ids: dict[str, list[int]] | dict[str, tuple[int, ...]] | None = None,
    labels: dict[int, str],
    table: _FuzzyTable | None = None,
) -> list[dict[str, Any]]:
    """``table`` (from :func:`_fuzzy_table`) replaces ``key_to_ids`` when a caller scores many
    tokens against one index; the result is the same."""
    if table is None:
        table = _fuzzy_table(key_to_ids or {})
    best: dict[int, dict[str, Any]] = {}
    for pos in table.positions(token_key):
        index_key, raw_ids = table.keys[pos], table.ids[pos]
        scored = _score_fuzzy_key(token_key, index_key)
        if scored is None:
            continue
        score, reason = scored
        for dim_id in raw_ids:
            did = int(dim_id)
            prev = best.get(did)
            if prev is None or score > float(prev["score"]):
                best[did] = _suggestion(did, labels.get(did, str(did)), score, reason)
    ranked = sorted(best.values(), key=lambda s: (-float(s["score"]), int(s["dim_id"])))
    return ranked[:_MAX_SUGGESTIONS]


def _classify_from_suggestions(
    suggestions: list[dict[str, Any]],
    *,
    forced_class: PlanClass | None = None,
) -> tuple[PlanClass, float | None, str | None]:
    if forced_class is not None:
        top = suggestions[0] if suggestions else None
        return (
            forced_class,
            float(top["score"]) if top else None,
            str(top["reason"]) if top else None,
        )
    if not suggestions:
        return "no_match", None, None
    top = suggestions[0]
    confidence = float(top["score"])
    match_reason = str(top["reason"])
    high = [s for s in suggestions if float(s["score"]) >= _HIGH_SCORE]
    if len(high) == 1:
        return "ready_to_map", confidence, match_reason
    return "needs_review", confidence, match_reason


def suggest_party_token(
    token: str,
    *,
    index: dict[str, list[int]],
    labels: dict[int, str],
    fuzzy_table: _FuzzyTable | None = None,
) -> dict[str, Any]:
    """Ranked suggestions + plan_class for a customer/distributor token (never creates dims)."""
    key = _norm(token)
    exact_ids = list(index.get(key) or [])
    if len(exact_ids) > 1:
        suggestions = [
            _suggestion(did, labels.get(did, str(did)), 1.0, "exact_key_collision")
            for did in exact_ids
        ]
        plan_class, confidence, match_reason = _classify_from_suggestions(
            suggestions, forced_class="ambiguous_eligible"
        )
    elif len(exact_ids) == 1:
        did = exact_ids[0]
        suggestions = [_suggestion(did, labels.get(did, str(did)), 1.0, "exact_key")]
        plan_class, confidence, match_reason = _classify_from_suggestions(
            suggestions, forced_class="ready_to_map"
        )
    else:
        suggestions = _fuzzy_suggestions_from_index(
            token_key=key, key_to_ids=index, labels=labels, table=fuzzy_table
        )
        plan_class, confidence, match_reason = _classify_from_suggestions(suggestions)
    return {
        "suggestions": suggestions,
        "confidence": confidence,
        "plan_class": plan_class,
        "match_reason": match_reason,
    }


def _product_exact_ids(
    product_index: ProductResolutionIndex, token: str
) -> tuple[list[int], str]:
    """Return (ids, tier_reason) for exact identity hits used by claim resolve.

    Uses the shared ``product_identity_lookup_keys`` path (full token → channel-suffix
    strip → one-level ``-``/``_`` trailer base → derived codes) so CPOR steward matches
    DSI identity (P1-D001 / trailer strip). Full-key hits short-circuit before trailer
    bases are needed — OEM hyphens are not blindly peeled.
    """
    keys = product_identity_lookup_keys(token)
    full = keys[0] if keys else ""
    for key in keys:
        sm_ids = [int(x) for x in (product_index.sales_model_name_to_ids.get(key) or ())]
        if len(sm_ids) >= 1:
            if key == full:
                return sm_ids, "sales_model_name"
            return sm_ids, "trailer_stripped"

    _pid, _tok, status = resolve_claim_product_id(product_index, item_code=token)
    if status == "ambiguous":
        sku_key = _product_token_key(token)
        part_ids = [int(x) for x in (product_index.part_number_to_ids.get(sku_key) or ())]
        if part_ids:
            return part_ids, "part_number"
    if status == "resolved" and _pid is not None:
        return [int(_pid)], "item_code"
    return [], "none"


@dataclass(frozen=True, slots=True)
class ProductSuggestionTables:
    """What :func:`suggest_product_token` derives from the index, built once for many tokens."""

    labels: dict[int, str]
    fuzzy: _FuzzyTable


def product_suggestion_tables(product_index: ProductResolutionIndex) -> ProductSuggestionTables:
    labels = {
        pid: _product_label(row, pid) for pid, row in product_index.products_by_id.items()
    }
    # Bounded fuzzy over sales-model / model / marketing identity maps only.
    merged: dict[str, list[int]] = defaultdict(list)
    for mmap in (
        product_index.sales_model_name_to_ids,
        product_index.model_name_to_ids,
        product_index.marketing_name_to_ids,
    ):
        for k, ids in mmap.items():
            for did in ids:
                if int(did) not in merged[str(k)]:
                    merged[str(k)].append(int(did))
    return ProductSuggestionTables(labels=labels, fuzzy=_fuzzy_table(merged))


def suggest_product_token(
    token: str,
    *,
    product_index: ProductResolutionIndex,
    tables: ProductSuggestionTables | None = None,
) -> dict[str, Any]:
    """Ranked suggestions + plan_class for a sales-model token (never creates dims).
    ``tables`` (from :func:`product_suggestion_tables` on the same index) saves rebuilding them
    per token."""
    if tables is None:
        tables = product_suggestion_tables(product_index)
    labels = tables.labels
    exact_ids, tier = _product_exact_ids(product_index, token)
    if len(exact_ids) > 1:
        suggestions = [
            _suggestion(did, labels.get(did, str(did)), 1.0, f"exact_key_collision:{tier}")
            for did in exact_ids
        ]
        plan_class, confidence, match_reason = _classify_from_suggestions(
            suggestions, forced_class="ambiguous_eligible"
        )
    elif len(exact_ids) == 1:
        did = exact_ids[0]
        suggestions = [_suggestion(did, labels.get(did, str(did)), 1.0, f"exact_key:{tier}")]
        plan_class, confidence, match_reason = _classify_from_suggestions(
            suggestions, forced_class="ready_to_map"
        )
    else:
        suggestions = _fuzzy_suggestions_from_index(
            token_key=_product_token_key(token),
            labels=labels,
            table=tables.fuzzy,
        )
        plan_class, confidence, match_reason = _classify_from_suggestions(suggestions)
    return {
        "suggestions": suggestions,
        "confidence": confidence,
        "plan_class": plan_class,
        "match_reason": match_reason,
    }


def enrich_unresolved_candidate(
    *,
    entity: str,
    token: str,
    row_count: int,
    product_index: ProductResolutionIndex | None = None,
    customer_index: dict[str, list[int]] | None = None,
    customer_labels: dict[int, str] | None = None,
    distributor_index: dict[str, list[int]] | None = None,
    distributor_labels: dict[int, str] | None = None,
    candidate_id: int | None = None,
    sample_raw_values: list[str] | None = None,
    case_codes: list[str] | None = None,
    total_units: float | None = None,
    total_reported_value: float | None = None,
    product_tables: ProductSuggestionTables | None = None,
    customer_fuzzy: _FuzzyTable | None = None,
    distributor_fuzzy: _FuzzyTable | None = None,
) -> dict[str, Any]:
    """Build one steward candidate dict with suggestions / plan_class (no DB writes).

    ``candidate_id`` (Unit C, D-014) is the stable numeric token-surrogate id — callers that
    already resolved/created one (e.g. :func:`list_unresolved_candidates`) pass it through so
    it lands on the returned dict as ``"id"``. ``sample_raw_values`` / ``case_codes`` /
    ``total_units`` / ``total_reported_value`` are optional S6/S4 enrichment aggregates from
    staging lines (Unit C Phase 2) — omitted fields default to empty/``None``.
    """
    entity_l = entity.strip().lower()
    if entity_l == "product":
        if product_index is None:
            raise ValueError("product_index required")
        intel = suggest_product_token(token, product_index=product_index, tables=product_tables)
    elif entity_l == "customer":
        intel = suggest_party_token(
            token,
            index=customer_index or {},
            labels=customer_labels or {},
            fuzzy_table=customer_fuzzy,
        )
    elif entity_l == "distributor":
        intel = suggest_party_token(
            token,
            index=distributor_index or {},
            labels=distributor_labels or {},
            fuzzy_table=distributor_fuzzy,
        )
    else:
        raise ValueError(f"unsupported entity: {entity}")

    return {
        "id": int(candidate_id) if candidate_id is not None else None,
        "entity": entity_l,
        "token": token,
        "row_count": int(row_count),
        "status": "unresolved",
        "confidence": intel["confidence"],
        "plan_class": intel["plan_class"],
        "match_reason": intel["match_reason"],
        "suggestions": intel["suggestions"],
        "sample_raw_values": list(sample_raw_values) if sample_raw_values else [],
        "case_codes": list(case_codes) if case_codes else [],
        "total_units": total_units,
        "total_reported_value": total_reported_value,
    }


def plan_class_counts(
    candidates_by_entity: dict[str, list[dict[str, Any]]],
) -> dict[str, dict[str, int]]:
    """Per-entity plan_class breakdown for summary / queue chips."""
    out: dict[str, dict[str, int]] = {}
    for entity, rows in candidates_by_entity.items():
        counts = {pc: 0 for pc in PLAN_CLASS_ORDER}
        for row in rows:
            pc = str(row.get("plan_class") or "needs_review")
            if pc not in counts:
                counts[pc] = 0
            counts[pc] += 1
        out[entity] = counts
    return out


def resolve_staging_entities(db: Session, *, job_id: int) -> dict[str, Any]:
    """Fill resolved_*_id where an exact single match exists. Never creates dims."""
    rows = list(
        db.scalars(
            select(ImportCporHistoricalStagingLine).where(
                ImportCporHistoricalStagingLine.import_job_id == job_id
            )
        ).all()
    )
    if not rows:
        return {"rows": 0, "products_resolved": 0, "customers_resolved": 0, "distributors_resolved": 0}

    product_index = load_product_resolution_index(db)
    customers = _load_customer_token_index(db)
    distributors = _load_distributor_token_index(db)

    p_n = c_n = d_n = 0
    for row in rows:
        if row.resolved_product_id is None and row.sales_model_token:
            exact_ids, _tier = _product_exact_ids(product_index, row.sales_model_token)
            if len(exact_ids) == 1:
                row.resolved_product_id = exact_ids[0]
                p_n += 1

        if row.resolved_customer_id is None and row.customer_token:
            ids = customers.get(_norm(row.customer_token)) or []
            if len(ids) == 1:
                row.resolved_customer_id = ids[0]
                c_n += 1

        if row.resolved_distributor_id is None and row.distributor_token:
            ids = distributors.get(_norm(row.distributor_token)) or []
            if len(ids) == 1:
                row.resolved_distributor_id = ids[0]
                d_n += 1

    db.flush()
    return {
        "rows": len(rows),
        "products_resolved": p_n,
        "customers_resolved": c_n,
        "distributors_resolved": d_n,
    }


def map_staging_token(
    db: Session,
    *,
    job_id: int,
    entity: str,
    token: str,
    dim_id: int,
) -> int:
    """Steward map: set resolved_*_id for all staging rows matching token. Returns updated count."""
    return map_staging_tokens(db, job_id=job_id, entity=entity, tokens=[token], dim_id=dim_id)


def map_staging_tokens(
    db: Session,
    *,
    job_id: int,
    entity: str,
    tokens: list[str],
    dim_id: int,
) -> int:
    """Bulk steward map: one dim_id applied to many tokens of the same entity."""
    entity_l = entity.strip().lower()
    wanted = {_norm(t) for t in tokens if (t or "").strip()}
    if not wanted:
        return 0

    q = select(ImportCporHistoricalStagingLine).where(
        ImportCporHistoricalStagingLine.import_job_id == job_id
    )
    rows = list(db.scalars(q).all())
    updated = 0
    for row in rows:
        if entity_l == "product" and _norm(row.sales_model_token) in wanted:
            row.resolved_product_id = dim_id
            updated += 1
        elif entity_l == "customer" and _norm(row.customer_token) in wanted:
            row.resolved_customer_id = dim_id
            updated += 1
        elif entity_l == "distributor" and _norm(row.distributor_token) in wanted:
            row.resolved_distributor_id = dim_id
            updated += 1
    db.flush()
    return updated


def _new_token_aggregate() -> dict[str, Any]:
    return {
        "row_count": 0,
        "samples": [],
        "case_codes": set(),
        "total_units": 0.0,
        "total_reported_value": 0.0,
        "has_reported_value": False,
    }


def _raw_sample_for_token(row: ImportCporHistoricalStagingLine, token: str) -> str:
    """Best-effort original (un-normalized) raw value for ``token`` from the source row.

    Falls back to the resolved token string itself when no raw value round-trips to the
    same normalized key (e.g. tenant column-map surprises) — never blocks enrichment.
    """
    norm_token = _norm(token)
    raw = row.raw_source_row if isinstance(row.raw_source_row, dict) else {}
    for value in raw.values():
        if isinstance(value, str) and _norm(value) == norm_token:
            return value.strip()
    return token


def _accumulate_token(agg: dict[str, Any], row: ImportCporHistoricalStagingLine, token: str) -> None:
    agg["row_count"] += 1
    if len(agg["samples"]) < 3:
        sample = _raw_sample_for_token(row, token)
        if sample and sample not in agg["samples"]:
            agg["samples"].append(sample)
    code = (row.case_code or "").strip()
    if code:
        agg["case_codes"].add(code)
    unit_val = row.result_qty if row.result_qty is not None else row.estimate_qty
    if unit_val is not None:
        agg["total_units"] += float(unit_val)
    if row.ttl_result_usd is not None:
        agg["total_reported_value"] += float(row.ttl_result_usd)
        agg["has_reported_value"] = True


def list_unresolved_candidates(db: Session, *, job_id: int) -> dict[str, list[dict[str, Any]]]:
    """Group unresolved tokens for steward workspace tabs — with ranked suggestions.

    Also get-or-creates a stable numeric token-surrogate id per (entity, token) — see
    :func:`app.services.cpor.historical_import.token_surrogate.get_or_create_token_surrogate`
    (Unit C, D-014). Callers own the transaction; commit to persist newly created surrogate
    rows (they are flushed via a SAVEPOINT so a race is harmless, but remain uncommitted
    until the caller commits).
    """
    rows = list(
        db.scalars(
            select(ImportCporHistoricalStagingLine).where(
                ImportCporHistoricalStagingLine.import_job_id == job_id,
                ImportCporHistoricalStagingLine.skip_apply.is_(False),
            )
        ).all()
    )
    products: dict[str, dict[str, Any]] = defaultdict(_new_token_aggregate)
    customers: dict[str, dict[str, Any]] = defaultdict(_new_token_aggregate)
    distributors: dict[str, dict[str, Any]] = defaultdict(_new_token_aggregate)
    for row in rows:
        if row.sales_model_token and row.resolved_product_id is None:
            tok = str(row.sales_model_token).strip()
            _accumulate_token(products[tok], row, tok)
        if row.customer_token and row.resolved_customer_id is None:
            tok = str(row.customer_token).strip()
            _accumulate_token(customers[tok], row, tok)
        if row.distributor_token and row.resolved_distributor_id is None:
            tok = str(row.distributor_token).strip()
            _accumulate_token(distributors[tok], row, tok)

    product_index = load_product_resolution_index(db) if products else None
    customer_index, customer_labels = (
        _load_party_token_index(db, model=DimCustomer) if customers else ({}, {})
    )
    distributor_index, distributor_labels = (
        _load_party_token_index(db, model=DimDistributor) if distributors else ({}, {})
    )

    # Built once for every token (not per candidate); one query for the job's surrogate ids.
    product_tables = product_suggestion_tables(product_index) if product_index is not None else None
    customer_fuzzy = _fuzzy_table(customer_index) if customers else None
    distributor_fuzzy = _fuzzy_table(distributor_index) if distributors else None
    surrogate_ids = load_token_surrogate_ids(db, job_id=job_id)

    def _pack(d: dict[str, dict[str, Any]], entity: str) -> list[dict[str, Any]]:
        packed: list[dict[str, Any]] = []
        for tok, agg in sorted(d.items(), key=lambda x: (-x[1]["row_count"], x[0].lower())):
            candidate_id = surrogate_ids.get(surrogate_key(entity, tok))
            if candidate_id is None:
                candidate_id = get_or_create_token_surrogate(db, job_id=job_id, entity=entity, token=tok)
                surrogate_ids[surrogate_key(entity, tok)] = candidate_id
            packed.append(
                enrich_unresolved_candidate(
                    entity=entity,
                    token=tok,
                    row_count=agg["row_count"],
                    product_index=product_index,
                    customer_index=customer_index,
                    customer_labels=customer_labels,
                    distributor_index=distributor_index,
                    distributor_labels=distributor_labels,
                    candidate_id=candidate_id,
                    sample_raw_values=agg["samples"],
                    case_codes=sorted(agg["case_codes"]),
                    total_units=round(agg["total_units"], 4),
                    total_reported_value=(
                        round(agg["total_reported_value"], 4) if agg["has_reported_value"] else None
                    ),
                    product_tables=product_tables,
                    customer_fuzzy=customer_fuzzy,
                    distributor_fuzzy=distributor_fuzzy,
                )
            )
        return packed

    return {
        "product": _pack(products, "product"),
        "customer": _pack(customers, "customer"),
        "distributor": _pack(distributors, "distributor"),
    }


def _cpor_flags_dict(row: ImportCporHistoricalStagingLine) -> dict[str, Any]:
    fj = row.flags_json
    return dict(fj) if isinstance(fj, dict) else {}


def _cpor_line_product_catalogue_ignored(row: ImportCporHistoricalStagingLine) -> bool:
    """True when the line was demoted for product ignore_no_catalogue (or sibling ignore codes)."""
    fj = _cpor_flags_dict(row)
    reason = str(fj.get("steward_ignore_reason_code") or "").strip()
    if reason == IGNORE_REASON_NO_CATALOGUE:
        return True
    for code in fj.get("diagnostics") or []:
        if isinstance(code, str) and code.startswith(STEWARD_IGNORED_LINE_DIAG_PREFIX):
            return True
    return False


def demote_cpor_staging_line_for_product_ignore(
    row: ImportCporHistoricalStagingLine, reason_code: str
) -> None:
    """Mark a CPOR staging line as steward-ignored for product — drop out of apply + queue.

    Mirrors DSI demote semantics as closely as CPOR staging allows: ``skip_apply=True`` plus
    ``flags_json`` diagnostic ``steward_ignored_line:<reason>``. Never clears resolved FKs.
    """
    if row.resolved_product_id is not None:
        return
    reason = (reason_code or "").strip() or IGNORE_REASON_NO_CATALOGUE
    fj = _cpor_flags_dict(row)
    diag = list(fj.get("diagnostics") or [])
    tag = steward_ignored_line_diagnostic(reason)
    if tag not in diag:
        diag.append(tag)
    fj["diagnostics"] = diag
    fj["steward_ignore_reason_code"] = reason
    row.flags_json = fj
    row.skip_apply = True


def ignore_cpor_product_tokens(
    db: Session,
    *,
    job_id: int,
    tokens: list[str],
    reason_code: str = IGNORE_REASON_NO_CATALOGUE,
) -> dict[str, Any]:
    """Demote staging lines for the given product tokens (skip_apply + ignore diagnostic)."""
    wanted = {str(t).strip() for t in tokens if str(t).strip()}
    if not wanted:
        return {"tokens": 0, "lines_demoted": 0, "reason_code": reason_code}
    rows = list(
        db.scalars(
            select(ImportCporHistoricalStagingLine).where(
                ImportCporHistoricalStagingLine.import_job_id == job_id,
                ImportCporHistoricalStagingLine.skip_apply.is_(False),
                ImportCporHistoricalStagingLine.resolved_product_id.is_(None),
            )
        ).all()
    )
    n = 0
    hit_tokens: set[str] = set()
    for row in rows:
        tok = (row.sales_model_token or "").strip()
        if tok not in wanted:
            continue
        demote_cpor_staging_line_for_product_ignore(row, reason_code)
        hit_tokens.add(tok)
        n += 1
    db.flush()
    return {
        "tokens": len(hit_tokens),
        "lines_demoted": n,
        "reason_code": reason_code,
        "ignored_tokens": sorted(hit_tokens),
    }


def ignore_cpor_product_no_match_tokens(db: Session, *, job_id: int) -> dict[str, Any]:
    """Absolute product ``no_match`` after trailer-aware suggest → ``ignore_no_catalogue``.

    Reuses the DSI reason code; ignored lines leave the active steward queue
    (``list_unresolved_candidates`` filters ``skip_apply``) and no longer hard-block case apply.
    """
    unresolved = list_unresolved_candidates(db, job_id=job_id)
    no_match_tokens = [
        str(c["token"]).strip()
        for c in unresolved.get("product") or []
        if c.get("plan_class") == "no_match" and str(c.get("token") or "").strip()
    ]
    out = ignore_cpor_product_tokens(
        db,
        job_id=job_id,
        tokens=no_match_tokens,
        reason_code=IGNORE_REASON_NO_CATALOGUE,
    )
    out["discovered_no_match"] = len(no_match_tokens)
    return out


def case_apply_blockers(row: ImportCporHistoricalStagingLine) -> list[str]:
    """Hard blockers for a staging line's case (FLAG≠BLOCK: parity alone does not block)."""
    blockers: list[str] = []
    flags = list((row.flags_json or {}).get("flags") or [])
    for f in (
        "case_code_collision_native",
        "duplicate_line_grain",
        "missing_window",
        "missing_customer_token",
        "missing_product_token",
    ):
        if f in flags:
            blockers.append(f)
    if row.resolved_product_id is None and not _cpor_line_product_catalogue_ignored(row):
        blockers.append("unresolved_product")
    if row.resolved_customer_id is None:
        blockers.append("unresolved_customer")
    if (row.distributor_token or "").strip() and row.resolved_distributor_id is None:
        blockers.append("unresolved_distributor")
    if not row.window_start or not row.window_end:
        blockers.append("missing_window")
    return sorted(set(blockers))

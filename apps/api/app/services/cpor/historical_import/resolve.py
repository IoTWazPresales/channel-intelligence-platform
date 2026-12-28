"""Deterministic entity resolution for historical CPOR staging (never auto-create)."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.ingestion import ImportJob
from app.models.steward_audit import StewardAuditEvent
from app.services.cpor.historical_import import case_rules
from app.services.cpor.historical_import.product_evidence import add_history_support
from app.services.cpor.historical_import.product_versions import add_version_groups
from app.services.cpor.historical_import.token_surrogate import (
    get_or_create_token_surrogate,
    load_token_surrogate_ids,
    surrogate_key,
)
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    ProductResolutionProductRow,
    _build_resolution_cache,
    _customer_token_is_placeholder,
    _norm_key,
    _product_token_key,
    _resolve_customer_from_cache,
    _resolve_distributor_strict_from_cache,
)
from app.services.imports.dsi_customer_alias_scope import (
    customer_alias_scope_key,
    load_approved_customer_aliases_for_scopes,
)
from app.services.imports.dsi_product_running_change import (
    IGNORE_REASON_NO_CATALOGUE,
    STEWARD_IGNORED_LINE_DIAG_PREFIX,
    steward_ignored_line_diagnostic,
)
from app.services.imports.dsi_product_token_identity import trailing_separator_bases
from app.services.imports.product_identifier_keys import peeled_key
from app.services.imports.product_resolution_index_cache import get_product_resolution_index
from app.services.imports.product_resolution_standard import (
    MATCH_EXACT,
    MATCH_PEELED,
    SLOT_SALES_MODEL,
    resolve_product_by_identifiers,
)
from app.services.imports.provisional_entity_identity import customer_source_token_alias_key
from app.services.imports.tenant_mapping_scope import tenant_scope_predicate

if TYPE_CHECKING:
    from app.services.cpor.historical_import.history_store import HistoryStore

PlanClass = Literal["ready_to_map", "ambiguous_eligible", "no_match", "needs_review"]

# Align with web confidenceBand / AI_AUTO_RESOLVE_THRESHOLD.
_HIGH_SCORE = 0.90
_MEDIUM_SCORE = 0.70
_MAX_SUGGESTIONS = 5
_MIN_PREFIX_LEN = 3

# Jobs whose rows, and a person's name choices on them, this job took over.
CARRIED_FROM_JOBS_KEY = "cpor_carried_from_jobs"

PLAN_CLASS_ORDER: tuple[PlanClass, ...] = (
    "ready_to_map",
    "ambiguous_eligible",
    "needs_review",
    "no_match",
)


def _norm(token: str | None) -> str:
    return " ".join(str(token or "").strip().upper().split())


def party_indexes(
    db: Session, job: ImportJob, customers: set[str], distributors: set[str],
    *, allow_source_aliases: bool = True,
) -> tuple[dict[str, list[int]], dict[int, str], dict[str, list[int]], dict[int, str], dict[str, int]]:
    """DSI owns identity and redirects. Keep every exact competitor for CPOR review."""
    if not customers and not distributors:
        return {}, {}, {}, {}, {}
    cache = _build_resolution_cache(db, job.source_id, tenant_id=job.tenant_id)

    def labels(rows, redirects):
        return {
            r.id: " · ".join(dict.fromkeys(s.strip() for s in (r.name, r.code) if s.strip())) or str(r.id)
            for r in rows if redirects.get(r.id, r.id) == r.id
        }

    cl = labels(cache.all_customers, cache.customer_redirect)
    dl = labels(cache.all_distributors, cache.distributor_redirect)
    ci: dict[str, list[int]] = defaultdict(list)
    di: dict[str, list[int]] = defaultdict(list)

    def add(index, key, pid, visible):
        k = _norm(key)
        if k and pid in visible and pid not in index[k]:
            index[k].append(pid)

    for key, ids in cache.customer_name_to_ids.items():
        for pid in ids:
            add(ci, key, pid, cl)
    for key, pid in cache.customer_code_to_id.items():
        add(ci, key, pid, cl)
    for row in cache.all_distributors:
        for key in (row.code, row.name):
            add(di, key, cache.distributor_redirect.get(row.id, row.id), dl)

    # DSI's raw cache also contains dealer-group and distributor-specific names.
    # CPOR maps whole tokens, so pass only verified bindings for this exact source.
    eligible = {t for t in customers if not _customer_token_is_placeholder(_norm_key(t), t)}
    aliases = _customer_aliases(db, job, eligible, cl) if allow_source_aliases else {}
    cache.cust_aliases = [
        a for a in cache.cust_aliases if a.source_definition_id == job.source_id
        and a.distributor_id is None and aliases.get(a.match_key) == a.customer_id
    ]
    for token in customers:
        if token not in eligible:
            ci.pop(_norm(token), None)
            continue
        cid, _ = _resolve_customer_from_cache(
            source_id=job.source_id, distributor_id=None, customer_raw=token,
            dealer_group_raw=None, channel_raw=None, open_flag_raw=None, res_cache=cache,
        )
        add(ci, token, cid, cl)
    cache.dist_aliases = [
        a for a in cache.dist_aliases
        if allow_source_aliases and a.source_definition_id == job.source_id
    ]
    for token in distributors:
        did, _ = _resolve_distributor_strict_from_cache(token, job.source_id, cache)
        add(di, token, did, dl)
    return ci, cl, di, dl, aliases


def _customer_aliases(
    db: Session, job: ImportJob, tokens: set[str], labels: dict[int, str]
) -> dict[str, int]:
    """Reuse only approved source-wide bindings in this job's tenant and source."""
    keys = {
        customer_alias_scope_key(customer_source_token_alias_key(tok), job.source_id, None)
        for tok in tokens
    }
    rows = load_approved_customer_aliases_for_scopes(
        db, {k for k in keys if k[0]}, tenant_id=job.tenant_id
    )
    return {k[0]: int(v.customer_id) for k, v in rows.items() if v.customer_id in labels and not v.dealer_group_token}


def _product_label(row: ProductResolutionProductRow | None, dim_id: int) -> str:
    if row is None:
        return str(dim_id)
    parts = list(
        dict.fromkeys(
            value.strip()
            for value in (row.sales_model_name, row.marketing_name, row.model_name)
            if value and value.strip()
        )
    )
    for label, value in (
        ("SKU", row.sku),
        ("Part", row.part_number),
        ("EAN", _product_token_key(row.ean)),
        ("UPC", _product_token_key(row.upc)),
    ):
        if value and value.strip():
            parts.append(f"{label} {value.strip()}")
    parts.append(f"#{dim_id}")
    return " · ".join(parts)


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
        self._lengths = np.fromiter(
            (len(k) for k in self.keys), dtype=np.int64, count=len(self.keys)
        )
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
            float(top["score"]) if top and forced_class == "ready_to_map" else None,
            str(top["reason"]) if top else None,
        )
    if not suggestions:
        return "no_match", None, None
    top = suggestions[0]
    match_reason = str(top["reason"])
    # D-069(b) and D-068: a text similarity score alone never establishes identity.
    return "needs_review", None, match_reason


def suggest_party_token(
    token: str,
    *,
    index: dict[str, list[int]],
    labels: dict[int, str],
    fuzzy_table: _FuzzyTable | None = None,
    approved_alias_id: int | None = None,
) -> dict[str, Any]:
    """Ranked suggestions + plan_class for a customer/distributor token (never creates dims)."""
    key = _norm(token)
    exact_ids = list(index.get(key) or [])
    if approved_alias_id is not None and approved_alias_id not in exact_ids:
        exact_ids.append(approved_alias_id)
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
        reason = "approved_source_alias" if approved_alias_id is not None else "exact_key"
        suggestions = [_suggestion(did, labels.get(did, str(did)), 1.0, reason)]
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


def _review_party_evidence(
    db: Session, job: ImportJob, entity: str, items: list[dict[str, Any]], labels: dict[int, str]
) -> None:
    """Rank evidence outside the job's binding scope without giving it apply authority."""
    from app.models.import_distributor_si import CustomerSourceTokenAlias as Alias
    from app.services.imports.dsi_customer_name_normalization import (
        normalize_customer_name_for_similarity,
    )
    from app.services.imports.shipment_evidence_resolution_plan import (
        build_unique_approved_customer_alias_id_by_token,
    )

    def comparable(name: str) -> str:
        return normalize_customer_name_for_similarity(name).replace(" ", "")

    aliases: dict[str, int] = {}
    if entity == "customer" and items:
        keys = {customer_source_token_alias_key(row["token"]) for row in items} - {""}
        if keys:
            rows = db.execute(
                select(Alias.normalized_token, Alias.customer_id).where(
                    tenant_scope_predicate(Alias, job.tenant_id),
                    Alias.status == "approved",
                    Alias.normalized_token.in_(keys),
                    Alias.source_definition_id != job.source_id,
                    Alias.distributor_id.is_(None),
                    Alias.dealer_group_token.is_(None),
                )
            ).tuples().all()
            aliases = build_unique_approved_customer_alias_id_by_token(list(rows))

    if not items:
        return
    # Normalize the full master list. A legitimate name can miss the fuzzy shortlist entirely.
    normalized: dict[str, set[int]] = defaultdict(set)
    for did, label in labels.items():
        key = comparable(label.split(" · ", 1)[0])
        if key:
            normalized[key].add(did)
    for row in items:
        choices = row["suggestions"]
        if choices and choices[0]["reason"].startswith(("exact_key", "approved_source_alias")):
            continue
        token = row["token"]
        other = aliases.get(customer_source_token_alias_key(token))
        if other is not None and other in labels:
            reason = "Approved alias in another source. Confirm for this job"
            choices[:] = [
                _suggestion(other, labels[other], 1.0, reason),
                *(s for s in choices if s["dim_id"] != other),
            ][:_MAX_SUGGESTIONS]
        else:
            matches = normalized.get(comparable(token), set())
            if len(matches) != 1:
                continue
            did = next(iter(matches))
            suggestion = next((s for s in choices if s["dim_id"] == did), None)
            if suggestion is None:
                # Exact identity is decided by the scoped resolver. Do not reintroduce
                # an excluded exact name as a new normalized suggestion.
                if _norm(labels[did].split(" · ", 1)[0]) == _norm(token):
                    continue
                suggestion = _suggestion(did, labels[did], 1.0, "normalized_name")
            suggestion["reason"] = "Same name after DSI normalization. Confirm identity"
            choices[:] = [suggestion, *(s for s in choices if s["dim_id"] != did)][:_MAX_SUGGESTIONS]
        choices[0]["evidence"] = "alias" if other in labels else "normalized"
        if "plan_class" in row:
            row["plan_class"] = "needs_review"
            row["confidence"] = None
            row["match_reason"] = choices[0]["reason"]


def add_party_suggestions_for_review(
    db: Session, job: ImportJob, entity: str, items: list[dict[str, Any]]
) -> None:
    """Supply the same ranked party choices to review-only screens without granting readiness."""
    if not items or entity not in {"customer", "distributor"}:
        return
    tokens = {item["token"] for item in items}
    ci, cl, di, dl, _ = party_indexes(
        db, job, tokens if entity == "customer" else set(), tokens if entity == "distributor" else set()
    )
    index, labels = (ci, cl) if entity == "customer" else (di, dl)
    fuzzy = _fuzzy_table(index)
    for item in items:
        item["suggestions"] = suggest_party_token(
            item["token"], index=index, labels=labels, fuzzy_table=fuzzy
        )["suggestions"]
    _review_party_evidence(db, job, entity, items, labels)


def _product_exact_ids(product_index: ProductResolutionIndex, token: str) -> tuple[list[int], str]:
    """Use D-068 identities before date narrowing. One CPOR token can span many windows."""
    result = resolve_product_by_identifiers(
        product_index, {SLOT_SALES_MODEL: token}, use_steward_alias=False
    )
    if not result.outcomes:
        return [], "none"
    outcome = result.outcomes[0]
    if outcome.product_ids:
        reason = outcome.tier
        if outcome.match == MATCH_PEELED:
            # Preserve previously supported sales-model bases. A new inferred hit on a
            # part number, SKU, or separator variant requires an explicit choice.
            bases = trailing_separator_bases(_product_token_key(token))
            prior = product_index.sales_model_name_to_ids.get(bases[0], ()) if bases else ()
            reason = "trailer_stripped" if prior == outcome.product_ids else "inferred_base"
        return list(outcome.product_ids), reason or "sales_model_name"

    # D-068 refuses ambiguous peels. Preserve those exact alternatives for manual review.
    peeled = peeled_key(token)
    if peeled:
        base = resolve_product_by_identifiers(
            product_index, {SLOT_SALES_MODEL: peeled[0]}, use_steward_alias=False
        )
        if (
            base.outcomes
            and base.outcomes[0].match == MATCH_EXACT
            and len(base.outcomes[0].product_ids) > 1
        ):
            return list(base.outcomes[0].product_ids), "trailer_stripped"
    return [], "none"


@dataclass(frozen=True, slots=True)
class ProductSuggestionTables:
    """What :func:`suggest_product_token` derives from the index, built once for many tokens."""

    labels: dict[int, str]
    fuzzy: _FuzzyTable


def product_suggestion_tables(product_index: ProductResolutionIndex) -> ProductSuggestionTables:
    labels = {pid: _product_label(row, pid) for pid, row in product_index.products_by_id.items()}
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
        reason = "inferred_base" if tier == "inferred_base" else f"exact_key:{tier}"
        suggestions = [_suggestion(did, labels.get(did, str(did)), 1.0, reason)]
        plan_class, confidence, match_reason = _classify_from_suggestions(
            suggestions, forced_class="needs_review" if tier == "inferred_base" else "ready_to_map"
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
    customer_alias_id: int | None = None,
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
            approved_alias_id=customer_alias_id,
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
        return {
            "rows": 0,
            "products_resolved": 0,
            "customers_resolved": 0,
            "distributors_resolved": 0,
        }

    job = db.get(ImportJob, job_id)
    if job is None:
        raise ValueError("Import job not found")
    product_index = get_product_resolution_index(db, tenant_id=job.tenant_id)
    customers, _, distributors, _, aliases = party_indexes(
        db, job, {r.customer_token for r in rows if r.customer_token},
        {r.distributor_token for r in rows if r.distributor_token},
    )
    products = {
        token: _product_exact_ids(product_index, token)
        for token in {r.sales_model_token for r in rows if r.sales_model_token}
    }

    p_n = c_n = d_n = 0
    for row in rows:
        if row.resolved_product_id is None and row.sales_model_token:
            exact_ids, tier = products[row.sales_model_token]
            if len(exact_ids) == 1 and tier != "inferred_base":
                row.resolved_product_id = exact_ids[0]
                p_n += 1

        if row.resolved_customer_id is None and row.customer_token:
            choices = set(customers.get(_norm(row.customer_token), []))
            alias_id = aliases.get(customer_source_token_alias_key(row.customer_token))
            if alias_id is not None:
                choices.add(alias_id)
            if len(choices) == 1:
                row.resolved_customer_id = choices.pop()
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
    dim_id: int | dict[str, int],
    expected_counts: dict[str, int] | None = None,
    previous_product_id: int | None = None,
) -> int:
    """One set-based write to a common master or individually reviewed party targets."""
    line = ImportCporHistoricalStagingLine
    fields = {
        "product": (line.sales_model_token, line.resolved_product_id),
        "customer": (line.customer_token, line.resolved_customer_id),
        "distributor": (line.distributor_token, line.resolved_distributor_id),
    }
    selected = fields.get(entity.strip().lower())
    if selected is None:
        raise ValueError(f"unsupported entity: {entity}")
    token_col, target = selected
    wanted = {t.strip() for t in tokens if t and t.strip()}
    if not wanted:
        return 0
    # Same trimmed, case-sensitive identity as the surrogate. A concurrent assignment wins.
    key = func.trim(token_col, " \t\n\r\f\v")
    stmt = update(line).where(
        line.import_job_id == job_id,
        line.skip_apply.is_(False),
        target.is_(None) if previous_product_id is None else target == previous_product_id,
        key.in_(wanted),
    ).execution_options(synchronize_session="fetch")
    if previous_product_id is not None:
        if entity != "product" or len(wanted) != 1 or not isinstance(dim_id, int) or not expected_counts:
            raise ValueError("Invalid product review")
        with db.begin_nested() as savepoint:
            changed = db.execute(stmt.values({target: dim_id})).rowcount
            if changed != expected_counts.get(next(iter(wanted))):
                savepoint.rollback()
                return 0
            return changed
    if isinstance(dim_id, dict):
        if entity not in {"customer", "distributor"} or set(dim_id) != wanted or not expected_counts:
            raise ValueError("Invalid reviewed party selection")
        # Roll back the whole set if another steward resolved any of these rows.
        with db.begin_nested() as savepoint:
            changed = Counter(db.scalars(
                stmt.values({target: case(dim_id, value=key)}).returning(key)
            ))
            if dict(changed) != expected_counts:
                savepoint.rollback()
                return 0
            return sum(changed.values())
    return db.execute(stmt.values({target: dim_id})).rowcount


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


def _accumulate_token(
    agg: dict[str, Any], row: ImportCporHistoricalStagingLine, token: str
) -> None:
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


def list_unresolved_candidates(
    db: Session,
    *,
    job_id: int,
    rows: list[ImportCporHistoricalStagingLine] | None = None,
    history: HistoryStore | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Group unresolved tokens for steward workspace tabs — with ranked suggestions.

    Also get-or-creates a stable numeric token-surrogate id per (entity, token) — see
    :func:`app.services.cpor.historical_import.token_surrogate.get_or_create_token_surrogate`
    (Unit C, D-014). Callers own the transaction; commit to persist newly created surrogate
    rows (they are flushed via a SAVEPOINT so a race is harmless, but remain uncommitted
    until the caller commits).

    ``history`` reuses sales, stock and shipments it already read, while they are unchanged.
    """
    if rows is None:
        rows = list(db.scalars(select(ImportCporHistoricalStagingLine).where(
            ImportCporHistoricalStagingLine.import_job_id == job_id,
            ImportCporHistoricalStagingLine.skip_apply.is_(False),
        )))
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

    job = db.get(ImportJob, job_id)
    if job is None:
        raise ValueError("Import job not found")
    product_index = get_product_resolution_index(db, tenant_id=job.tenant_id) if products else None
    if history is not None and product_index is not None:
        product_index = history.catalogue(product_index)
    customer_index, customer_labels, distributor_index, distributor_labels, aliases = party_indexes(
        db, job, set(customers), set(distributors)
    )

    # Built once for every token (not per candidate); one query for the job's surrogate ids.
    product_tables = None
    if product_index is not None:
        product_tables = (
            history.name_tables(product_index, product_suggestion_tables)
            if history is not None
            else product_suggestion_tables(product_index)
        )
    customer_fuzzy = _fuzzy_table(customer_index) if customers else None
    distributor_fuzzy = _fuzzy_table(distributor_index) if distributors else None
    surrogate_ids = load_token_surrogate_ids(db, job_id=job_id)

    def _pack(d: dict[str, dict[str, Any]], entity: str) -> list[dict[str, Any]]:
        packed: list[dict[str, Any]] = []
        for tok, agg in sorted(d.items(), key=lambda x: (-x[1]["row_count"], x[0].lower())):
            candidate_id = surrogate_ids.get(surrogate_key(entity, tok))
            if candidate_id is None:
                candidate_id = get_or_create_token_surrogate(
                    db, job_id=job_id, entity=entity, token=tok
                )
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
                    customer_alias_id=aliases.get(customer_source_token_alias_key(tok))
                    if entity == "customer"
                    else None,
                    customer_fuzzy=customer_fuzzy,
                    distributor_fuzzy=distributor_fuzzy,
                )
            )
        if entity in {"customer", "distributor"}:
            _review_party_evidence(
                db, job, entity, packed, customer_labels if entity == "customer" else distributor_labels
            )
        return packed

    result = {
        "product": _pack(products, "product"),
        "customer": _pack(customers, "customer"),
        "distributor": _pack(distributors, "distributor"),
    }
    add_version_groups(db, job, product_index, result["product"], rows, history)
    add_history_support(
        db, job.tenant_id, product_index, result["product"], rows,
        result["customer"] + result["distributor"],
        store=history,
    )
    for group in result.values():
        for item in group:
            if item["plan_class"] == "ready_to_map":
                item["confidence_band"] = "high"
            elif item["suggestions"]:
                item.setdefault("confidence_band", "low")
    return result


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
    elif row.window_end < row.window_start:
        blockers.append("reversed_window")
    return sorted(set(blockers))


def historical_case_blockers(
    rows: list[ImportCporHistoricalStagingLine], recheck: set[tuple[str, int]]
) -> list[str]:
    """One case has one customer. Summary and apply must use the same decision."""
    blocked = {reason for row in rows for reason in case_apply_blockers(row)}
    if len({row.resolved_customer_id for row in rows if row.resolved_customer_id}) > 1:
        blocked.add("multiple_customers")
    # Checked on the matched products, not read from the flag that validate stored: rows that only
    # split one quantity are added together, so they are not duplicates.
    if case_rules.describe_line_conflicts(rows):
        blocked.add("duplicate_line_grain")
    if any(((row.sales_model_token or "").strip(), row.resolved_product_id) in recheck for row in rows):
        blocked.add("previous_product_mapping")
    return sorted(blocked)


def previous_product_reviews(
    db: Session, job: ImportJob, rows: list[ImportCporHistoricalStagingLine]
) -> dict[tuple[str, int], dict[str, Any]]:
    """Hold previously stewarded tokens without a catalogue hit or explicit mapping audit.

    An old plan could promote a fuzzy suggestion. Its surrogate survives the assignment.
    Never infer approval from a similarity score, or overwrite the staged choice on read.
    """
    ids = load_token_surrogate_ids(db, job_id=job.id)
    apply = ((job.staged_metadata or {}).get("cpor_historical") or {}).get("apply") or {}
    blocked = apply.get("blocked_detail") or {}
    grouped = defaultdict(list)
    for row in rows:
        token = (row.sales_model_token or "").strip()
        if row.resolved_product_id and ("product", token) in ids and not row.skip_apply:
            grouped[token, row.resolved_product_id].append(row)
    if not grouped:
        return {}
    approved = set()
    # Approvals follow the rows when a new job takes them over (``staging.carry_person_choices``).
    carried = (job.staged_metadata or {}).get(CARRIED_FROM_JOBS_KEY) or []
    for event in db.scalars(select(StewardAuditEvent).where(
        StewardAuditEvent.import_job_id.in_([job.id, *carried]),
        StewardAuditEvent.tenant_id == job.tenant_id,
        StewardAuditEvent.importer == "cpor",
        StewardAuditEvent.entity_type == "product",
        StewardAuditEvent.action.in_(("map", "bulk_map")),
    )):
        tokens = [event.entity_token] if event.entity_token else (event.payload_json or {}).get("tokens", [])
        approved.update((t.strip(), event.target_id) for t in tokens if t)
    index = get_product_resolution_index(db, tenant_id=job.tenant_id)
    reviews = {}
    for (token, pid), lines in sorted(grouped.items()):
        if job.stage == "loaded" and any((r.case_code or "").strip() not in blocked for r in lines):
            continue  # The selection includes previously applied cases.
        if (token, pid) in approved:
            continue
        exact, tier = _product_exact_ids(index, token)
        if pid in exact and tier not in {"inferred_base", "trailer_stripped"}:
            continue
        if exact == [pid] and tier == "trailer_stripped":
            continue
        reviews[token, pid] = {
            "id": ids["product", token], "token": token, "product_id": pid,
            "label": _product_label(index.products_by_id.get(pid), pid),
            "row_count": len(lines), "case_codes": sorted({r.case_code for r in lines if r.case_code}),
        }
    return reviews

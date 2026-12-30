"""What is left to match in a payment file, with suggestions, the plan and the totals, worked out once.

The answers have the shape of the historical CPOR cases, so the same screen and the same bulk actions
work on them. A payment has two names (customer, distributor) and a case code.

Levels. High: only one record fits by exact name or by a name approved in another import, and the
linked cases do not name someone else. Medium: the same name written differently, a similar name that
the linked cases confirm, or an approved name that the linked cases do not confirm. Low: everything
else. Nothing is applied without a person.
"""

from __future__ import annotations

from collections import Counter, OrderedDict, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, literal_column, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.cpor_historical import ImportCporHistoricalTokenSurrogate
from app.models.cpor_payment import ImportCporPaymentStagingLine
from app.models.dimensions import DimCustomer, DimDistributor
from app.models.import_distributor_si import CustomerSourceTokenAlias, DistributorSourceTokenAlias
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.historical_import.history_store import read_scope
from app.services.cpor.historical_import.ignored_names import (
    PAYMENTS,
    ignored_entities,
    left_out_by_person,
)
from app.services.cpor.historical_import.product_versions import undone_target
from app.services.cpor.historical_import.resolution_plan import plan_from_candidates
from app.services.cpor.historical_import.resolve import (
    _MAX_SUGGESTIONS,
    _fuzzy_table,
    _suggestion,
    party_indexes,
    suggest_party_token,
)
from app.services.cpor.historical_import.token_surrogate import load_token_surrogate_ids, surrogate_key
from app.services.cpor.payment_evidence.case_link import EXACT, Fit, find_fits, parties_of_cases
from app.services.cpor.payment_evidence.same_payment import left_out_by_check
from app.services.imports.distributor_sales_inventory import _norm_key
from app.services.imports.dsi_customer_name_normalization import normalize_customer_name_for_similarity
from app.services.imports.provisional_entity_identity import customer_source_token_alias_key
from app.services.imports.tenant_mapping_scope import tenant_scope_predicate
from app.services.merge_redirect import build_redirect_map

_Line = ImportCporPaymentStagingLine
_COLUMNS = (
    _Line.id, _Line.source_key, _Line.external_case_code, _Line.customer_token, _Line.distributor_token,
    _Line.resolved_customer_id, _Line.resolved_distributor_id, _Line.linked_case_id,
    _Line.create_shell_case, _Line.skip_apply, _Line.flags_json, _Line.amount, _Line.currency_code,
    _Line.source_row_number, _Line.credit_note_id, _Line.payment_status, _Line.window_start, _Line.window_end, _Line.promotion_type_raw,
)
#: From this share of the linked cases on, their customer or distributor is a suggestion of its own.
_MOST = 0.6


def current_revision(db: Session, job_id: int) -> str:
    """Changes whenever any staged row of the job is written, added or removed."""
    name = _Line.__tablename__
    stamp = literal_column(f"{name}.id::text || ':' || {name}.xmin::text || ':' || {name}.ctid::text")
    return str(
        db.scalar(
            select(func.md5(func.coalesce(func.string_agg(stamp, aggregate_order_by(literal_column("';'"), _Line.id)), "")))
            .where(_Line.import_job_id == job_id)
        )
    )


@dataclass(frozen=True)
class PaymentView:
    revision: str
    staged: list[Any]
    candidates: dict[str, list[dict[str, Any]]]
    plan: dict[str, Any]
    ignored: list[dict[str, Any]]
    #: Row id -> where the row goes when the payments are applied now (:mod:`...account`).
    groups: dict[int, str]


# --------------------------------------------------------------------------- open names


@dataclass
class _Open:
    rows: list[Any] = field(default_factory=list)
    amounts: Counter[str] = field(default_factory=Counter)
    codes: dict[str, None] = field(default_factory=dict)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _open_names(rows: Iterable[Any], own_currency: str) -> dict[str, dict[str, _Open]]:
    out: dict[str, dict[str, _Open]] = {e: defaultdict(_Open) for e in PAYMENTS.fields}
    for row in rows:
        if row.skip_apply:
            continue
        for entity, (name, _) in PAYMENTS.fields.items():
            token = _text(getattr(row, name))
            if not token or PAYMENTS.target_of(row, entity) is not None:
                continue
            item = out[entity][token]
            item.rows.append(row)
            item.amounts[_text(row.currency_code).upper() or own_currency] += float(row.amount or 0)
            item.codes[_text(row.external_case_code)] = None
    return out


def _ids(db: Session, job_id: int, wanted: set[tuple[str, str]]) -> dict[tuple[str, str], int]:
    """The stable id of every name, made in one write for new ones."""
    known = load_token_surrogate_ids(db, job_id=job_id)
    missing = sorted(wanted - set(known))
    if missing:
        for i in range(0, len(missing), 5000):
            db.execute(
                pg_insert(ImportCporHistoricalTokenSurrogate)
                .values([{"import_job_id": job_id, "entity": e, "token": t} for e, t in missing[i : i + 5000]])
                .on_conflict_do_nothing()
            )
        db.commit()
        known = load_token_surrogate_ids(db, job_id=job_id)
    return known


# --------------------------------------------------------------------------- evidence


@dataclass(frozen=True)
class _Approved:
    sources: tuple[str, ...]
    #: Approved for every distributor and dealer group of that import.
    wide: bool


def approved_elsewhere(
    db: Session, job: ImportJob, entity: str, tokens: Iterable[str]
) -> dict[str, dict[int, _Approved]]:
    """name -> records people approved it for in other imports. Several records: they do not agree."""
    alias: Any
    if entity == "customer":
        alias, record, key_of = CustomerSourceTokenAlias, CustomerSourceTokenAlias.customer_id, customer_source_token_alias_key
        scope = (alias.distributor_id, alias.dealer_group_token)
        redirect = select(DimCustomer.id, DimCustomer.merged_into_customer_id)
    else:
        alias, record, key_of = DistributorSourceTokenAlias, DistributorSourceTokenAlias.distributor_id, _norm_key
        scope = ()
        redirect = select(DimDistributor.id, DimDistributor.merged_into_distributor_id)
    keys = {t: key_of(t)[:512] for t in tokens}
    wanted = sorted({k for k in keys.values() if k})
    if not wanted:
        return {}
    rows = db.execute(
        select(alias.normalized_token, record, ImportTemplate.display_name, *scope)
        .outerjoin(SourceDefinition, SourceDefinition.id == alias.source_definition_id)
        .outerjoin(ImportTemplate, ImportTemplate.id == SourceDefinition.import_template_id)
        .where(
            tenant_scope_predicate(alias, job.tenant_id),
            alias.status == "approved",
            alias.normalized_token.in_(wanted),
            alias.source_definition_id.is_distinct_from(job.source_id),
        )
    ).all()
    if not rows:
        return {}
    merged = build_redirect_map(db.execute(redirect).tuples())
    found: dict[str, dict[int, _Approved]] = defaultdict(dict)
    for key, rid, source, *limits in rows:
        rid = merged.get(int(rid), int(rid))
        before = found[key].get(rid)
        names = {source or "every import"} | set(before.sources if before else ())
        wide = all(v is None for v in limits) or bool(before and before.wide)
        found[key][rid] = _Approved(tuple(sorted(names)), wide)
    return {t: found[k] for t, k in keys.items() if k in found}


@dataclass
class _Cases:
    """The customers and distributors of the cases one name is linked to."""

    total: int = 0
    customer: Counter[int] = field(default_factory=Counter)
    distributor: Counter[int] = field(default_factory=Counter)


def _case_evidence(
    names: Mapping[str, _Open], fits: Mapping[str, list[Fit]], parties: Mapping[int, tuple[set[int], set[int]]]
) -> dict[str, _Cases]:
    out = {}
    for token, item in names.items():
        cases = {
            case_id
            for row in item.rows
            if (case_id := _case_of(row, fits)) is not None
        }
        found = out[token] = _Cases(total=len(cases))
        for case_id in cases:
            customers, distributors = parties.get(case_id, (set(), set()))
            found.customer.update(customers)
            found.distributor.update(distributors)
    return out


def _case_of(row: Any, fits: Mapping[str, list[Fit]]) -> int | None:
    """The case the payment is linked to, or will be on apply."""
    if row.linked_case_id is not None:
        return int(row.linked_case_id)
    found = fits.get(_text(row.external_case_code), [])
    if row.create_shell_case or len(found) != 1 or undone_target(row.flags_json, "case") == found[0].case_id:
        return None
    return found[0].case_id


# --------------------------------------------------------------------------- customers and distributors


def _comparable(name: str) -> str:
    return normalize_customer_name_for_similarity(name).replace(" ", "")


def _say(counts: Counter[int], labels: Mapping[int, str], limit: int = 3) -> str:
    shown = [f"{_short(labels, i)} ({n})" for i, n in counts.most_common(limit)]
    more = len(counts) - limit
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def _short(labels: Mapping[int, str], rid: int) -> str:
    return labels.get(rid, f"#{rid}").split(" · ", 1)[0]


def _party_candidate(
    entity: str,
    token: str,
    intel: dict[str, Any],
    labels: Mapping[int, str],
    normalized: Mapping[str, set[int]],
    approved: Mapping[int, _Approved],
    cases: _Cases,
    distributor_labels: Mapping[int, str],
) -> dict[str, Any]:
    """The level and the order of the suggestions of one name."""
    choices: list[dict[str, Any]] = [dict(s) for s in intel["suggestions"]]
    plan_class, reason = intel["plan_class"], intel["match_reason"]
    of_cases: Counter[int] = getattr(cases, entity)
    approved = {rid: a for rid, a in approved.items() if rid in labels}
    band = "high" if plan_class == "ready_to_map" else "low"

    def first(rid: int, why: str, score: float = 1.0) -> None:
        choices[:] = [_suggestion(rid, labels[rid], score, why), *(s for s in choices if s["dim_id"] != rid)]

    elsewhere = bool(of_cases) and not (set(of_cases) & (set(approved) or {s["dim_id"] for s in choices[:1]}))
    if plan_class == "ready_to_map":
        pass
    elif plan_class == "ambiguous_eligible" or len(approved) > 1:
        for rid, a in approved.items():
            if all(s["dim_id"] != rid for s in choices[: len(approved)]):
                first(rid, f"Approved name from {', '.join(a.sources)}")
        plan_class, reason = "ambiguous_eligible", "Several records have this name"
        choices.sort(key=lambda s: -of_cases.get(s["dim_id"], 0))
        one_in_cases = [s for s in choices if s["dim_id"] in of_cases and s["score"] >= 1]
        band = "medium" if len(one_in_cases) == 1 else "low"
    elif approved:
        rid, a = next(iter(approved.items()))
        reason = f"Approved name from {', '.join(a.sources)}"
        first(rid, reason)
        plan_class, band = ("ready_to_map", "high") if a.wide and not elsewhere else ("needs_review", "medium")
    else:
        same = {i for i in normalized.get(_comparable(token), ()) if i in labels}
        if len(same) == 1:
            reason = "The same name written differently"
            first(next(iter(same)), reason)
            plan_class, band = "needs_review", "medium"
        elif choices:
            confirmed = [s for s in choices if of_cases.get(s["dim_id"], 0) >= max(1, _MOST * cases.total)]
            if confirmed:
                choices.sort(key=lambda s: s is not confirmed[0])
                reason, band = "A similar name that the linked cases confirm", "medium"
        for rid, n in of_cases.most_common(1):
            if n >= _MOST * cases.total and rid in labels and all(s["dim_id"] != rid for s in choices):
                choices.append(_suggestion(rid, labels[rid], n / cases.total, f"The {entity} of the linked cases"))
                if plan_class == "no_match":
                    plan_class, reason = "needs_review", f"The {entity} of the linked cases"

    for s in choices:
        if n := of_cases.get(s["dim_id"], 0):
            s["support"] = f"{entity.capitalize()} of {n} of the {cases.total} linked case(s)"
    if choices and of_cases and not of_cases.get(choices[0]["dim_id"]):
        choices[0]["support"] = f"The {cases.total} linked case(s) have other {entity}s: {_say(of_cases, labels)}"
    if entity == "customer" and choices:
        mine = _comparable(token)
        payer = [
            (i, n) for i, n in cases.distributor.most_common()
            if len(own := _comparable(_short(distributor_labels, i))) >= 4 and (mine.startswith(own) or own.startswith(mine))
        ]
        if payer:
            note = f"This looks like their distributor {_short(distributor_labels, payer[0][0])} ({payer[0][1]} case(s))"
            choices[0]["support"] = ". ".join(filter(None, (choices[0].get("support"), note)))
            same_name = _comparable(_short(labels, choices[0]["dim_id"])) == _comparable(_short(distributor_labels, payer[0][0]))
            if band == "low" and plan_class == "needs_review" and same_name and payer[0][1] >= _MOST * cases.total:
                reason, band = "A similar name that is also the distributor of the linked cases", "medium"
    return {
        "suggestions": choices[:_MAX_SUGGESTIONS],
        "plan_class": plan_class,
        "confidence": 1.0 if plan_class == "ready_to_map" else None,
        "match_reason": reason,
        "confidence_band": band if choices else None,
    }


def _hold_undone(item: dict[str, Any], entity: str, rows: list[Any]) -> None:
    """A match that a person took back is not ready again for the same record."""
    if item["plan_class"] == "ready_to_map" and item["suggestions"]:
        top = int(item["suggestions"][0]["dim_id"])
        if any(undone_target(r.flags_json, entity) == top for r in rows):
            item |= {
                "plan_class": "needs_review", "confidence": None, "confidence_band": "low",
                "match_reason": "A person set this match back to open",
            }


def _base(entity: str, token: str, sid: int, item: _Open) -> dict[str, Any]:
    return {
        "id": sid,
        "entity": entity,
        "token": token,
        "row_count": len(item.rows),
        "status": "unresolved",
        "sample_raw_values": [token],
        "case_codes": sorted(c for c in item.codes if c),
        "total_units": None,
        "total_reported_value": None,
        "amounts": {c: round(v, 4) for c, v in sorted(item.amounts.items())},
    }


# --------------------------------------------------------------------------- cases


def _case_candidate(
    base: dict[str, Any], item: _Open, fits: list[Fit], customers: Mapping[int, str], case_customers: Mapping[int, str]
) -> dict[str, Any]:
    suggestions = [
        {
            **_suggestion(
                f.case_id,
                " · ".join(filter(None, (f.code, f.name if f.name != f.code else None, f.status))),
                1.0,
                "The same case code" if f.rule == EXACT else "Part of a combined case code",
            ),
            "support": case_customers.get(f.case_id),
        }
        for f in fits
    ]
    one = len(fits) == 1
    # A customer that is not matched yet shows with the name in the file.
    names = sorted({n for r in item.rows if (n := customers.get(r.resolved_customer_id) or r.customer_token)})
    starts = [r.window_start for r in item.rows if r.window_start]
    ends = [r.window_end for r in item.rows if r.window_end]
    return {
        **base,
        "suggestions": suggestions,
        "plan_class": "ready_to_map" if one else "ambiguous_eligible" if fits else "no_match",
        "confidence": 1.0 if one else None,
        "confidence_band": "high" if one else "low" if fits else None,
        "match_reason": suggestions[0]["reason"] if one else f"{len(fits)} cases fit this code" if fits else None,
        "payment_customers": names,
        "window_start": min(starts).isoformat() if starts else None,
        "window_end": max(ends).isoformat() if ends else None,
        "promotion_type_raw": next((r.promotion_type_raw for r in item.rows if r.promotion_type_raw), None),
    }


# --------------------------------------------------------------------------- the view


def _ignored(rows: Iterable[Any], ids: Mapping[tuple[str, str], int], own_currency: str) -> list[dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if not left_out_by_person(row):
            continue
        for entity, info in ignored_entities(row.flags_json).items():
            token = _text(getattr(row, PAYMENTS.fields[entity][0])) if entity in PAYMENTS.fields else ""
            item = found.setdefault((entity, token), {"rows": 0, "cases": set(), "amounts": Counter(), "info": info})
            item["rows"] += 1
            item["cases"].add(_text(row.external_case_code))
            item["amounts"][_text(row.currency_code).upper() or own_currency] += float(row.amount or 0)
    out = [
        {
            "id": ids[surrogate_key(entity, token)],
            "entity": entity,
            "token": token,
            "row_count": item["rows"],
            "case_count": len(item["cases"] - {""}),
            "total_units": 0,
            "total_support": 0,
            "amounts": {c: round(v, 4) for c, v in sorted(item["amounts"].items())},
            "by": item["info"].get("by"),
            "at": item["info"].get("at"),
            "notes": item["info"].get("notes"),
        }
        for (entity, token), item in found.items()
        if surrogate_key(entity, token) in ids
    ]
    return sorted(out, key=lambda n: (-n["row_count"], n["entity"], n["token"].lower()))


def _names_of(db: Session, model: Any, ids: set[int]) -> dict[int, str]:
    return {int(i): str(n) for i, n in db.execute(select(model.id, model.name).where(model.id.in_(ids)))} if ids else {}


def _group(row: Any, fits: Mapping[str, list[Fit]]) -> str:
    if row.skip_apply:
        return left_out_by_check(row) or "ignored"
    if row.create_shell_case and row.linked_case_id is None:
        return "new_case"
    return "with_case" if _case_of(row, fits) is not None else "without_case"


def build_view(db: Session, job: ImportJob) -> PaymentView:
    """May commit new ids for names. Nothing else is written."""
    job_id = int(job.id)
    revision = current_revision(db, job_id)
    staged = list(db.execute(select(*_COLUMNS).where(_Line.import_job_id == job_id).order_by(_Line.id)))
    own_currency = tenant_currency_code(job.tenant_id) or "?"
    names = _open_names(staged, own_currency)
    wanted = {surrogate_key(e, t) for e, found in names.items() for t in found} | {
        surrogate_key(e, _text(getattr(r, PAYMENTS.fields[e][0])))
        for r in staged if left_out_by_person(r) for e in ignored_entities(r.flags_json) if e in PAYMENTS.fields
    }
    ids = _ids(db, job_id, wanted)
    fits = find_fits(db, job.tenant_id, names["case"])
    case_ids = {int(r.linked_case_id) for r in staged if r.linked_case_id is not None} | {
        f.case_id for found in fits.values() for f in found
    }
    parties = parties_of_cases(db, case_ids) if names["customer"] or names["distributor"] or fits else {}

    candidates: dict[str, list[dict[str, Any]]] = {"customer": [], "distributor": [], "case": []}
    indexes: dict[str, tuple[Any, Any]] = {}
    if names["customer"] or names["distributor"]:
        # Distributor names are read too: a payer is often the distributor of the case.
        ci, cl, di, dl, aliases = party_indexes(db, job, set(names["customer"]), set(names["distributor"]))
        indexes = {"customer": (ci, cl), "distributor": (di, dl)}
        for entity, (index, labels) in indexes.items():
            if not names[entity]:
                continue
            table = _fuzzy_table(index)
            normalized: dict[str, set[int]] = defaultdict(set)
            for rid in labels:
                if key := _comparable(_short(labels, rid)):
                    normalized[key].add(rid)
            approved = approved_elsewhere(db, job, entity, names[entity])
            evidence = _case_evidence(names[entity], fits, parties)
            for token, item in names[entity].items():
                intel = suggest_party_token(
                    token, index=index, labels=labels, fuzzy_table=table,
                    approved_alias_id=aliases.get(customer_source_token_alias_key(token)) if entity == "customer" else None,
                )
                graded = _party_candidate(
                    entity, token, intel, labels, normalized, approved.get(token, {}), evidence[token], dl
                )
                row = {**_base(entity, token, ids[surrogate_key(entity, token)], item), **graded}
                _hold_undone(row, entity, item.rows)
                candidates[entity].append(row)
    if names["case"]:
        matched = {int(r.resolved_customer_id) for r in staged if r.resolved_customer_id is not None}
        fit_ids = {f.case_id for found in fits.values() for f in found}
        customers = _names_of(db, DimCustomer, matched | {c for i in fit_ids for c in parties.get(i, (set(), set()))[0]})
        of_case = {i: ", ".join(sorted(customers.get(c, f"#{c}") for c in parties.get(i, (set(), set()))[0])) for i in fit_ids}
        for token, item in names["case"].items():
            base = _base("case", token, ids[surrogate_key("case", token)], item)
            row = _case_candidate(base, item, fits.get(token, []), customers, of_case)
            _hold_undone(row, "case", item.rows)
            candidates["case"].append(row)
    for found in candidates.values():
        found.sort(key=lambda c: (-c["row_count"], c["token"].lower()))
    return PaymentView(
        revision, staged, candidates, plan_from_candidates(job_id, candidates),
        _ignored(staged, ids, own_currency), {int(r.id): _group(r, fits) for r in staged},
    )


def has_text(candidate: Mapping[str, Any], needle: str) -> bool:
    """For the search over a whole tab: the name, its case codes, who paid and what is suggested."""
    texts = (
        candidate["token"], *candidate["case_codes"], *candidate.get("payment_customers", ()),
        *(s["label"] for s in candidate["suggestions"]),
    )
    return any(needle in str(t).lower() for t in texts)


#: The last results, for the pages of a list that is too long to send at once.
_shown: OrderedDict[tuple[int, Any], PaymentView] = OrderedDict()


def load_view(db: Session, job: ImportJob) -> PaymentView:
    view = build_view(db, job)
    key = (int(job.id), read_scope())
    _shown[key] = view
    _shown.move_to_end(key)
    while len(_shown) > 4:
        _shown.popitem(last=False)
    return view


def shown_view(job_id: int, revision: str | None) -> PaymentView | None:
    view = _shown.get((job_id, read_scope()))
    return view if view is not None and revision and view.revision == revision else None

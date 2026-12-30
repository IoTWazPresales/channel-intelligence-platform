"""Choose the product version of each historical CPOR row when several share the name (BACKLOG-307).

One name can mean different products for different customers and periods, so the choice is made per
row (customer, distributor, promotion dates) by the shared scoring in
``app.services.imports.product_version_evidence`` and shown grouped by version and level.

- High rows are ready rows of the resolution plan. Applying them writes one batch that can be undone.
- Medium rows are preselected and wait for a person. Low rows are chosen by a person, all that are
  left of a name together or some of them.
- A person's earlier choice is never replaced: a matched row is not touched, and an earlier choice
  for the name, or the version the case already has in CIP, comes before the history.
- For a row that is not High, what the case's distributor received is the first suggestion
  (:mod:`...received_versions`). It is Medium: a person confirms it.

The choice and its evidence are kept on the staged row (``flags_json.product_choice``) and in the
steward audit. Nothing is stored for a suggestion, so it is worked out again on every read and
follows a customer or distributor as soon as it is matched.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.cpor import CporCase, CporCaseLine
from app.models.cpor_historical import ImportCporHistoricalStagingLine
from app.models.dimensions import DimCustomer, DimDistributor, DimProduct
from app.models.ingestion import ImportJob
from app.models.steward_audit import StewardAuditEvent
from app.services.cpor.historical_import.ignored_names import name_column
from app.services.cpor.historical_import.received_versions import (
    BY_RECEIPTS,
    ReceivedVersion,
    ReceivedVersions,
)
from app.services.imports.distributor_sales_inventory import ProductResolutionIndex, _product_token_key
from app.services.imports.product_version_evidence import (
    HIGH,
    LOW,
    MEDIUM,
    Scope,
    VersionDecision,
    decide_version,
    exact_namer,
    first_on_record,
    load_version_evidence,
)
from app.services.imports.received_products import ReceivedProducts
from app.services.steward_audit import record_steward_audit_sync

if TYPE_CHECKING:
    from app.services.cpor.historical_import.history_store import HistoryStore

CHOICE_KEY = "product_choice"
UNDONE_KEY = "product_choice_undone"
#: The same for a customer or distributor: entity -> what a person took back on this row.
UNMATCHED_KEY = "steward_unmatched"
#: Audit action for a match a person took back (:mod:`...matched_names`).
UNDO_MATCH = "undo_match"
BY_HISTORY = "history"
#: ``VersionDecision.source`` when an earlier choice or the loaded case comes before what was found.
BY_EARLIER = "earlier"
BY_PERSON = "person"
#: Audit payloads for some rows of a name carry this, so they never count as a choice for all of it.
SCOPE_ROWS = "rows"
LEVELS = (HIGH, MEDIUM, LOW)
_COLLISION = "exact_key_collision:"
_NOT_EXACT = ("trailer_stripped", "inferred_base")
_GROUP_FACTOR = 100_000_000


class VersionChoiceError(ValueError):
    """The rows or versions sent are not what the job holds now."""


def group_id(candidate_id: int, product_id: int) -> int:
    """A plan row id for one version of one name. Negative, so it never equals a name's own id."""
    return -(int(candidate_id) * _GROUP_FACTOR + int(product_id))


def _token(row: ImportCporHistoricalStagingLine) -> str:
    return (row.sales_model_token or "").strip()


def _scope(row: ImportCporHistoricalStagingLine) -> Scope:
    return Scope(
        row.resolved_customer_id, row.resolved_distributor_id, row.window_start, row.window_end
    )


def undone_target(flags: Any, entity: str) -> int | None:
    """The record a person, or an undone batch, took off this row. Only a person puts it back."""
    if not isinstance(flags, dict):
        return None
    mark = flags.get(UNDONE_KEY) if entity == "product" else (flags.get(UNMATCHED_KEY) or {}).get(entity)
    target = (mark or {}).get("product_id" if entity == "product" else "target_id")
    return int(target) if target is not None else None


def jobs_with_choices(job: ImportJob) -> list[int]:
    """This job and the jobs it took rows from: where a person's choices for its names are recorded."""
    from app.services.cpor.historical_import.resolve import CARRIED_FROM_JOBS_KEY

    return [int(job.id), *((job.staged_metadata or {}).get(CARRIED_FROM_JOBS_KEY) or [])]


def _earlier_choices(
    db: Session, job: ImportJob, tokens: set[str]
) -> dict[str, tuple[int, StewardAuditEvent]]:
    """The last version a person chose for a whole name in this job or a job it took rows from, and
    did not take back since."""
    standing: dict[str, list[StewardAuditEvent]] = defaultdict(list)
    for event in db.scalars(
        select(StewardAuditEvent)
        .where(
            StewardAuditEvent.import_job_id.in_(jobs_with_choices(job)),
            StewardAuditEvent.tenant_id == job.tenant_id,
            StewardAuditEvent.importer == "cpor",
            StewardAuditEvent.entity_type == "product",
            StewardAuditEvent.action.in_(("map", "bulk_map", UNDO_MATCH)),
        )
        .order_by(StewardAuditEvent.id)
    ):
        payload = event.payload_json or {}
        if payload.get("scope") == SCOPE_ROWS or event.target_id is None:
            continue
        for name in [event.entity_token] if event.entity_token else payload.get("tokens", []):
            token = (name or "").strip()
            if token not in tokens:
                continue
            if event.action == UNDO_MATCH:
                standing[token] = [e for e in standing[token] if e.id != payload.get("event_id")]
            else:
                standing[token].append(event)
    return {token: (int(events[-1].target_id), events[-1]) for token, events in standing.items() if events}


def _loaded_versions(db: Session, codes: set[str], product_ids: set[int]) -> dict[str, set[int]]:
    """Versions already on the CIP case with this code. Another version would add a second line."""
    out: dict[str, set[int]] = defaultdict(set)
    ordered = sorted(codes)
    for i in range(0, len(ordered), 1000):
        for code, pid in db.execute(
            select(CporCase.case_code, CporCaseLine.product_id)
            .join(CporCaseLine, CporCaseLine.case_id == CporCase.id)
            .where(CporCase.case_code.in_(ordered[i : i + 1000]), CporCaseLine.product_id.in_(product_ids))
        ).tuples():
            out[code].add(pid)
    return out


def _prefer(decision: VersionDecision, product_id: int, why: str) -> VersionDecision:
    """A known choice comes first. History can agree with it, but never replaces it."""
    if decision.product_id == product_id:
        return replace(decision, level=HIGH if decision.level == HIGH else MEDIUM, reason=f"{why} {decision.reason}")
    what = "What was received" if decision.source == BY_RECEIPTS else "History"
    note = f" {what} points to another version: {decision.reason}" if decision.product_id else ""
    return replace(decision, level=MEDIUM, product_id=product_id, source=BY_EARLIER, reason=f"{why}{note}")


def _received_first(decision: VersionDecision, received: ReceivedVersion) -> VersionDecision:
    """What the distributor received, before what history suggests. Only for rows a person decides."""
    reason = received.reason
    if decision.level == MEDIUM:
        agrees = decision.product_id == received.product_id
        reason += f" {decision.reason}" if agrees else f" History points to another version: {decision.reason}"
    return replace(decision, level=MEDIUM, product_id=received.product_id, source=BY_RECEIPTS, reason=reason)


def decide_rows(
    db: Session,
    job: ImportJob,
    index: ProductResolutionIndex,
    versions: dict[str, tuple[list[int], bool]],
    rows: Iterable[ImportCporHistoricalStagingLine],
    history: HistoryStore | None = None,
) -> dict[int, VersionDecision]:
    """The decision for every open row, by staging line id.

    ``versions``: name -> (the products that match it, whether the name matches as written).
    ``history`` reuses what it already read, and what was decided from it, while neither changed.
    """
    rows = list(rows)
    open_rows = [r for r in rows if r.resolved_product_id is None and not r.skip_apply and _token(r) in versions]
    if not open_rows:
        return {}
    product_ids = {p for ids, _ in versions.values() for p in ids}
    # Of matched rows too: when one is set back to open, what was read still reaches its last day.
    ends = [r.window_end for r in rows if r.window_end]
    # Everyone's records, so the reason can say whether another version is known at all.
    until = max(ends) if ends else None
    decided: dict[tuple[tuple[int, ...], Scope], VersionDecision]
    if history is not None:
        evidence, on_record, decided = history.version_evidence(
            db, tenant_id=job.tenant_id, product_ids=product_ids, index=index, until=until
        )
    else:
        evidence = load_version_evidence(
            db,
            tenant_id=job.tenant_id,
            product_ids=product_ids,
            names_product=exact_namer(index),
            until=until,
        )
        on_record, decided = first_on_record(evidence), {}
    received: ReceivedVersions | None = None
    chosen = _earlier_choices(db, job, set(versions))
    loaded = _loaded_versions(db, {(r.case_code or "").strip() for r in open_rows}, product_ids)

    out: dict[int, VersionDecision] = {}
    for row in open_rows:
        token, scope = _token(row), _scope(row)
        ids, exact = versions[token]
        key = (tuple(ids), scope)
        base = decided.get(key)
        if base is None:
            base = decided[key] = decide_version(ids, scope, evidence, on_record=on_record)
        decision = base
        if not exact and decision.level == HIGH:
            decision = replace(
                decision,
                level=MEDIUM,
                reason=f"The catalogue does not have this name's ending. {decision.reason}",
            )
        # An open row that carries a choice had it taken back, by undo or by unmatching the name.
        flags = row.flags_json or {}
        if decision.level == HIGH and (flags.get(UNDONE_KEY) or flags.get(CHOICE_KEY)):
            decision = replace(
                decision, level=MEDIUM, reason=f"An earlier choice was undone here. {decision.reason}"
            )
        if decision.level != HIGH and scope.distributor_id is not None and scope.start is not None:
            if received is None:
                received = (
                    history.received_versions(db, job.tenant_id, index)
                    if history is not None
                    else ReceivedVersions(ReceivedProducts(db), index)
                )
            pick = received.suggestion(token, scope.distributor_id, scope.start, scope.end)
            # What a person took off this row is not put first again.
            if pick is not None and pick.product_id in ids and pick.product_id != undone_target(flags, "product"):
                decision = _received_first(decision, pick)
        there = loaded.get((row.case_code or "").strip(), set()) & set(ids)
        if token in chosen and chosen[token][0] in ids:
            pid, event = chosen[token]
            when = f" on {event.created_at:%d %b %Y}" if event.created_at else ""
            decision = _prefer(decision, pid, f"{event.actor} chose this version for this name{when}.")
        elif len(there) == 1:
            decision = _prefer(decision, next(iter(there)), "This case is already in CIP with this version.")
        out[int(row.id)] = decision
    return out


def _versions_of(candidate: dict[str, Any]) -> tuple[list[int], bool] | None:
    """The products that match the name, when several do. Similar names never get here."""
    suggestions = candidate.get("suggestions") or []
    if candidate.get("plan_class") != "ambiguous_eligible" or len(suggestions) < 2:
        return None
    reason = str(suggestions[0].get("reason") or "")
    if not reason.startswith(_COLLISION):
        return None
    return [int(s["dim_id"]) for s in suggestions], reason.removeprefix(_COLLISION) not in _NOT_EXACT


def add_version_groups(
    db: Session,
    job: ImportJob,
    index: ProductResolutionIndex | None,
    candidates: list[dict[str, Any]],
    rows: list[ImportCporHistoricalStagingLine],
    history: HistoryStore | None = None,
) -> dict[int, VersionDecision]:
    """Put each shared name's rows on its candidate, grouped by version and level."""
    versions = {c["token"]: v for c in candidates if (v := _versions_of(c))}
    if index is None or not versions:
        return {}
    decisions = decide_rows(db, job, index, versions, rows, history)
    by_token: dict[str, dict[tuple[str, int | None], list[Any]]] = defaultdict(lambda: defaultdict(list))
    saved: dict[str, Counter[int]] = defaultdict(Counter)
    for row in rows:
        if row.resolved_product_id is not None and _token(row) in versions:
            saved[_token(row)][int(row.resolved_product_id)] += 1
        decision = decisions.get(int(row.id))
        if decision is not None:
            pid = None if decision.level == LOW else decision.product_id
            by_token[_token(row)][decision.level, pid].append(row)

    for candidate in candidates:
        if candidate["token"] not in versions:
            continue
        # The versions share the name, so the SKU is what tells them apart.
        labels = {pid: f"SKU {index.products_by_id[pid].sku}" for pid in versions[candidate["token"]][0]}
        groups = []
        for (level, pid), lines in by_token[candidate["token"]].items():
            starts = [r.window_start for r in lines if r.window_start]
            ends = [r.window_end for r in lines if r.window_end]
            reasons = Counter(decisions[int(r.id)].reason for r in lines)
            groups.append(
                {
                    "id": group_id(candidate["id"], pid or 0),
                    "candidate_id": candidate["id"],
                    "token": candidate["token"],
                    "product_id": pid,
                    "label": labels.get(pid) if pid else None,
                    "level": level,
                    "row_count": len(lines),
                    "line_ids": sorted(int(r.id) for r in lines),
                    "case_codes": sorted({r.case_code for r in lines if r.case_code}),
                    "customer_count": len({r.customer_token for r in lines}),
                    "from": min(starts).isoformat() if starts else None,
                    "to": max(ends).isoformat() if ends else None,
                    "reason": reasons.most_common(1)[0][0],
                    "reason_count": len(reasons),
                }
            )
        groups.sort(key=lambda g: (LEVELS.index(g["level"]), -g["row_count"]))
        counts = {level: sum(g["row_count"] for g in groups if g["level"] == level) for level in LEVELS}
        won = Counter()
        for g in groups:
            won[g["product_id"]] += g["row_count"]
        total = sum(counts.values())
        mine = saved[candidate["token"]]
        candidate["suggestions"].sort(key=lambda s: -(won[int(s["dim_id"])] + mine[int(s["dim_id"])]))
        candidate["version_products"] = [
            {"product_id": pid, "label": labels[pid], "rows": won[pid], "saved_rows": mine[pid]}
            for pid in (int(s["dim_id"]) for s in candidate["suggestions"])
        ]
        for s in candidate["suggestions"]:
            s["support"] = f"Suggested for {won[int(s['dim_id'])]} of {total} rows"
        candidate["version_groups"] = groups
        candidate["version_levels"] = counts
        candidate["confidence_band"] = max(LEVELS, key=lambda level: (counts[level], LEVELS.index(level)))
        candidate["match_reason"] = f"{len(labels)} products share this name. The version is chosen per row"
    return decisions


def most_suggested(products: list[dict[str, Any]]) -> int | None:
    """The product that most rows of the name have or are suggested for. None when no row says."""
    best = max(products, key=lambda p: p["rows"] + p["saved_rows"], default=None)
    return best["product_id"] if best and best["rows"] + best["saved_rows"] else None


def saved_versions(db: Session, job: ImportJob, token: str) -> Counter[int]:
    """How many rows of this name already have each product."""
    line = ImportCporHistoricalStagingLine
    return Counter(
        int(pid)
        for pid in db.scalars(
            select(line.resolved_product_id).where(
                line.import_job_id == job.id, line.skip_apply.is_(False), name_column("product") == token.strip(),
                line.resolved_product_id.is_not(None),
            )
        )
    )


#: Catalogue columns that can tell two products with one name apart, besides the identifiers.
_CATALOGUE_FIELDS = (
    ("lifecycle_status", "Status"), ("name", "Name"), ("marketing_name", "Marketing name"),
    ("country_code", "Country"), ("launch_date", "Launched"), ("retired_date", "Retired"),
)
#: Of the other catalogue columns, those about the article itself: not prices, weights or packing.
_NOT_ABOUT_IT = re.compile(
    r"cost|price|freight|weight|qty|quantity|pallet|plt|carton|unnamed|creat|date|code|unit|_id$|_seq$|_range$|mode|sku|part|ean|upc|status|marketing",
    re.IGNORECASE,
)
_FIRST = ("memory", "storage", "processor", "cpu", "graphic", "gpu", "display", "operating", "os", "windows",
          "language", "color", "colour", "warranty", "office")
MAX_DIFFERENCES = 6


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    if isinstance(value, float) and value != value:
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= 80 else text[:79] + "…"


def catalogue_differences(products: list[DimProduct]) -> dict[int, list[dict[str, str]]]:
    """Per product, its value for the fields that are not the same for all of them."""
    from app.services.commercial_planner.read_model import specs_json_flat_string_map

    columns: list[tuple[str, list[str]]] = [
        (label, [_text(getattr(p, field)) for p in products]) for field, label in _CATALOGUE_FIELDS
    ]
    specs = [specs_json_flat_string_map(p.specs_json) for p in products]
    keys = sorted(
        {k for s in specs for k in s if re.search(r"[A-Za-z]{2}", k) and not _NOT_ABOUT_IT.search(k)},
        key=lambda k: (next((i for i, w in enumerate(_FIRST) if w in k.lower().split("_")), len(_FIRST)), k),
    )
    for key in keys:
        values = [_text(s.get(key)) for s in specs]
        if any(re.search("[A-Za-z]", v) for v in values):
            columns.append((key.removeprefix("cfg_").replace("_", " ").capitalize(), values))
    out: dict[int, list[dict[str, str]]] = {int(p.id): [] for p in products}
    seen: set[tuple[int, ...]] = set()
    for label, values in columns:
        groups = {v: i for i, v in enumerate(dict.fromkeys(v.casefold() for v in values))}
        shape = tuple(groups[v.casefold()] for v in values)
        # After a few fields, one more that splits them the same way says nothing new.
        if len(groups) < 2 or (shape in seen and len(products) > 2 and len(out[int(products[0].id)]) >= 3):
            continue
        seen.add(shape)
        for p, value in zip(products, values, strict=True):
            out[int(p.id)].append({"field": label, "value": value or "not set"})
        if len(out[int(products[0].id)]) >= MAX_DIFFERENCES:
            break
    return out


def describe_products(
    db: Session,
    product_ids: list[int],
    rows: list[ImportCporHistoricalStagingLine],
    decisions: dict[int, VersionDecision],
    saved: Counter[int],
) -> list[dict[str, Any]]:
    """One line per product that has this name, the most suggested first."""
    products = list(db.scalars(select(DimProduct).where(DimProduct.id.in_(product_ids)).order_by(DimProduct.id)))
    differs = catalogue_differences(products)
    levels: dict[int, Counter[str]] = defaultdict(Counter)
    customers: dict[int, set[Any]] = defaultdict(set)
    for row in rows:
        decision = decisions.get(int(row.id))
        if decision is None or decision.level == LOW or decision.product_id is None:
            continue
        levels[decision.product_id][decision.level] += 1
        customers[decision.product_id].add(row.resolved_customer_id or (row.customer_token or "").strip())
    out = [
        {
            "product_id": int(p.id),
            "part_number": p.part_number or p.sku,
            "ean": _product_token_key(p.ean) or None,
            "name": p.name,
            "differs": differs[int(p.id)],
            "rows": sum(levels[int(p.id)].values()),
            "customers": len(customers[int(p.id)]),
            "high": levels[int(p.id)][HIGH],
            "medium": levels[int(p.id)][MEDIUM],
            "saved_rows": saved[int(p.id)],
        }
        for p in products
    ]
    return sorted(out, key=lambda p: (-(p["rows"] + p["saved_rows"]), str(p["part_number"])))


def all_suggest(line_ids: Iterable[int], product_id: int, decisions: dict[int, VersionDecision]) -> bool:
    """Whether each of these rows still has this product as its suggestion."""
    found = (decisions.get(int(i)) for i in line_ids)
    return all(d is not None and d.level != LOW and d.product_id == product_id for d in found)


def rows_of_another(line_ids: Iterable[int], product_id: int, decisions: dict[int, VersionDecision]) -> int:
    """How many of these rows have a suggestion for another product."""
    return sum(
        d is not None and d.level != LOW and d.product_id is not None and d.product_id != product_id
        for d in (decisions.get(int(i)) for i in line_ids)
    )


def describe_rows(
    db: Session,
    rows: list[ImportCporHistoricalStagingLine],
    decisions: dict[int, VersionDecision],
) -> list[dict[str, Any]]:
    """Every decided row with its own reason. Rows with the same parties, dates and choice
    are one entry."""
    mine = [r for r in rows if int(r.id) in decisions]
    names = {}
    for model, label, ids in (
        (DimCustomer, DimCustomer.name, {r.resolved_customer_id for r in mine}),
        (DimDistributor, DimDistributor.name, {r.resolved_distributor_id for r in mine}),
    ):
        names[model] = dict(db.execute(select(model.id, label).where(model.id.in_(ids - {None}))).tuples().all())
    grouped: dict[tuple, list[Any]] = defaultdict(list)
    for r in mine:
        d = decisions[int(r.id)]
        grouped[
            r.resolved_customer_id, r.customer_token, r.resolved_distributor_id, r.distributor_token,
            r.window_start, r.window_end, d.level, d.product_id, d.reason,
        ].append(r)
    out = []
    for (cid, ctok, did, dtok, start, end, level, pid, reason), lines in grouped.items():
        out.append(
            {
                "key": min(int(r.id) for r in lines),
                "customer": names[DimCustomer].get(cid) or ctok,
                "customer_matched": cid is not None,
                "distributor": names[DimDistributor].get(did) or dtok,
                "distributor_matched": did is not None,
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "level": level,
                "product_id": pid,
                "reason": reason,
                "row_count": len(lines),
                "line_ids": sorted(int(r.id) for r in lines),
                "case_codes": sorted({r.case_code for r in lines if r.case_code}),
            }
        )
    out.sort(key=lambda i: (LEVELS.index(i["level"]), i["customer"] or "", i["start"] or "", i["key"]))
    return out


def level_totals(candidates: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Rows and cases at each level, for the summary."""
    out = {}
    for level in LEVELS:
        groups = [g for c in candidates for g in c.get("version_groups") or [] if g["level"] == level]
        out[level] = {
            "rows": sum(g["row_count"] for g in groups),
            "cases": len({code for g in groups for code in g["case_codes"]}),
            "groups": len(groups),
        }
    return out


def shorten_groups(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Leave only what the list shows on each name. Returns, for the review, the medium groups whole
    and one line per name for its rows without a suggestion."""
    medium, remaining = [], []
    for candidate in candidates:
        groups = candidate.get("version_groups") or []
        products = candidate.pop("version_products", [])
        medium += [g for g in groups if g["level"] == MEDIUM]
        remaining += [
            {**g, "product_id": most_suggested(products), "products": products} for g in groups if g["level"] == LOW
        ]
        if groups:
            candidate["version_groups"] = [
                {k: g[k] for k in ("id", "level", "product_id", "label", "row_count")} for g in groups
            ]
    return medium, sorted(remaining, key=lambda g: (-g["row_count"], g["token"]))


# --------------------------------------------------------------------------- writing


def new_batch_id() -> str:
    return uuid.uuid4().hex


def write_choice(
    db: Session,
    job: ImportJob,
    *,
    token: str,
    product_id: int,
    line_ids: Iterable[int],
    decisions: dict[int, VersionDecision],
    by: str,
    batch_id: str,
    user: dict[str, Any] | None,
) -> int:
    """Set the version on exactly these open rows and keep the evidence. All of them or none."""
    line = ImportCporHistoricalStagingLine
    wanted = sorted({int(i) for i in line_ids})
    rows = list(
        db.scalars(
            select(line)
            .where(
                line.id.in_(wanted),
                line.import_job_id == job.id,
                line.skip_apply.is_(False),
                line.resolved_product_id.is_(None),
            )
            .order_by(line.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if not wanted or len(rows) != len(wanted) or any(_token(r) != token for r in rows):
        raise VersionChoiceError("Some of these rows changed. Refresh the plan.")
    at = datetime.now(UTC).isoformat(timespec="seconds")
    actor = (user or {}).get("display_name") or (user or {}).get("email") or (user or {}).get("id")
    for row in rows:
        decision = decisions.get(int(row.id))
        flags = dict(row.flags_json or {})
        flags.pop(UNDONE_KEY, None)
        flags[CHOICE_KEY] = {
            "batch": batch_id,
            "by": by,
            "actor": str(actor) if actor else None,
            "at": at,
            "product_id": int(product_id),
            "evidence": decision.to_json() if decision is not None else None,
        }
        row.resolved_product_id = int(product_id)
        row.flags_json = flags
    db.flush()
    reasons = Counter(decisions[i].reason for i in wanted if i in decisions)
    record_steward_audit_sync(
        {**(user or {}), "tenant_id": job.tenant_id},
        action="auto_map" if by == BY_HISTORY else "map",
        importer="cpor",
        entity_type="product",
        entity_token=token,
        import_job_id=int(job.id),
        target_dim="product",
        target_id=int(product_id),
        payload={
            "scope": SCOPE_ROWS,
            "batch": batch_id,
            "updated": len(rows),
            "line_ids": wanted,
            "reasons": dict(reasons.most_common(20)),
        },
        db=db,
    )
    return len(rows)


def _can_undo(job: ImportJob, row: ImportCporHistoricalStagingLine) -> bool:
    """A loaded case keeps its product: undoing the staged row would not change the case."""
    if job.stage != "loaded":
        return True
    apply = ((job.staged_metadata or {}).get("cpor_historical") or {}).get("apply") or {}
    return (row.case_code or "").strip() in (apply.get("blocked_detail") or {})


def _automatic(row: ImportCporHistoricalStagingLine) -> dict[str, Any] | None:
    choice = (row.flags_json or {}).get(CHOICE_KEY)
    if not isinstance(choice, dict) or choice.get("by") != BY_HISTORY:
        return None
    return choice if choice.get("product_id") == row.resolved_product_id else None


def automatic_batches(job: ImportJob, rows: Iterable[ImportCporHistoricalStagingLine]) -> list[dict[str, Any]]:
    """What was chosen automatically and can still be undone, newest first."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        choice = _automatic(row)
        if choice is None or not _can_undo(job, row):
            continue
        batch = out.setdefault(
            choice["batch"], {"batch": choice["batch"], "at": choice["at"], "actor": choice["actor"], "rows": 0}
        )
        batch["rows"] += 1
    return sorted(out.values(), key=lambda b: b["at"], reverse=True)


def undo_batch(db: Session, job: ImportJob, batch_id: str, user: dict[str, Any] | None) -> int:
    """Take back one automatic batch. Rows a person changed since, and loaded cases, stay."""
    line = ImportCporHistoricalStagingLine
    rows = [
        r
        for r in db.scalars(
            select(line)
            .where(
                line.import_job_id == job.id,
                line.flags_json[CHOICE_KEY]["batch"].astext == batch_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if _automatic(r) is not None and _can_undo(job, r)
    ]
    if not rows:
        return 0
    products = Counter(int(r.resolved_product_id) for r in rows)
    for row in rows:
        flags = dict(row.flags_json or {})
        flags[UNDONE_KEY] = {"batch": batch_id, "product_id": flags.pop(CHOICE_KEY)["product_id"]}
        row.flags_json = flags
        row.resolved_product_id = None
    db.flush()
    record_steward_audit_sync(
        {**(user or {}), "tenant_id": job.tenant_id},
        action="undo_auto_map",
        importer="cpor",
        entity_type="product",
        import_job_id=int(job.id),
        target_dim="product",
        payload={"batch": batch_id, "updated": len(rows), "products": dict(products),
                 "line_ids": sorted(int(r.id) for r in rows)},
        db=db,
    )
    return len(rows)


def decisions_for_names(
    db: Session,
    job: ImportJob,
    tokens: Iterable[str],
    history: HistoryStore | None = None,
    index: ProductResolutionIndex | None = None,
) -> tuple[list[ImportCporHistoricalStagingLine], dict[int, VersionDecision], dict[str, list[int]]]:
    """Open rows, decisions and matching products for some names, worked out now.

    ``index``: the catalogue the person's screen was made from, so a save does not wait for a new one.
    """
    from app.services.cpor.historical_import.resolve import _product_exact_ids
    from app.services.imports.product_resolution_index_cache import get_product_resolution_index

    wanted = {t.strip() for t in tokens if t and t.strip()}
    line = ImportCporHistoricalStagingLine
    rows = list(
        db.scalars(
            select(line)
            .where(
                line.import_job_id == job.id, line.skip_apply.is_(False), line.resolved_product_id.is_(None),
                name_column("product").in_(wanted),
            )
            .execution_options(populate_existing=True)
        )
    )
    if index is None:
        index = get_product_resolution_index(db, tenant_id=job.tenant_id)
    versions = {}
    for token in wanted:
        ids, tier = _product_exact_ids(index, token)
        if len(ids) > 1:
            versions[token] = (ids, tier not in _NOT_EXACT)
    return rows, decide_rows(db, job, index, versions, rows, history), {t: ids for t, (ids, _) in versions.items()}

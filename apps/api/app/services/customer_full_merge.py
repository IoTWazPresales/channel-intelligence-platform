"""Full customer merge (name-similarity groups) — preview + confirm, modelled on alias-scope merge."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer
from app.services.commercial_planner.open_channel_customer import OPEN_CHANNEL_CUSTOMER_CODE
from app.services.customer_duplicate_groups import (
    _CustomerRow,
    build_duplicate_groups,
    survivor_hint_sort_key,
)
from app.services.customer_fk_discovery import discover_customer_fk_columns, extra_customer_ref_specs
from app.services.customer_full_repoint import (
    DERIVED_REPLACED_REASON,
    CustomerFullRepointAbortError,
    count_customer_fk_refs,
    derived_rows_to_replace,
    merge_key_collisions,
    repoint_customer_footprint_full,
)

_LEGAL_FORM_PATTERN = re.compile(
    r"\b(?:pty|ltd|cc|inc|llc|corp|corporation|limited|proprietary)\b",
    re.IGNORECASE,
)


logger = logging.getLogger(__name__)


class CustomerFullMergeError(ValueError):
    pass


def _load_all_customer_rows(db: Session) -> list[_CustomerRow]:
    rows = db.execute(
        select(
            DimCustomer.id,
            DimCustomer.code,
            DimCustomer.name,
            DimCustomer.customer_status,
            DimCustomer.created_at,
        )
        .where(DimCustomer.merged_into_customer_id.is_(None))
        .order_by(DimCustomer.id.asc())
    ).all()
    return [
        _CustomerRow(
            id=int(r.id),
            code=str(r.code),
            name=str(r.name),
            customer_status=str(r.customer_status or ""),
            created_at=r.created_at,
        )
        for r in rows
    ]


def _members_for_similarity_key(db: Session, similarity_key: str) -> list[_CustomerRow]:
    key = (similarity_key or "").strip()
    if not key:
        raise CustomerFullMergeError("similarity_key is required")
    for group in build_duplicate_groups(_load_all_customer_rows(db)):
        if group["similarity_key"] == key:
            return list(group["members"])
    raise CustomerFullMergeError(f"No duplicate group found for similarity_key={key!r}")


def _members_for_related_merge(
    db: Session,
    *,
    similarity_key: str,
    customer_ids: list[int] | None,
) -> list[_CustomerRow]:
    """``related:<anchor>`` keys: customer_ids must be a subset (2 or more) of the server-computed group."""
    from app.services.customer_related_master_groups import (
        RELATED_SIMILARITY_KEY_PREFIX,
        related_group_members_for_key,
    )

    anchor_key = similarity_key[len(RELATED_SIMILARITY_KEY_PREFIX) :].strip()
    if not anchor_key:
        raise CustomerFullMergeError("related similarity_key requires an anchor key")
    group_members = related_group_members_for_key(db, anchor_key)
    if not group_members:
        raise CustomerFullMergeError(f"No related group found for similarity_key={similarity_key!r}")
    if customer_ids is None:
        raise CustomerFullMergeError("customer_ids is required for a related-name merge")
    provided = sorted({int(x) for x in customer_ids})
    if len(provided) < 2:
        raise CustomerFullMergeError("Pick at least 2 customers from the related group")
    by_id = {m.id: m for m in group_members}
    if any(pid not in by_id for pid in provided):
        raise CustomerFullMergeError("customer_ids must be a subset of the related group")
    return sorted((by_id[i] for i in provided), key=survivor_hint_sort_key)


def _merge_members(db: Session, similarity_key: str, customer_ids: list[int] | None) -> list[_CustomerRow]:
    from app.services.customer_related_master_groups import RELATED_SIMILARITY_KEY_PREFIX

    key = (similarity_key or "").strip()
    if key.startswith(RELATED_SIMILARITY_KEY_PREFIX):
        return _members_for_related_merge(db, similarity_key=key, customer_ids=customer_ids)
    members = _members_for_similarity_key(db, key)
    if customer_ids is not None:
        provided = sorted({int(x) for x in customer_ids})
        if provided != sorted(m.id for m in members):
            raise CustomerFullMergeError("customer_ids must match the duplicate group members")
    return members


def _default_survivor_id(members: list[_CustomerRow]) -> int:
    if len(members) < 2:
        raise CustomerFullMergeError("Group must have at least 2 members")
    return sorted(members, key=survivor_hint_sort_key)[0].id


def _assert_survivor_valid(db: Session, *, survivor_id: int, member_ids: list[int]) -> DimCustomer:
    if int(survivor_id) not in member_ids:
        raise CustomerFullMergeError(f"survivor_id {survivor_id} is not a member of this group")
    survivor = db.get(DimCustomer, int(survivor_id))
    if survivor is None:
        raise CustomerFullMergeError(f"survivor_id {survivor_id} not found")
    if survivor.code == OPEN_CHANNEL_CUSTOMER_CODE:
        raise CustomerFullMergeError("OPEN_CHANNEL cannot be a merge survivor")
    return survivor


def _reject_non_customer_entities(member_ids: list[int]) -> None:
    """Products and distributors are out of scope — only dim_customer ids allowed."""
    # Callers pass dim_customer ids from duplicate groups; explicit guard for API misuse.
    if not member_ids or any(int(x) <= 0 for x in member_ids):
        raise CustomerFullMergeError("customer_ids must be positive dim_customer ids")


def _legal_form_ambiguity_flags(members: list[_CustomerRow]) -> list[str]:
    forms: set[str] = set()
    for m in members:
        hits = {x.lower() for x in _LEGAL_FORM_PATTERN.findall(m.name or "")}
        if hits:
            forms |= hits
    if len(forms) > 1:
        return [f"multiple_legal_forms:{','.join(sorted(forms))}"]
    raw_names = {(m.name or "").strip().lower() for m in members}
    if len(raw_names) > 1 and len(forms) >= 1:
        return ["name_variants_with_legal_form"]
    return []


def _fk_enumeration_report(db: Session) -> dict[str, Any]:
    cols = discover_customer_fk_columns(db)
    extras = extra_customer_ref_specs()
    return {
        "pg_constraint_fk_columns": [f"{t}.{c}" for t, c in cols],
        "extra_ref_specs": [f"{t}.{c} ({w})" for t, c, w in extras],
        "note": "commercial_lineup_case_po has no customer_id FK — PO links repoint via purchase_order only",
    }


def preview_customer_full_merge(
    db: Session,
    *,
    similarity_key: str,
    survivor_id: int | None,
    audit_note: str,
    customer_ids: list[int] | None = None,
) -> dict[str, Any]:
    note = (audit_note or "").strip()
    if not note:
        raise CustomerFullMergeError("audit_note is required")

    members = _merge_members(db, similarity_key, customer_ids)
    member_ids = [m.id for m in members]
    _reject_non_customer_entities(member_ids)

    kid = int(survivor_id) if survivor_id is not None else _default_survivor_id(members)
    _assert_survivor_valid(db, survivor_id=kid, member_ids=member_ids)
    losers = [int(x) for x in member_ids if int(x) != kid]

    loser_plans: list[dict[str, Any]] = []
    blocked_reasons: list[str] = []
    for index, lid in enumerate(losers):
        fk_breakdown = [
            {"label": k, "count": v} for k, v in sorted(count_customer_fk_refs(db, lid).items())
        ]
        derived = derived_rows_to_replace(db, lid)
        # The same check the merge runs: a unique-key collision on kept rows blocks the merge.
        collisions = merge_key_collisions(db, loser_id=lid, keeper_id=kid, earlier_loser_ids=losers[:index])
        name = next((m.name for m in members if m.id == lid), None)
        blocked_reasons += [f"{name} ({lid}): {c['reason']}" for c in collisions]
        loser_plans.append(
            {
                "customer_id": lid,
                "customer_code": next((m.code for m in members if m.id == lid), None),
                "customer_name": name,
                "fk_breakdown": fk_breakdown,
                "rows_to_move": sum(int(x["count"]) for x in fk_breakdown) - sum(derived.values()),
                "derived_replaced": [
                    {"table": t, "rows": n, "reason": DERIVED_REPLACED_REASON} for t, n in sorted(derived.items())
                ],
                "key_collisions": collisions,
                "action": "repoint_and_soft_redirect",
            }
        )

    from app.services.customer_merge_alias_seal import seal_loser_display_name_aliases

    seal_plan = seal_loser_display_name_aliases(
        db, keeper_id=kid, loser_ids=losers, audit_note=note, dry_run=True
    )

    return {
        "dry_run": True,
        "merge_kind": "customer_full",
        "similarity_key": similarity_key,
        "survivor_id": kid,
        "loser_ids": losers,
        "member_ids": member_ids,
        "loser_plans": loser_plans,
        "blocked": bool(blocked_reasons),
        "blocked_reasons": blocked_reasons,
        "alias_seal_plan": seal_plan,
        "ambiguity_flags": _legal_form_ambiguity_flags(members),
        "fk_enumeration": _fk_enumeration_report(db),
        "audit_note": note,
    }


def preview_customer_full_merge_bulk(
    db: Session,
    *,
    groups: list[dict[str, Any]],
    audit_note: str,
) -> dict[str, Any]:
    note = (audit_note or "").strip()
    if not note:
        raise CustomerFullMergeError("audit_note is required")
    if not groups:
        raise CustomerFullMergeError("At least one group is required")

    previews: list[dict[str, Any]] = []
    total_losers = 0
    total_fk_rows = 0
    blocked_groups: list[str] = []
    for g in groups:
        sk = str(g.get("similarity_key") or "").strip()
        sid = g.get("survivor_id")
        p = preview_customer_full_merge(
            db,
            similarity_key=sk,
            survivor_id=int(sid) if sid is not None else None,
            audit_note=note,
            customer_ids=g.get("customer_ids"),
        )
        previews.append(p)
        if p.get("blocked"):
            blocked_groups.append(sk)
        total_losers += len(p.get("loser_ids") or [])
        for lp in p.get("loser_plans") or []:
            total_fk_rows += sum(int(x.get("count") or 0) for x in lp.get("fk_breakdown") or [])

    return {
        "dry_run": True,
        "merge_kind": "customer_full_bulk",
        "group_count": len(previews),
        "total_loser_customers": total_losers,
        "total_fk_rows_to_repoint": total_fk_rows,
        "blocked": bool(blocked_groups),
        "blocked_group_keys": blocked_groups,
        "group_previews": previews,
        "fk_enumeration": _fk_enumeration_report(db),
        "audit_note": note,
    }


def enqueue_keeper_recompute(db: Session, distributor_ids: list[int]) -> list[dict[str, Any]]:
    """After a committed merge: the existing post-apply velocity recompute (which chains
    forecasting and the demand forecast) for each distributor whose rows moved. It is stamped
    with the distributor's latest import job, as the delete-figures recompute does. A failed
    enqueue is reported, never fatal: the merge is already committed."""
    from app.services.imports.dsi_velocity_enqueue import enqueue_dsi_velocity_compute

    out: list[dict[str, Any]] = []
    for dist in distributor_ids:
        stamp = db.scalar(
            text(
                """
                SELECT max(j) FROM (
                    SELECT max(source_import_job_id) AS j FROM fact_sales_sellout WHERE distributor_id = :dist
                    UNION ALL SELECT max(source_import_job_id) FROM fact_inventory_distributor WHERE distributor_id = :dist
                ) s
                """
            ),
            {"dist": int(dist)},
        )
        if stamp is None:
            out.append({"distributor_id": int(dist), "status": "skipped_no_import_job"})
            continue
        try:
            task_id, _async = enqueue_dsi_velocity_compute(int(stamp), distributor_id=int(dist), detach_from_caller=True)
            out.append({"distributor_id": int(dist), "import_job_id": int(stamp), "task_id": task_id, "status": "queued"})
        except Exception as exc:  # noqa: BLE001 - the merge is committed; report and continue
            logger.exception("customer merge recompute enqueue failed distributor=%s", dist)
            out.append({"distributor_id": int(dist), "status": "failed", "error": str(exc)[:200]})
    db.rollback()  # close the read transaction the stamp queries opened
    return out


def confirm_customer_full_merge_sync(
    db: Session,
    *,
    similarity_key: str,
    survivor_id: int,
    audit_note: str,
    performed_by: str | None = None,
    customer_ids: list[int] | None = None,
) -> dict[str, Any]:
    preview = preview_customer_full_merge(
        db,
        similarity_key=similarity_key,
        survivor_id=survivor_id,
        audit_note=audit_note,
        customer_ids=customer_ids,
    )
    kid = int(preview["survivor_id"])
    losers = [int(x) for x in preview["loser_ids"]]
    if preview.get("blocked"):
        db.rollback()
        raise CustomerFullMergeError("Merge blocked, nothing changed. " + " ".join(preview["blocked_reasons"]))
    survivor = db.get(DimCustomer, kid)
    if survivor is None:
        raise CustomerFullMergeError("Survivor missing at apply time")

    stamp = datetime.now(timezone.utc).isoformat()
    actor = (performed_by or "steward").strip() or "steward"
    merge_line = (
        f"[customer-full merge {stamp}] key={similarity_key}; survivor={kid}; losers={losers}; "
        f"by={actor}; note={audit_note.strip()[:400]}"
    )
    prior = (survivor.notes_summary or "").strip()
    survivor.notes_summary = f"{prior}\n{merge_line}".strip()[:512]
    db.add(survivor)

    repoint_stats: list[dict[str, Any]] = []
    soft_redirected: list[int] = []

    try:
        for lid in losers:
            lp = next((x for x in preview["loser_plans"] if int(x["customer_id"]) == lid), None)
            expected = {
                str(x["label"]): int(x["count"]) for x in (lp.get("fk_breakdown") if lp else [])
            }
            stats = repoint_customer_footprint_full(
                db,
                loser_id=lid,
                keeper_id=kid,
                expected_counts=expected,
                replace_derived=True,
            )
            repoint_stats.append({"customer_id": lid, **stats})

            loser_row = db.get(DimCustomer, lid)
            if loser_row is not None:
                loser_row.merged_into_customer_id = kid
                if loser_row.customer_status not in ("merged", "inactive"):
                    loser_row.customer_status = "merged"
                db.add(loser_row)
                soft_redirected.append(lid)
            db.flush()
    except CustomerFullRepointAbortError as exc:
        db.rollback()
        raise CustomerFullMergeError(str(exc)) from exc
    except IntegrityError as exc:
        # Defence in depth: the preview's key check should have blocked this. All or nothing.
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None) or "a unique key"
        raise CustomerFullMergeError(
            f"Merge rolled back, nothing changed: a moved row would duplicate the keeper's row on {constraint}."
        ) from exc

    # BACKLOG-081: seal each merged-away name to the keeper. Conflicts are reported, never fatal.
    from app.services.customer_merge_alias_seal import seal_loser_display_name_aliases, seal_summary
    from app.services.platform_audit import record_platform_audit_sync

    seal = seal_loser_display_name_aliases(
        db, keeper_id=kid, loser_ids=soft_redirected, audit_note=audit_note
    )
    record_platform_audit_sync(
        db,
        None,
        area="admin",
        action="customer_merge",
        target_type="customer",
        target_id=str(kid),
        detail={
            "similarity_key": similarity_key,
            "keeper_id": kid,
            "loser_ids": soft_redirected,
            # Rows moved from each merged record, so a later keeper change can show each side.
            "rows_moved": {
                str(s["customer_id"]): sum(v for v in s.get("table_updates", {}).values() if isinstance(v, int))
                for s in repoint_stats
            },
            "alias_seal": seal_summary(seal),
            "derived_deleted": {str(s["customer_id"]): s.get("derived_deleted", {}) for s in repoint_stats},
            "audit_note": audit_note.strip()[:400],
        },
        actor_label=actor,
    )
    db.commit()
    recompute = enqueue_keeper_recompute(
        db, sorted({d for s in repoint_stats for d in s.get("recompute_distributor_ids", [])})
    )
    logger.info(
        "customer_full_merge keeper=%s losers=%s alias_seal=%s", kid, soft_redirected, seal_summary(seal)
    )
    return {
        "dry_run": False,
        "merge_kind": "customer_full",
        "similarity_key": similarity_key,
        "survivor_id": kid,
        "loser_ids": losers,
        "repoint_stats": repoint_stats,
        "soft_redirected_customer_ids": soft_redirected,
        "recompute": recompute,
        "audit_note": audit_note.strip(),
        **seal,
    }

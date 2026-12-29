"""New customers and distributors for names a person picked. Never made by a rule or by similarity.

Checks are per name, so one name that already exists or is not valid is skipped with its reason and
the others still go through. The preview and the apply use the same checks. The caller maps the rows
and owns the transaction.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer, DimDistributor
from app.models.import_distributor_si import DistributorSourceTokenAlias
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.imports.distributor_sales_inventory import _norm_key
from app.services.imports.dsi_customer_alias_scope import (
    customer_alias_scope_key,
    insert_approved_customer_alias_on_conflict_do_nothing,
    load_approved_customer_aliases_for_scopes,
)
from app.services.imports.dsi_customer_name_normalization import normalize_customer_name_for_similarity
from app.services.imports.dsi_steward_candidate_ops import DISTRIBUTOR_PROVISIONAL_SUSPICIOUS, StewardOpError
from app.services.imports.provisional_customer import insert_provisional_customer
from app.services.imports.provisional_entity_identity import (
    canonical_provisional_entity_name_key,
    customer_source_token_alias_key,
    is_non_entity_customer_provisional_token,
)
from app.services.imports.shipment_evidence_steward_ops import _allocate_tmp_distributor_code
from app.services.imports.tenant_mapping_scope import tenant_scope_predicate
from app.services.merge_redirect import build_redirect_map

NAME_MAX = 256


def _historical_source(db: Session, job: ImportJob) -> int:
    source = db.scalar(
        select(SourceDefinition.id)
        .join(ImportTemplate, ImportTemplate.id == SourceDefinition.import_template_id)
        .where(
            SourceDefinition.id == job.source_id,
            SourceDefinition.tenant_id == job.tenant_id,
            ImportTemplate.slug == job.template_slug,
        )
    )
    if source is None:
        raise StewardOpError("Invalid historical import source.", status_code=409)

    return source


# --------------------------------------------------------------------------- remembering a name


def approve_source_name(
    db: Session, job: ImportJob, token: str, customer_id: int, *, source: int | None = None
) -> int:
    """Only after an explicit steward decision. Never change another target's approved alias."""
    key = customer_source_token_alias_key(token)
    if not key or is_non_entity_customer_provisional_token(raw_token=token):
        raise StewardOpError("This name cannot be saved as a customer alias.", status_code=400)
    if source is None:
        source = _historical_source(db, job)
    alias = insert_approved_customer_alias_on_conflict_do_nothing(
        db,
        customer_id=customer_id,
        raw_token=token,
        normalized_token=key,
        source_definition_id=source,
        distributor_id=None,
        dealer_group_token=None,
        notes="Steward-confirmed CPOR historical customer mapping",
        created_from_import_job_id=job.id,
        import_entity_mapping_candidate_id=None,
        tenant_id=job.tenant_id,
    )
    if alias is None:
        raise StewardOpError("Customer alias changed. Refresh the job.", status_code=409)
    return alias


def approve_distributor_name(
    db: Session, job: ImportJob, token: str, distributor_id: int, *, source: int | None = None
) -> int:
    """The same for a distributor, in the table DSI and shipments use."""
    key = _norm_key(token)
    if not key or key in DISTRIBUTOR_PROVISIONAL_SUSPICIOUS:
        raise StewardOpError("This name cannot be saved as a distributor alias.", status_code=400)
    alias = DistributorSourceTokenAlias(
        tenant_id=job.tenant_id,
        distributor_id=distributor_id,
        raw_token=token[:512],
        normalized_token=key[:512],
        source_definition_id=source if source is not None else _historical_source(db, job),
        status="approved",
        notes="Steward-confirmed CPOR historical distributor mapping",
        created_from_import_job_id=job.id,
    )
    try:
        with db.begin_nested():
            db.add(alias)
            db.flush()
    except IntegrityError as exc:
        raise StewardOpError("Distributor alias changed. Refresh the job.", status_code=409) from exc
    return int(alias.id)


REMEMBER = {"customer": approve_source_name, "distributor": approve_distributor_name}


# --------------------------------------------------------------------------- checks


@dataclass
class NewParty:
    """One name to create, and what the checks said about it."""

    token: str
    name: str
    skip_reason: str | None = None
    detail: str | None = None
    #: The one record that already has this name: ``id``, ``name`` and ``code``.
    existing: dict[str, Any] | None = None


@dataclass
class NewPartyOptions:
    """What the person filled in for the new records. The same fields as for DSI."""

    region_id: int | None = None
    channel_id: int | None = None
    partner_tier: str = "unmanaged"
    preferred_distributor_id: int | None = None
    notes: str | None = None
    allow_placeholder: bool = False
    code: str | None = None
    display_names: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Kind:
    noun: str
    model: Any
    merged_into: str
    status: str


_KINDS = {
    "customer": _Kind("customer", DimCustomer, "merged_into_customer_id", "customer_status"),
    "distributor": _Kind("distributor", DimDistributor, "merged_into_distributor_id", "distributor_status"),
}


def _approved_targets(db: Session, job: ImportJob, entity: str, source: int, tokens: list[str]) -> dict[str, int]:
    """Names this source already has an approved match for."""
    if entity == "customer":
        keys = {t: customer_source_token_alias_key(t) for t in tokens}
        aliases = load_approved_customer_aliases_for_scopes(
            db, {customer_alias_scope_key(k, source, None) for k in keys.values() if k}, tenant_id=job.tenant_id
        )
        by_key = {scope[0]: int(a.customer_id) for scope, a in aliases.items()}
    else:
        keys = {t: _norm_key(t)[:512] for t in tokens}
        alias = DistributorSourceTokenAlias
        by_key = {
            str(k): int(did)
            for k, did in db.execute(
                select(alias.normalized_token, alias.distributor_id).where(
                    alias.status == "approved",
                    alias.source_definition_id == source,
                    alias.normalized_token.in_(set(keys.values())),
                    tenant_scope_predicate(alias, job.tenant_id),
                )
            )
        }
    return {t: by_key[k] for t, k in keys.items() if k in by_key}


def check_new_parties(
    db: Session, job: ImportJob, entity: str, tokens: list[str], options: NewPartyOptions
) -> dict[str, NewParty]:
    """Whether each name can become a new record. Nothing is written."""
    kind = _KINDS[entity]
    model = kind.model
    source = _historical_source(db, job)
    # Verified, provisional and merged records all count as existing.
    records = db.execute(
        select(model.id, model.name, model.code, getattr(model, kind.merged_into), getattr(model, kind.status))
        .where(model.tenant_id == job.tenant_id)
        .order_by(model.id)
    ).all()
    redirect = build_redirect_map((r[0], r[3]) for r in records)
    living = {int(r[0]): {"id": int(r[0]), "name": r[1], "code": r[2]} for r in records if r[3] is None and r[4] != "merged"}
    by_key: dict[str, list[int]] = defaultdict(list)
    similar: dict[str, list[str]] = defaultdict(list)
    for rid, name, code, *_ in records:
        for value in (name, code):
            key = canonical_provisional_entity_name_key(value)
            target = redirect[int(rid)]
            if key and target not in by_key[key]:
                by_key[key].append(target)
        if int(rid) in living and (loose := normalize_customer_name_for_similarity(name).replace(" ", "")):
            similar[loose].append(name)
    approved = _approved_targets(db, job, entity, source, tokens)
    code_taken = bool(options.code) and any(r[2] == options.code for r in records)

    out: dict[str, NewParty] = {}
    in_batch: dict[str, str] = {}
    for token in tokens:
        name = " ".join((options.display_names.get(token) or token).split())
        item = out[token] = NewParty(token, name)
        keys = {canonical_provisional_entity_name_key(v) for v in (token, name)}

        def skip(reason: str, detail: str, target: int | None = None, item: NewParty = item) -> None:
            item.skip_reason, item.detail = reason, detail
            item.existing = living.get(target) if target is not None else None

        matches = list(dict.fromkeys(i for k in sorted(keys) if k for i in by_key.get(k, [])))
        if "" in keys or len(token) > NAME_MAX or len(name) > NAME_MAX:
            skip("invalid_name", f"This is not a valid {kind.noun} name.")
        elif entity == "customer" and is_non_entity_customer_provisional_token(raw_token=token, display_name=name):
            skip("invalid_name", "This is a note or a placeholder, not a customer name.")
        elif (
            entity == "distributor"
            and {_norm_key(token), _norm_key(name)} & DISTRIBUTOR_PROVISIONAL_SUSPICIOUS
            and not options.allow_placeholder
        ):
            skip(
                "suspicious_token_requires_confirm",
                "This looks like a placeholder, not a distributor. To create it anyway, go back and tick "
                "the box for placeholder-like tokens.",
            )
        elif token in approved:
            target = redirect.get(approved[token], approved[token])
            known = living.get(target)
            skip(
                "already_exists",
                f"This name is already approved for {known['name']}." if known
                else f"This name already has an approved {kind.noun}.",
                target,
            )
        elif len(matches) > 1:
            skip("already_exists", f"Several {kind.noun}s have this name. Choose one with Map to existing.")
        elif matches:
            known = living.get(matches[0])
            skip(
                "already_exists",
                f"{known['name']} already exists." if known else f"A {kind.noun} with this name already exists.",
                matches[0],
            )
        elif clash := next((in_batch[k] for k in sorted(keys) if k in in_batch), None):
            skip(
                "same_name_in_batch",
                f"This is the same name as {clash}, which is also in this batch. Map this one to it afterwards.",
            )
        elif options.code and len(tokens) > 1:
            skip("code_for_one", "A code of your own can be given to one distributor at a time.")
        elif code_taken:
            skip("code_taken", "This distributor code already exists. Leave it empty for a new one.")
        else:
            in_batch.update(dict.fromkeys(keys, token))
            near = similar.get(normalize_customer_name_for_similarity(name).replace(" ", ""))
            item.detail = f"Check first: this is very close to {near[0]}." if near else None
    return out


# --------------------------------------------------------------------------- creating


def create_party(
    db: Session, job: ImportJob, entity: str, item: NewParty, options: NewPartyOptions, source: int
) -> tuple[int, int]:
    """The new record and the approved name for it: ``(record id, alias id)``. Both or neither."""
    with db.begin_nested():
        made = f"{'CPOR payment' if job.template_slug == 'cpor_payment_evidence' else 'CPOR historical'} import job {job.id}"
        if entity == "customer":
            row: Any = insert_provisional_customer(
                db,
                name=item.name,
                notes=f"{made}. {options.notes}" if options.notes else made,
                tenant_id=job.tenant_id,
                tier=options.partner_tier,
                region_id=options.region_id,
                channel_id=options.channel_id,
                preferred_distributor_id=options.preferred_distributor_id,
            )
        else:
            row = DimDistributor(
                tenant_id=job.tenant_id,
                code=(options.code or _allocate_tmp_distributor_code(db))[:32],
                name=item.name,
            )
            db.add(row)
            db.flush()
        if entity == "distributor" and _norm_key(item.token) in DISTRIBUTOR_PROVISIONAL_SUSPICIOUS:
            return int(row.id), 0  # Created on purpose, but a placeholder is never remembered.
        return int(row.id), REMEMBER[entity](db, job, item.token, int(row.id), source=source)

"""Explicit steward creation only. Reserve the alias and map in the caller's transaction."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer
from app.models.ingestion import ImportJob, ImportTemplate, SourceDefinition
from app.services.cpor.historical_import.resolve import map_staging_tokens
from app.services.imports.dsi_customer_alias_scope import (
    customer_alias_scope_key,
    insert_approved_customer_alias_on_conflict_do_nothing,
    load_approved_customer_aliases_for_scopes,
)
from app.services.imports.dsi_steward_candidate_ops import StewardOpError
from app.services.imports.provisional_customer import insert_provisional_customer
from app.services.imports.provisional_entity_identity import (
    customer_source_token_alias_key,
    is_non_entity_customer_provisional_token,
)
from app.services.steward_audit import record_steward_audit_sync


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


def create_for_tokens(db: Session, job: ImportJob, tokens: list[str], user: dict) -> dict[str, int]:
    """One unverified customer per explicitly confirmed open name, never merge by similarity."""
    if job.stage not in ("validated", "loaded") or job.status == "running":
        raise StewardOpError("Refresh the job and wait for validation to finish.", status_code=409)
    source = _historical_source(db, job)
    names: dict[str, str] = {}
    for raw in tokens:
        token = raw.strip()
        key = customer_source_token_alias_key(token)
        if not key or len(token) > 256 or is_non_entity_customer_provisional_token(raw_token=token):
            raise StewardOpError("Select valid customer names only.", status_code=400)
        if key in names:
            raise StewardOpError(
                "Duplicate customer names. Map these together instead.", status_code=409
            )
        names[key] = token

    # Include verified and merged records. An existing name must go through explicit mapping.
    existing = db.execute(
        select(DimCustomer.name, DimCustomer.code).where(DimCustomer.tenant_id == job.tenant_id)
    )
    if any(customer_source_token_alias_key(v) in names for pair in existing for v in pair):
        raise StewardOpError(
            "An existing customer matches a selected name. Map it instead.", status_code=409
        )
    scopes = {customer_alias_scope_key(key, source, None) for key in names}
    if load_approved_customer_aliases_for_scopes(db, scopes, tenant_id=job.tenant_id):
        raise StewardOpError(
            "An approved alias exists. Refresh and review the mapping.", status_code=409
        )

    updated = 0
    for token in sorted(names.values(), key=customer_source_token_alias_key):
        customer = insert_provisional_customer(
            db,
            name=token,
            notes=f"CPOR historical import job {job.id}",
            tenant_id=job.tenant_id,
        )
        alias = approve_source_name(db, job, token, customer.id, source=source)
        count = map_staging_tokens(
            db, job_id=job.id, entity="customer", tokens=[token], dim_id=customer.id
        )
        if not count:
            raise StewardOpError(
                "Selection changed. Refresh the unresolved customers.", status_code=409
            )
        record_steward_audit_sync(
            user,
            db=db,
            action="create_provisional_customer",
            importer="cpor",
            entity_type="customer",
            entity_token=token,
            import_job_id=job.id,
            target_dim="customer",
            target_id=customer.id,
            payload={"updated": count, "alias_id": alias},
        )
        updated += count
    return {"created": len(names), "updated": updated}

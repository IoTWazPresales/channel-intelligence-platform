"""Customer identity for variable-customer sell-through feeds."""

from __future__ import annotations

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer
from app.models.import_distributor_si import CustomerSourceTokenAlias
from app.models.ingestion import ImportJob

CST_CUSTOMER_ENTITY = "cst_customer_token"


def customer_token(raw) -> str:
    return " ".join(str(raw or "").split()).casefold()


def scoped_key(raw_customer, key: str) -> str:
    """Keep the source customer scope stable while the customer is being stewarded."""
    digest = hashlib.sha256(customer_token(raw_customer).encode()).hexdigest()
    return f"{digest}:{key}"


VARIABLE_FEED_CODE_PREFIX = "cst_group_"


def cst_feed_clause():
    """Where-clause for sell-through feeds: a fixed-customer feed, or one whose files carry the customer."""
    from app.models.ingestion import SourceDefinition

    return SourceDefinition.cst_fixed_customer_id.is_not(None) | SourceDefinition.code.startswith(
        VARIABLE_FEED_CODE_PREFIX, autoescape=True
    )


def shares_article_numbers(job) -> bool:
    """D4: the job's feed opted in to article numbers shared across its customers."""
    return bool(getattr(getattr(job, "source", None), "cst_shared_article_numbers", False))


def feed_aliases(job):
    return select(CustomerSourceTokenAlias).where(
        CustomerSourceTokenAlias.tenant_id == job.tenant_id,
        CustomerSourceTokenAlias.source_definition_id == job.source_id,
        CustomerSourceTokenAlias.distributor_id.is_(None),
    )


def approved_customer_ids(db: Session, job: ImportJob) -> dict[str, int]:
    from app.services.imports.cst_layouts import upload_customer_query

    eligible = set(db.scalars(upload_customer_query(job.tenant_id).with_only_columns(DimCustomer.id)))
    return {
        alias.normalized_token: alias.customer_id
        for alias in db.scalars(feed_aliases(job).where(CustomerSourceTokenAlias.status == "approved"))
        if alias.customer_id in eligible
    }


def remember_customer(db: Session, job: ImportJob, candidate, customer_id: int) -> None:
    # Serialize edits even when this is the first alias for the source token.
    from app.models.ingestion import SourceDefinition

    db.execute(select(SourceDefinition.id).where(SourceDefinition.id == job.source_id).with_for_update())
    alias = db.scalar(feed_aliases(job).where(CustomerSourceTokenAlias.normalized_token == candidate.normalized_key))
    if alias is None:
        alias = CustomerSourceTokenAlias(
            tenant_id=job.tenant_id, source_definition_id=job.source_id,
            normalized_token=candidate.normalized_key,
            raw_token=(candidate.sample_raw_values or [candidate.normalized_key])[0],
        )
        db.add(alias)
    alias.status = "approved"
    alias.customer_id = customer_id
    alias.created_from_import_job_id = job.id
    alias.import_entity_mapping_candidate_id = candidate.id

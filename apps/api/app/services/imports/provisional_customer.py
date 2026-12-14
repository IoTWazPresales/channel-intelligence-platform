"""Shared unverified customer insert. Callers own identity checks, alias scope and commit."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer
from app.services.imports.dsi_steward_candidate_ops import StewardOpError


def _generate_tmp_customer_code_sync(session: Session) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    for _ in range(8):
        code_candidate = f"TMP-CUST-{stamp}-{secrets.token_hex(2).upper()}"
        exists = session.scalar(select(DimCustomer.id).where(DimCustomer.code == code_candidate))
        if exists is None:
            return code_candidate
    raise StewardOpError(
        "Unable to generate a temporary customer code; retry.",
        status_code=503,
    )


def insert_provisional_customer(
    session: Session,
    *,
    name: str,
    notes: str,
    tenant_id: str | None = None,
    tier: str = "unmanaged",
    region_id: int | None = None,
    channel_id: int | None = None,
    preferred_distributor_id: int | None = None,
) -> DimCustomer:
    row = DimCustomer(
        code=_generate_tmp_customer_code_sync(session),
        name=name.strip()[:256],
        customer_status="unverified",
        partner_tier=tier,
        notes_summary=notes[:512],
        region_id=region_id,
        channel_id=channel_id,
        preferred_distributor_id=preferred_distributor_id,
    )
    if tenant_id is not None:
        row.tenant_id = tenant_id
    session.add(row)
    session.flush()
    return row

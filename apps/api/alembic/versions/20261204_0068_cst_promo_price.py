"""Customer sell-through: promo price, realised unit price and on-promo (nullable, additive).

Revision ID: 20261204_0068
Revises: 20261127_0067
Create Date: 2026-12-04

Adds to ``fact_customer_sellthrough`` and ``import_customer_sellthrough_staging_line``:

- ``unit_promo_price``   NUMERIC(18,4) NULL - the promo price the file gave
- ``realised_unit_price`` NUMERIC(18,4) NULL - revenue / units when the file gave both
- ``on_promo``           BOOLEAN NULL       - NULL when the data cannot tell

All money stays on the row's ``vat_basis``; ``unit_sell_price`` is the regular selling price.
No defaults, no backfill, no index: existing rows keep NULL until they are rebuilt. Each column
is added only when missing, so a re-run is a no-op. Needs the table owner; on ``cip`` run with
DATABASE_URL_SYNC_MIGRATE set to the owner connection, only with Warren's approval.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "20261204_0068"
down_revision: str | Sequence[str] | None = "20261127_0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("fact_customer_sellthrough", "import_customer_sellthrough_staging_line")
_COLUMNS = (
    ("unit_promo_price", "NUMERIC(18, 4)"),
    ("realised_unit_price", "NUMERIC(18, 4)"),
    ("on_promo", "BOOLEAN"),
)


def upgrade() -> None:
    for table in _TABLES:
        for column, sql_type in _COLUMNS:
            op.execute(f"ALTER TABLE public.{table} ADD COLUMN IF NOT EXISTS {column} {sql_type} NULL")


def downgrade() -> None:
    for table in _TABLES:
        for column, _sql_type in _COLUMNS:
            op.execute(f"ALTER TABLE public.{table} DROP COLUMN IF EXISTS {column}")

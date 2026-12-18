"""Scope competitor brands and products to a tenant, and give mappings and prices a natural key.

Revision ID: 20261218_0070
Revises: 20261209_0069
Create Date: 2026-12-18

Existing rows, if any, receive tenant_id ``default``. That is the same backfill as the
other commercial dimensions. ``currency`` stays null: a missing currency is not guessed.
``page_url`` stays null.

The brand name is unique per tenant. The previous unique was the name alone, which would
stop a second tenant inserting a brand the first tenant already has.

A price with no channel is the same observation as another price with no channel for the
same competitor product and time (``NULLS NOT DISTINCT``). Duplicate mapping pairs and
duplicate price observations fail the upgrade instead of being deleted.

Row security is not enabled here. No reader sets a competitor tenant setting, so a forced
policy would hide every row from the application. Query filters are a later unit.

Downgrade drops tenant_id, page_url, and currency. Restoring the old unique name fails
once two tenants share a brand name. That is the intended loud failure.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "20261218_0070"
down_revision: str | Sequence[str] | None = "20261209_0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _add_constraint(table: str, name: str, body: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
            ALTER TABLE {table} ADD CONSTRAINT {name} {body};
          END IF;
        END $$;
        """
    )


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE dim_competitor_brand
          ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'default';
        CREATE INDEX IF NOT EXISTS ix_dim_competitor_brand_tenant_id
          ON dim_competitor_brand (tenant_id);
        ALTER TABLE dim_competitor_brand DROP CONSTRAINT IF EXISTS uq_dim_competitor_brand_name;

        ALTER TABLE dim_competitor_product
          ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'default',
          ADD COLUMN IF NOT EXISTS page_url text;
        CREATE INDEX IF NOT EXISTS ix_dim_competitor_product_tenant_id
          ON dim_competitor_product (tenant_id);

        ALTER TABLE fact_competitor_price
          ADD COLUMN IF NOT EXISTS currency varchar(3);
        """
    )
    _add_constraint(
        "dim_competitor_brand",
        "uq_dim_competitor_brand_tenant_name",
        "UNIQUE (tenant_id, name)",
    )
    _add_constraint(
        "fact_competitor_mapping",
        "uq_fact_competitor_mapping_product_competitor",
        "UNIQUE (product_id, competitor_product_id)",
    )
    _add_constraint(
        "fact_competitor_price",
        "uq_fact_competitor_price_observation",
        "UNIQUE NULLS NOT DISTINCT (competitor_product_id, channel, observed_at)",
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE fact_competitor_price
          DROP CONSTRAINT IF EXISTS uq_fact_competitor_price_observation;
        ALTER TABLE fact_competitor_price DROP COLUMN IF EXISTS currency;

        ALTER TABLE fact_competitor_mapping
          DROP CONSTRAINT IF EXISTS uq_fact_competitor_mapping_product_competitor;

        DROP INDEX IF EXISTS ix_dim_competitor_product_tenant_id;
        ALTER TABLE dim_competitor_product
          DROP COLUMN IF EXISTS page_url,
          DROP COLUMN IF EXISTS tenant_id;

        ALTER TABLE dim_competitor_brand
          DROP CONSTRAINT IF EXISTS uq_dim_competitor_brand_tenant_name;
        DROP INDEX IF EXISTS ix_dim_competitor_brand_tenant_id;
        ALTER TABLE dim_competitor_brand DROP COLUMN IF EXISTS tenant_id;
        """
    )
    _add_constraint(
        "dim_competitor_brand",
        "uq_dim_competitor_brand_name",
        "UNIQUE (name)",
    )

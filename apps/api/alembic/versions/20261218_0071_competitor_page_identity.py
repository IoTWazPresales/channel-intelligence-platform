"""One competitor product per tenant page, and a promo flag on each price.

Revision ID: 20261218_0071
Revises: 20261218_0070
Create Date: 2026-12-18

``page_url`` is null on products that were stored before a page address existed.
The unique key ignores those rows. Two products with the same tenant and the
same page address fail this upgrade instead of being deleted.

``on_promo`` stays null on prices already stored. A later write sets it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "20261218_0071"
down_revision: str | Sequence[str] | None = "20261218_0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE fact_competitor_price
          ADD COLUMN IF NOT EXISTS on_promo boolean;
        CREATE UNIQUE INDEX IF NOT EXISTS uq_dim_competitor_product_tenant_page
          ON dim_competitor_product (tenant_id, page_url)
          WHERE page_url IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS uq_dim_competitor_product_tenant_page;
        ALTER TABLE fact_competitor_price DROP COLUMN IF EXISTS on_promo;
        """
    )

"""Cost and reserve values per product and quarter, with an optional set for one customer.

Revision ID: 20261229_0073
Revises: 20261228_0072
Create Date: 2026-12-29

``commercial_sku_assumption`` held one row per product, so a new quarter's cost and reserve replaced
the last one and changed past quarters.

``period_label``   The quarter, always written ``2026Q3``. Empty on every stored row: those stay
                   "no quarter" and are the last thing a reader falls back to.
``customer_id``    Only this customer, in this quarter. Empty means the whole quarter.
``saved_by``       Who saved the row, and ``source_file`` which file it came from. ``created_at`` is when.
``superseded_*``   When a newer version replaced the row, and by whom. The old row and its values stay.

One current row per product, quarter and customer. Every value may be empty: empty is unknown. A
cost, landed cost or exchange rate always has its currency.

No stored value changes. The downgrade refuses while any row needs these columns: the older schema
could not hold it, or would read an old version as the current one.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "20261229_0073"
down_revision: str | Sequence[str] | None = "20261228_0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VALUES = (
    "controlled_cost_amount",
    "controlled_cost_currency_code",
    "vat_rate_pct",
    "fx_plan_currency_per_cost_currency",
    "reserve_total_pct",
    "promo_reserve_split_pct",
)


def upgrade() -> None:
    nullable = ",\n          ".join(f"ALTER COLUMN {c} DROP NOT NULL" for c in _VALUES)
    op.execute(
        f"""
        ALTER TABLE commercial_sku_assumption
          ADD COLUMN period_label varchar(6),
          ADD COLUMN customer_id integer,
          ADD COLUMN saved_by varchar(256),
          ADD COLUMN source_file varchar(512),
          ADD COLUMN superseded_at timestamptz,
          ADD COLUMN superseded_by varchar(256),
          {nullable},
          DROP CONSTRAINT uq_commercial_sku_assumption_product_id,
          ADD CONSTRAINT fk_commercial_sku_assumption_customer_id_dim_customer
            FOREIGN KEY (customer_id) REFERENCES dim_customer (id),
          ADD CONSTRAINT ck_commercial_sku_assumption_period_label
            CHECK (period_label ~ '^[0-9]{{4}}Q[1-4]$'),
          ADD CONSTRAINT ck_commercial_sku_assumption_customer_has_quarter
            CHECK (customer_id IS NULL OR period_label IS NOT NULL),
          ADD CONSTRAINT ck_commercial_sku_assumption_currency
            CHECK (controlled_cost_currency_code IS NOT NULL
                   OR num_nonnulls(controlled_cost_amount, landed_cost_amount,
                                   fx_plan_currency_per_cost_currency) = 0);
        CREATE UNIQUE INDEX uq_commercial_sku_assumption_current
          ON commercial_sku_assumption (product_id, period_label, customer_id) NULLS NOT DISTINCT
          WHERE superseded_at IS NULL;
        CREATE INDEX ix_commercial_sku_assumption_period_label
          ON commercial_sku_assumption (period_label);
        CREATE INDEX ix_commercial_sku_assumption_customer_id
          ON commercial_sku_assumption (customer_id) WHERE customer_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    empty = " OR ".join(f"{c} IS NULL" for c in _VALUES)
    not_null = ",\n          ".join(f"ALTER COLUMN {c} SET NOT NULL" for c in _VALUES)
    op.execute(
        f"""
        DO $$
        DECLARE n_dated integer; n_old integer; n_empty integer;
        BEGIN
          SELECT count(*) FILTER (WHERE period_label IS NOT NULL),
                 count(*) FILTER (WHERE superseded_at IS NOT NULL),
                 count(*) FILTER (WHERE {empty})
            INTO n_dated, n_old, n_empty FROM commercial_sku_assumption;
          IF n_dated + n_old + n_empty > 0 THEN
            RAISE EXCEPTION 'downgrade refused: % rows of a quarter, % older versions and % rows with an empty value need these columns',
              n_dated, n_old, n_empty;
          END IF;
        END $$;

        DROP INDEX uq_commercial_sku_assumption_current;
        ALTER TABLE commercial_sku_assumption
          DROP CONSTRAINT ck_commercial_sku_assumption_period_label,
          DROP CONSTRAINT ck_commercial_sku_assumption_customer_has_quarter,
          DROP CONSTRAINT ck_commercial_sku_assumption_currency,
          DROP COLUMN period_label,
          DROP COLUMN customer_id,
          DROP COLUMN saved_by,
          DROP COLUMN source_file,
          DROP COLUMN superseded_at,
          DROP COLUMN superseded_by,
          {not_null},
          ADD CONSTRAINT uq_commercial_sku_assumption_product_id UNIQUE (product_id);
        """
    )

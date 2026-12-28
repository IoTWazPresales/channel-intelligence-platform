"""A case line holds its own customer, rows that differ can each be a line, and a line can be voided.

Revision ID: 20261228_0072
Revises: 20261218_0071
Create Date: 2026-12-28

``customer_id``  The customer of this line. Every stored line gets its case's customer, so no figure
                 changes. A row inserted without one takes the case's (trigger), so older code and
                 single-customer cases need no change.
``split_no``     0 on every line made in CIP and on every stored line. The historical import numbers
                 the lines that share product, distributor, POD quarter and start date but differ in
                 another figure (or in customer). It is part of the unique key, so CIP still refuses
                 a duplicate line.
``voided_*``     Who took the line out, when and why. The row and its figures stay. A voided line does
                 not count and does not hold its place in the unique key.

The downgrade refuses while any row needs these columns: the older schema would count a voided line
again, or could not hold the row at all.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "20261228_0072"
down_revision: str | Sequence[str] | None = "20261218_0071"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cpor_case_line
          ADD COLUMN customer_id integer,
          ADD COLUMN split_no integer NOT NULL DEFAULT 0,
          ADD COLUMN voided_at timestamptz,
          ADD COLUMN voided_by varchar(128),
          ADD COLUMN void_reason text;

        UPDATE cpor_case_line l SET customer_id = c.customer_id
          FROM cpor_case c WHERE c.id = l.case_id;

        CREATE FUNCTION cpor_case_line_default_customer() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          SELECT c.customer_id INTO NEW.customer_id FROM cpor_case c WHERE c.id = NEW.case_id;
          RETURN NEW;
        END $$;
        CREATE TRIGGER trg_cpor_case_line_default_customer
          BEFORE INSERT ON cpor_case_line FOR EACH ROW
          WHEN (NEW.customer_id IS NULL)
          EXECUTE FUNCTION cpor_case_line_default_customer();
        """
    )
    # Its own statement: the update above leaves the table with pending trigger events otherwise.
    op.execute(
        """
        ALTER TABLE cpor_case_line
          ALTER COLUMN customer_id SET NOT NULL,
          ADD CONSTRAINT fk_cpor_case_line_customer_id_dim_customer
            FOREIGN KEY (customer_id) REFERENCES dim_customer (id),
          ADD CONSTRAINT ck_cpor_case_line_void_record
            CHECK (voided_at IS NULL OR (voided_by IS NOT NULL AND void_reason IS NOT NULL)),
          DROP CONSTRAINT uq_cpor_case_line_grain;
        CREATE INDEX ix_cpor_case_line_customer_id ON cpor_case_line (customer_id);
        CREATE UNIQUE INDEX uq_cpor_case_line_grain
          ON cpor_case_line (case_id, product_id, distributor_id, pod_quarter, window_start, split_no)
          WHERE voided_at IS NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE n_void integer; n_split integer; n_customer integer;
        BEGIN
          SELECT count(*) FILTER (WHERE l.voided_at IS NOT NULL),
                 count(*) FILTER (WHERE l.split_no <> 0),
                 count(*) FILTER (WHERE l.customer_id <> c.customer_id)
            INTO n_void, n_split, n_customer
            FROM cpor_case_line l JOIN cpor_case c ON c.id = l.case_id;
          IF n_void + n_split + n_customer > 0 THEN
            RAISE EXCEPTION 'downgrade refused: % voided, % split and % other-customer case lines need these columns',
              n_void, n_split, n_customer;
          END IF;
        END $$;

        DROP INDEX uq_cpor_case_line_grain;
        DROP TRIGGER trg_cpor_case_line_default_customer ON cpor_case_line;
        DROP FUNCTION cpor_case_line_default_customer();
        ALTER TABLE cpor_case_line
          DROP COLUMN customer_id,
          DROP COLUMN split_no,
          DROP COLUMN voided_at,
          DROP COLUMN voided_by,
          DROP COLUMN void_reason,
          ADD CONSTRAINT uq_cpor_case_line_grain
            UNIQUE (case_id, product_id, distributor_id, pod_quarter, window_start);
        """
    )

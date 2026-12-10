"""Transfer CST layouts to fixed and variable customer feeds (D-067)."""

from alembic import op

revision = "20261209_0069"
down_revision = "20261204_0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE source_definition
            ADD COLUMN cst_fixed_customer_id integer REFERENCES dim_customer(id),
            ADD COLUMN cst_shared_article_numbers boolean NOT NULL DEFAULT false;
        CREATE UNIQUE INDEX uq_cst_fixed_feed ON source_definition (cst_fixed_customer_id)
            WHERE cst_fixed_customer_id IS NOT NULL;
        ALTER TABLE customer_sellthrough_layout
            ADD COLUMN source_id integer REFERENCES source_definition(id);
        INSERT INTO source_definition
            (tenant_id, import_template_id, code, name, source_kind, is_active, is_hidden, cst_fixed_customer_id)
        SELECT c.tenant_id, t.id, 'cst_fixed_' || c.id, c.name, 'file', true, false, c.id
        FROM dim_customer c CROSS JOIN import_template t
        WHERE t.slug = 'customer_sell_through'
          AND EXISTS (SELECT FROM customer_sellthrough_layout l WHERE l.customer_id = c.id);
        UPDATE customer_sellthrough_layout l SET source_id = s.id
        FROM source_definition s WHERE s.cst_fixed_customer_id = l.customer_id;
        ALTER TABLE customer_sellthrough_layout
            ALTER COLUMN source_id SET NOT NULL, DROP COLUMN customer_id,
            ADD CONSTRAINT uq_cst_layout_feed_signature UNIQUE (source_id, header_signature);
    """)
    # Legacy mappings stored only mapped header names. Keep their complete original
    # signature for exact matching, and recover full headers from intake when available.
    op.execute("""
        INSERT INTO customer_sellthrough_layout
            (source_id, name, header_signature, headers, field_mapping, report_structure_type, origin)
        SELECT s.id, left(s.name, 230) || ' ' || m.key, m.key,
               COALESCE(intake.state->'columns', (SELECT jsonb_agg(k ORDER BY k)
                   FROM jsonb_object_keys(m.value) AS k), '[]'::jsonb),
               m.value || CASE WHEN customer_col.name IS NULL THEN '{}'::jsonb
                       ELSE jsonb_build_object(customer_col.name, 'raw_customer_token') END,
               'flat', 'group_memory'
        FROM source_definition s
        CROSS JOIN LATERAL jsonb_each(s.column_mapping_memory->'cst_group_layouts') m
        LEFT JOIN LATERAL (
            SELECT j.staged_metadata->'cst_group_intake' AS state
            FROM import_job j
            WHERE j.tenant_id = s.tenant_id AND j.template_slug = 'customer_sell_through'
              AND lower(trim(j.staged_metadata->'cst_group_intake'->>'feed_name')) = lower(trim(s.name))
              AND j.staged_metadata->'cst_group_intake'->'columns' IS NOT NULL
              AND j.staged_metadata->'cst_group_intake'->>'customer_column' IS NOT NULL
              AND j.staged_metadata->'cst_group_intake'->>'staged_key' IS NOT NULL
              AND NOT EXISTS (
                 SELECT FROM jsonb_object_keys(m.value) k WHERE NOT EXISTS (
                   SELECT FROM jsonb_array_elements_text(j.staged_metadata->'cst_group_intake'->'columns') h
                   WHERE lower(trim(h)) = k))
            ORDER BY j.id DESC LIMIT 1
        ) intake ON true
        CROSS JOIN LATERAL (SELECT coalesce(intake.state->>'customer_column',
                             s.column_mapping_memory->'cst_group_intake'->>'customer_column') AS name) customer_col;
        UPDATE source_definition SET column_mapping_memory = column_mapping_memory - 'cst_group_layouts'
        WHERE column_mapping_memory ? 'cst_group_layouts';
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE customer_sellthrough_layout ADD COLUMN customer_id integer REFERENCES dim_customer(id);
        UPDATE customer_sellthrough_layout l SET customer_id = s.cst_fixed_customer_id
        FROM source_definition s WHERE s.id = l.source_id;
        UPDATE source_definition s SET column_mapping_memory = coalesce(s.column_mapping_memory, '{}') ||
            jsonb_build_object('cst_group_layouts', g.layouts)
        FROM (SELECT source_id, jsonb_object_agg(header_signature,
                coalesce((SELECT jsonb_object_agg(lower(trim(key)), value) FROM jsonb_each_text(l.field_mapping)
                          WHERE value <> 'raw_customer_token'), '{}'::jsonb)) AS layouts
              FROM customer_sellthrough_layout l WHERE customer_id IS NULL GROUP BY source_id) g
        WHERE s.id = g.source_id;
        DELETE FROM customer_sellthrough_layout WHERE customer_id IS NULL;
        ALTER TABLE customer_sellthrough_layout ALTER COLUMN customer_id SET NOT NULL,
            DROP COLUMN source_id,
            ADD CONSTRAINT uq_cst_layout_customer_signature UNIQUE (customer_id, header_signature);
        CREATE INDEX ix_customer_sellthrough_layout_customer_id ON customer_sellthrough_layout(customer_id);
        DELETE FROM source_definition s WHERE s.cst_fixed_customer_id IS NOT NULL
          AND NOT EXISTS (SELECT FROM import_job j WHERE j.source_id = s.id);
        ALTER TABLE source_definition DROP COLUMN cst_fixed_customer_id, DROP COLUMN cst_shared_article_numbers;
    """)

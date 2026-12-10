"""CST feed layouts. The feed (``source_definition``) is the single owner of a layout (D-067, D3).

A customer-based upload uses the customer's fixed feed (``source_definition.cst_fixed_customer_id``);
a group report uses a feed whose files carry a customer column. A customer is never an owner here:
to find a customer's layouts, go through its fixed feed (``cst_layouts.customer_feed_layouts``).
"""

from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.models.ingestion import SourceDefinition


class CustomerSellthroughLayout(Base, TimestampMixin):
    __tablename__ = "customer_sellthrough_layout"
    __table_args__ = (
        UniqueConstraint("source_id", "header_signature", name="uq_cst_layout_feed_signature"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("source_definition.id"), nullable=False)
    source: Mapped[SourceDefinition] = relationship(SourceDefinition, foreign_keys=[source_id], lazy="joined")
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    # Fingerprint of the normalised header set the layout was saved from (see cst_layouts.layout_signature).
    header_signature: Mapped[str] = mapped_column(String(64), nullable=False)
    headers: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # File header -> standard sell-through column (customer_sell_through_flat.CANONICAL_FIELDS).
    field_mapping: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # How the file is laid out (flat / pivoted / mtd_delta ...); a new layout is flat.
    report_structure_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # upload = saved from the mapping step; migrated_source = carried over from a former source.
    origin: Mapped[str] = mapped_column(String(32), nullable=False, default="upload")
    origin_source_id: Mapped[int | None] = mapped_column(ForeignKey("source_definition.id"), nullable=True)
    origin_import_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_job.id", ondelete="SET NULL"), nullable=True
    )
    # Soft remove: a hidden layout is not matched or listed; nothing is deleted.
    is_hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")

    @property
    def fixed_customer_id(self) -> int | None:
        """The customer of the owning feed when that feed has a fixed customer (display only)."""
        return self.source.cst_fixed_customer_id if self.source is not None else None

"""Customer sell-through fact rows (retailer POS / chain reports)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, SmallInteger, String, Text, case, func, or_, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class FactCustomerSellthrough(Base, TimestampMixin):
    """Sell-through at chain or store grain for a product and period start."""

    __tablename__ = "fact_customer_sellthrough"
    __table_args__ = (
        Index("ix_fact_customer_sellthrough_customer_period", "customer_id", "period_start_date"),
        Index("ix_fact_customer_sellthrough_product_period", "product_id", "period_start_date"),
        Index(
            "ix_fact_customer_sellthrough_location_product_period",
            "customer_location_id",
            "product_id",
            "period_start_date",
            postgresql_where="customer_location_id IS NOT NULL",
        ),
        Index("ix_fact_customer_sellthrough_import_job", "import_job_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False, default="default", server_default="default", index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("dim_customer.id"), nullable=False)
    customer_location_id: Mapped[int | None] = mapped_column(
        ForeignKey("customer_location.id"), nullable=True
    )
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    period_start_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_type: Mapped[str] = mapped_column(String(8), nullable=False)
    units_sold: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    raw_mtd_units: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    is_mtd_estimate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    unit_sell_price: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    unit_cost: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    unit_mac: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    reported_soh: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    # N-0110: day / week / month as the file states it. A week keeps its number and year;
    # week_start_date is set only when the customer's week calendar is known.
    period_grain: Mapped[str | None] = mapped_column(String(8), nullable=True)
    period_week: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    period_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    week_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Stored apart from on-hand: never added into it.
    in_transit_units: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    on_order_units: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    site_label: Mapped[str | None] = mapped_column(String(256), nullable=True)
    vat_basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Promo (Warren 2026-12-04), all on the row's ``vat_basis``. ``unit_sell_price`` is the regular
    # selling price; ``unit_promo_price`` the promo price the file gave; ``realised_unit_price`` is
    # revenue / units when the file gave both; ``on_promo`` is NULL when the data cannot tell.
    unit_promo_price: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    realised_unit_price: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    on_promo: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    import_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_job.id", ondelete="SET NULL"), nullable=True
    )
    raw_source_row: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # N-0111: the load that set each figure ({"units_sold": job, "reported_soh": job, ...}).
    # Empty on rows stored before N-0111: every figure the row holds came from import_job_id.
    figure_import_jobs: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


def sold_unit_price():
    """The price a row sold at: the realised unit price (revenue / units) when the file gave it, else
    the reported selling price. For readers that value or average what was sold; a reader that needs
    the regular shelf price (SRP) reads ``unit_sell_price`` itself. On the row's ``vat_basis``."""
    return func.coalesce(FactCustomerSellthrough.realised_unit_price, FactCustomerSellthrough.unit_sell_price)


def reported_units(fact):
    """SQL: the row's units, or NULL when no load reported units for it.

    ``units_sold`` is NOT NULL, so a row with stock only stores 0. The per-figure provenance says
    whether a load set the units; a row without provenance came from one full load.
    """
    figures = func.coalesce(fact.figure_import_jobs, text("'{}'::jsonb"))
    return case((or_(figures == text("'{}'::jsonb"), figures.has_key("units_sold")), fact.units_sold), else_=None)

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class CommercialPlan(Base, TimestampMixin):
    __tablename__ = "commercial_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    environment: Mapped[str | None] = mapped_column(String(64), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    currency_code: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class CommercialCustomerTerm(Base, TimestampMixin):
    __tablename__ = "commercial_customer_term"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("dim_customer.id"), nullable=False, unique=True)
    customer_margin_pct: Mapped[float] = mapped_column(Numeric(8, 4), nullable=False)
    customer_rebate_pct: Mapped[float] = mapped_column(Numeric(8, 4), nullable=False)
    target_cover_weeks: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)


class CommercialDistributorTerm(Base, TimestampMixin):
    __tablename__ = "commercial_distributor_term"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("dim_distributor.id"), nullable=False, unique=True)
    distributor_margin_pct: Mapped[float] = mapped_column(Numeric(8, 4), nullable=False)


class CommercialSkuAssumption(Base, TimestampMixin):
    """Cost and reserve values of a product in a quarter, optionally for one customer.

    Read them only through ``services/commercial_planner/quarter_values.py``. An empty value is
    unknown: there are no defaults. A saved version is never changed; a newer one supersedes it.
    """

    __tablename__ = "commercial_sku_assumption"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    # ``2026Q3``. Null: a row saved before values had a quarter ("no quarter").
    period_label: Mapped[str | None] = mapped_column(String(6), nullable=True, index=True)
    # Null: the whole quarter.
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("dim_customer.id"), nullable=True)
    controlled_cost_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    controlled_cost_currency_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # N-0080: shown beside PM controlled cost, never in the margin. Same currency.
    landed_cost_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    vat_rate_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    fx_plan_currency_per_cost_currency: Mapped[float | None] = mapped_column(Numeric(18, 6), nullable=True)
    reserve_total_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    promo_reserve_split_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    saved_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    source_file: Mapped[str | None] = mapped_column(String(512), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_by: Mapped[str | None] = mapped_column(String(256), nullable=True)


class CommercialPlanLine(Base, TimestampMixin):
    __tablename__ = "commercial_plan_line"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    commercial_plan_id: Mapped[int] = mapped_column(ForeignKey("commercial_plan.id"), nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("dim_customer.id"), nullable=False)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("dim_distributor.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    target_units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    target_srp_local: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    promo_srp_local: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    promo_mix_pct: Mapped[float] = mapped_column(Numeric(8, 4), nullable=False, default=0.50)
    launch_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    promo_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Manual overrides (all optional and explicit)
    override_customer_margin_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    override_customer_rebate_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    override_distributor_margin_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    override_controlled_cost_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    override_controlled_cost_currency_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    override_vat_rate_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    override_fx_plan_currency_per_cost_currency: Mapped[float | None] = mapped_column(Numeric(18, 6), nullable=True)
    override_reserve_total_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    override_promo_reserve_split_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)

    # Persisted deterministic economics outputs (amounts in economics_calc_currency_code)
    economics_calc_currency_code: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    calc_oem_sell_in_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    calc_distributor_net_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    calc_campaign_support_reserve_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    calc_non_campaign_reserve_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    calc_internal_gp_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    calc_customer_margin_input_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    calc_distributor_margin_input_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    calc_flags: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    calc_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)

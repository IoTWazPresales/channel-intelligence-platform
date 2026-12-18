from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.models.shipment_water import ShipmentWaterColumns


class FactSalesSellout(Base, TimestampMixin):
    __tablename__ = "fact_sales_sellout"
    __table_args__ = (Index("ix_fact_sales_sellout_source_import_job_id", "source_import_job_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    staging_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_distributor_si_staging_line.id", ondelete="SET NULL"), nullable=True
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False, default="default", server_default="default", index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("dim_customer.id"), nullable=False)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("dim_channel.id"), nullable=True)
    distributor_id: Mapped[int | None] = mapped_column(ForeignKey("dim_distributor.id"), nullable=True)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    invoice_no: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    revenue: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    unit_sellout_price_ex_tax_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    reported_revenue_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    computed_revenue_amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    currency_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    source_import_job_id: Mapped[int | None] = mapped_column(ForeignKey("import_job.id"), nullable=True)


class FactSalesSellin(Base, TimestampMixin):
    __tablename__ = "fact_sales_sellin"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("dim_distributor.id"), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    revenue: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)


class FactReturns(Base, TimestampMixin):
    """Distributor-reported returns/credits (negative sell-out quantities on apply)."""

    __tablename__ = "fact_returns"
    __table_args__ = (Index("ix_fact_returns_import_job_id", "import_job_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    staging_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_distributor_si_staging_line.id", ondelete="SET NULL"), nullable=True
    )
    distributor_id: Mapped[int] = mapped_column(ForeignKey("dim_distributor.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("dim_customer.id"), nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    invoice_no: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    return_quantity: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    unit_price: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    import_job_id: Mapped[int | None] = mapped_column(ForeignKey("import_job.id", ondelete="SET NULL"), nullable=True)


class FactInventoryCustomer(Base, TimestampMixin):
    __tablename__ = "fact_inventory_customer"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False, default="default", server_default="default", index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("dim_customer.id"), nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    on_hand_units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    on_order_units: Mapped[float] = mapped_column(Numeric(18, 4), default=0, nullable=False)


class FactInventoryDistributor(Base, TimestampMixin):
    __tablename__ = "fact_inventory_distributor"
    __table_args__ = (Index("ix_fact_inventory_distributor_source_import_job_id", "source_import_job_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False, default="default", server_default="default", index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("dim_distributor.id"), nullable=False)
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    on_hand_units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    calculated_soh: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    soh_variance: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    reconciliation_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reconciliation_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_import_job_id: Mapped[int | None] = mapped_column(ForeignKey("import_job.id"), nullable=True)


class FactInventoryReconciliation(Base, TimestampMixin):
    """Customer-allocated or open-channel SOH reconciliation rows (post-apply background job)."""

    __tablename__ = "fact_inventory_reconciliation"
    __table_args__ = (
        Index("ix_fact_inventory_reconciliation_dist_period", "distributor_id", "period_end_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_key: Mapped[str] = mapped_column(String(256), nullable=False, unique=True)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("dim_distributor.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("dim_customer.id", ondelete="SET NULL"), nullable=True
    )
    period_end_date: Mapped[date] = mapped_column(Date, nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    allocation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    calculated_units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    reported_units: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    variance_units: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    variance_pct: Mapped[float | None] = mapped_column(Numeric(18, 6), nullable=True)
    reconciliation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    import_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_job.id", ondelete="SET NULL"), nullable=True
    )


class FactInboundShipment(ShipmentWaterColumns, Base, TimestampMixin):
    """Inbound shipment / order truth layer, fed from ``ShipmentEvidenceLine`` on apply."""

    __tablename__ = "fact_inbound_shipment"
    __table_args__ = (
        Index("ix_fact_inbound_shipment_import_job_id", "import_job_id"),
        # One fact per shipped identity (20260630_0061). NULL keys do not collide: see ``fact_upsert_key``.
        # Per tenant since 20261102_0051 (GOV-008 M5): the key carries no tenant.
        UniqueConstraint("tenant_id", "fact_upsert_key", name="uq_fact_inbound_shipment_fact_upsert_key"),
        # As-of weeks-of-cover reads: delivered/open lines per distributor and product by POD date.
        Index("ix_fact_inbound_shipment_woc_asof", "distributor_id", "product_id", "pod_date", "line_state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    tenant_id: Mapped[str] = mapped_column(Text, nullable=False, default="default", server_default="default", index=True)
    import_job_id: Mapped[int | None] = mapped_column(ForeignKey("import_job.id", ondelete="SET NULL"), nullable=True)
    source_key: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    # cip has this NOT NULL (20260630_0060); the model stays nullable because tests and seed_demo build rows
    # without a key. See .eif/audit/ON_THE_WATER_20261029/schema_drift.txt.
    fact_upsert_key: Mapped[str | None] = mapped_column(String(256), nullable=True)
    shipment_evidence_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("shipment_evidence_line.id", ondelete="SET NULL"), nullable=True, index=True
    )

    source_sheet: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    report_type: Mapped[str] = mapped_column(String(64), nullable=False)
    line_state: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_source_row: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    operating_unit: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bill_to_raw: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ship_to_raw: Mapped[str | None] = mapped_column(String(512), nullable=True)

    order_no: Mapped[str | None] = mapped_column(String(128), nullable=True)
    customer_po: Mapped[str | None] = mapped_column(String(128), nullable=True)
    purchase_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchase_order.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_line: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delivery_no: Mapped[str | None] = mapped_column(String(128), nullable=True)
    invoice_line: Mapped[str | None] = mapped_column(String(64), nullable=True)

    item_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sales_model_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    customer_item: Mapped[str | None] = mapped_column(String(256), nullable=True)
    ean_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    upc_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    mpor_item_no: Mapped[str | None] = mapped_column(String(128), nullable=True)

    quantity: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    unit_price: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    amount: Mapped[float | None] = mapped_column(Numeric(18, 4), nullable=True)
    currency_code: Mapped[str | None] = mapped_column(String(8), nullable=True)

    ship_confirm_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    schedule_ship_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    promise_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    exwork_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    erd_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    est_pod_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    pod_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    product_id: Mapped[int | None] = mapped_column(ForeignKey("dim_product.id"), nullable=True, index=True)
    product_resolution_status: Mapped[str] = mapped_column(String(64), nullable=False)
    product_resolution_token: Mapped[str | None] = mapped_column(String(512), nullable=True)
    product_resolution_detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    distributor_id: Mapped[int | None] = mapped_column(ForeignKey("dim_distributor.id"), nullable=True, index=True)
    distributor_resolution_status: Mapped[str] = mapped_column(String(64), nullable=False)
    distributor_resolution_token: Mapped[str | None] = mapped_column(String(512), nullable=True)

    customer_dealer_token: Mapped[str | None] = mapped_column(String(512), nullable=True)
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("dim_customer.id", ondelete="SET NULL"), nullable=True, index=True
    )
    customer_resolution_status: Mapped[str | None] = mapped_column(String(64), nullable=True)

    resolved_customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("dim_customer.id", ondelete="SET NULL"), nullable=True, index=True
    )
    resolved_distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("dim_distributor.id", ondelete="SET NULL"), nullable=True, index=True
    )
    crad_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    eta_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="scheduled", nullable=False)

    # ``line_state`` 'closed_superseded': a newer job wrote this delivery + item under a PO-inclusive key. The row stays;
    # the pointer is the superseding fact's id and, because a reload replaces that row, its stable fact_upsert_key.
    superseded_by_fact_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    superseded_by_key: Mapped[str | None] = mapped_column(String(256), nullable=True)


class FactPricing(Base, TimestampMixin):
    __tablename__ = "fact_pricing"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("dim_customer.id"), nullable=True)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("dim_channel.id"), nullable=True)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    list_price: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    net_price: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)


class FactSupport(Base, TimestampMixin):
    __tablename__ = "fact_support"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    support_amount: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    support_type: Mapped[str] = mapped_column(String(64), nullable=False)


class FactPromotionPlan(Base, TimestampMixin):
    __tablename__ = "fact_promotion_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promotion_id: Mapped[int] = mapped_column(ForeignKey("dim_promotion.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    expected_uplift_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    support_needed: Mapped[str | None] = mapped_column(Text, nullable=True)
    stock_readiness: Mapped[str | None] = mapped_column(String(64), nullable=True)


class FactPromotionPerformance(Base, TimestampMixin):
    __tablename__ = "fact_promotion_performance"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    promotion_id: Mapped[int] = mapped_column(ForeignKey("dim_promotion.id"), nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    lift_actual_pct: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class FactMarketShare(Base, TimestampMixin):
    __tablename__ = "fact_market_share"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(256), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    share_pct: Mapped[float] = mapped_column(Numeric(8, 4), nullable=False)
    panel_source: Mapped[str | None] = mapped_column(String(128), nullable=True)


class FactActivation(Base, TimestampMixin):
    __tablename__ = "fact_activation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("dim_channel.id"), nullable=True)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    activation_score: Mapped[float | None] = mapped_column(Numeric(8, 4), nullable=True)


class FactForecast(Base, TimestampMixin):
    __tablename__ = "fact_forecast"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("dim_customer.id"), nullable=True)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    forecast_units: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    confidence_placeholder: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_override: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class FactBuyPlan(Base, TimestampMixin):
    __tablename__ = "fact_buy_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    distributor_id: Mapped[int | None] = mapped_column(ForeignKey("dim_distributor.id"), nullable=True)
    recommended_qty: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    recommended_window_start: Mapped[date] = mapped_column(Date, nullable=False)
    recommended_window_end: Mapped[date] = mapped_column(Date, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    risk_if_not_ordered: Mapped[str | None] = mapped_column(Text, nullable=True)


class FactCompetitorMapping(Base, TimestampMixin):
    __tablename__ = "fact_competitor_mapping"
    __table_args__ = (
        UniqueConstraint(
            "product_id",
            "competitor_product_id",
            name="uq_fact_competitor_mapping_product_competitor",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    competitor_product_id: Mapped[int] = mapped_column(
        ForeignKey("dim_competitor_product.id"), nullable=False
    )
    score: Mapped[float] = mapped_column(Numeric(8, 4), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    approval_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)


class FactCompetitorPrice(Base, TimestampMixin):
    __tablename__ = "fact_competitor_price"
    __table_args__ = (
        UniqueConstraint(
            "competitor_product_id",
            "channel",
            "observed_at",
            name="uq_fact_competitor_price_observation",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    competitor_product_id: Mapped[int] = mapped_column(
        ForeignKey("dim_competitor_product.id"), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    price: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    # Null on rows stored before the promo flag existed. False is a known single price.
    on_promo: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    channel: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_job_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("import_job.id"), nullable=True)


class FactProductRoadmap(Base, TimestampMixin):
    __tablename__ = "fact_product_roadmap"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("dim_product.id"), nullable=False)
    lifecycle_phase: Mapped[str] = mapped_column(String(64), nullable=False)
    replacement_candidate_id: Mapped[int | None] = mapped_column(
        ForeignKey("dim_product.id"), nullable=True
    )
    launch_target: Mapped[date | None] = mapped_column(Date, nullable=True)
    retire_target: Mapped[date | None] = mapped_column(Date, nullable=True)
    whitespace_flag: Mapped[bool] = mapped_column(default=False, nullable=False)
    overlap_flag: Mapped[bool] = mapped_column(default=False, nullable=False)


class FactBudgetAllocation(Base, TimestampMixin):
    __tablename__ = "fact_budget_allocation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("dim_budget_owner.id"), nullable=False)
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    envelope_type: Mapped[str] = mapped_column(String(64), nullable=False)
    allocated_amount: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)


class FactBudgetCommitment(Base, TimestampMixin):
    __tablename__ = "fact_budget_commitment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("dim_budget_owner.id"), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    committed_amount: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class FactBudgetActual(Base, TimestampMixin):
    __tablename__ = "fact_budget_actual"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("dim_budget_owner.id"), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    actual_amount: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)


class FactBudgetRequest(Base, TimestampMixin):
    __tablename__ = "fact_budget_request"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("dim_budget_owner.id"), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    initiative_type: Mapped[str] = mapped_column(String(64), nullable=False)
    linked_product_id: Mapped[int | None] = mapped_column(ForeignKey("dim_product.id"), nullable=True)
    linked_customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("dim_customer.id"), nullable=True
    )
    # Plain integer. dim_promotion was dropped in 20261011_0032. Existing values stay; nothing joins them.
    linked_promotion_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    linked_roadmap_id: Mapped[int | None] = mapped_column(
        ForeignKey("fact_product_roadmap.id"), nullable=True
    )
    justification_summary: Mapped[str] = mapped_column(Text, nullable=False)
    expected_impact: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_of_not_funding: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    comments: Mapped[str | None] = mapped_column(Text, nullable=True)

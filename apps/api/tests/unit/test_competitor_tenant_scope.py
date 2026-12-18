"""The competitor models declare the tenant scope and natural keys. No database."""

from sqlalchemy import UniqueConstraint

from app.models.dimensions import DimCompetitorBrand, DimCompetitorProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice


def _unique(model: type, name: str) -> UniqueConstraint:
    found = [item for item in model.__table__.constraints if isinstance(item, UniqueConstraint) and item.name == name]
    assert len(found) == 1
    return found[0]


def test_brand_name_is_unique_per_tenant() -> None:
    constraint = _unique(DimCompetitorBrand, "uq_dim_competitor_brand_tenant_name")
    assert [column.name for column in constraint.columns] == ["tenant_id", "name"]
    assert DimCompetitorBrand.__table__.c.name.unique is not True
    assert DimCompetitorBrand.__table__.c.tenant_id.nullable is False


def test_competitor_product_keeps_an_optional_page_url() -> None:
    assert DimCompetitorProduct.__table__.c.tenant_id.nullable is False
    assert DimCompetitorProduct.__table__.c.page_url.nullable is True


def test_mapping_has_one_row_per_product_pair() -> None:
    constraint = _unique(FactCompetitorMapping, "uq_fact_competitor_mapping_product_competitor")
    assert [column.name for column in constraint.columns] == ["product_id", "competitor_product_id"]


def test_price_currency_is_optional_and_a_missing_channel_still_collides() -> None:
    assert FactCompetitorPrice.__table__.c.currency.nullable is True
    constraint = _unique(FactCompetitorPrice, "uq_fact_competitor_price_observation")
    assert [column.name for column in constraint.columns] == [
        "competitor_product_id",
        "channel",
        "observed_at",
    ]
    assert constraint.dialect_options["postgresql"]["nulls_not_distinct"] is True

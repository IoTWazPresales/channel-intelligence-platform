"""One writer for a competitor price observation.

The natural key is competitor product, channel, and observed time, including a
null channel. A second write of that key updates the price, currency, and promo
flag. A price with no ISO currency is not written.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.facts import FactCompetitorPrice


def iso_currency(value: Any) -> str | None:
    if isinstance(value, str) and len(value) == 3 and value.isalpha() and value.isupper():
        return value
    return None


def channel_host(url: str) -> str | None:
    host = (urlsplit(url).hostname or "").strip().casefold().rstrip(".")
    return host[:128] or None


def as_observed_at(value: Any, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return fallback


def price_upsert_stmt(
    *,
    competitor_product_id: int,
    observed_at: datetime,
    price: float,
    currency: str | None,
    channel: str | None,
    on_promo: bool | None,
):
    stmt = pg_insert(FactCompetitorPrice).values(
        competitor_product_id=competitor_product_id,
        observed_at=observed_at,
        price=price,
        currency=currency,
        channel=channel,
        on_promo=on_promo,
    )
    return stmt.on_conflict_do_update(
        constraint="uq_fact_competitor_price_observation",
        set_={
            "price": stmt.excluded.price,
            "currency": stmt.excluded.currency,
            "on_promo": stmt.excluded.on_promo,
        },
    ).returning(FactCompetitorPrice.id)


def upsert_competitor_price(
    session: Session,
    *,
    competitor_product_id: int,
    observed_at: datetime,
    price: float,
    currency: str | None,
    channel: str | None,
    on_promo: bool | None,
) -> int:
    stmt = price_upsert_stmt(
        competitor_product_id=competitor_product_id,
        observed_at=observed_at,
        price=price,
        currency=currency,
        channel=channel,
        on_promo=on_promo,
    )
    return int(session.execute(stmt).scalar_one())

"""Read model for the competition price matrix. Writes nothing.

A row is one of our products. A column is a retailer host. Our price is the
newest stored listing snapshot for that product on that host. Their price is
the newest stored competitor observation on that host. Nothing is calculated
from the other price.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping, FactCompetitorPrice
from app.services.listing_capture.web_discovery.competition_preview import load_shelf_price

_VISIBLE = ("auto", "approved")


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").strip().casefold().rstrip(".")


def build_competition_matrix(session: Session, *, tenant_id: str) -> dict[str, Any]:
    pairs = session.execute(
        select(FactCompetitorMapping, DimProduct, DimCompetitorProduct)
        .join(DimProduct, DimProduct.id == FactCompetitorMapping.product_id)
        .join(
            DimCompetitorProduct,
            DimCompetitorProduct.id == FactCompetitorMapping.competitor_product_id,
        )
        .where(
            DimProduct.tenant_id == tenant_id,
            DimCompetitorProduct.tenant_id == tenant_id,
            FactCompetitorMapping.approval_status.in_(_VISIBLE),
        )
    ).all()
    empty = {"data_unavailable": False, "products": [], "retailers": [], "cells": []}
    if not pairs:
        return empty
    comp_ids = [comp.id for _, _, comp in pairs]
    prices = session.scalars(
        select(FactCompetitorPrice)
        .where(FactCompetitorPrice.competitor_product_id.in_(comp_ids))
        .order_by(FactCompetitorPrice.observed_at.desc())
    ).all()
    latest: dict[tuple[int, str], FactCompetitorPrice] = {}
    for price in prices:
        host = (price.channel or "").strip().casefold()
        if not host:
            continue
        latest.setdefault((int(price.competitor_product_id), host), price)

    products: list[dict[str, Any]] = []
    seen: set[int] = set()
    hosts: set[str] = set()
    grouped: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for mapping, product, comp in pairs:
        if product.id not in seen:
            seen.add(int(product.id))
            products.append({"id": int(product.id), "sku": product.sku, "name": product.name})
        page_host = _host(comp.page_url)
        comp_hosts = {host for (comp_id, host) in latest if comp_id == comp.id}
        if page_host:
            comp_hosts.add(page_host)
        for host in comp_hosts:
            hosts.add(host)
            price = latest.get((int(comp.id), host))
            grouped.setdefault((int(product.id), host), []).append(
                {
                    "name": comp.name,
                    "sku": comp.sku,
                    "price": None if price is None else float(price.price),
                    "currency": None if price is None else price.currency,
                    "on_promo": None if price is None else price.on_promo,
                    "observed_at": None
                    if price is None or price.observed_at is None
                    else price.observed_at.isoformat(),
                    "approval_status": mapping.approval_status,
                }
            )
    products.sort(key=lambda row: (str(row["sku"] or ""), row["id"]))
    retailers = sorted(hosts)
    cells: list[dict[str, Any]] = []
    for product in products:
        for host in retailers:
            competitors = grouped.get((product["id"], host), [])
            shelf = load_shelf_price(session, tenant_id, product["id"], host)
            if shelf is None and not competitors:
                continue
            our_price, our_currency = (None, None) if shelf is None else shelf
            cells.append(
                {
                    "product_id": product["id"],
                    "host": host,
                    "our_price": our_price,
                    "our_currency": our_currency,
                    "competitors": competitors,
                }
            )
    return {
        "data_unavailable": False,
        "products": products,
        "retailers": retailers,
        "cells": cells,
    }

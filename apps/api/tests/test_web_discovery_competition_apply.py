"""Apply a scored competition plan on cip_test. Rolls back. Does not touch cip."""

from __future__ import annotations

import secrets

import pytest
from sqlalchemy import text

from app.db.session_sync import SessionLocal
from app.models.dimensions import DimCompetitorProduct, DimProduct
from app.models.facts import FactCompetitorMapping
from app.services.listing_capture.web_discovery.competition_apply import (
    apply_competition_plan,
    confirm_competition_rows,
    undo_auto_mappings,
)


def test_auto_review_and_undo_roll_back_on_cip_test():
    with SessionLocal() as session:
        name = session.execute(text("select current_database()")).scalar_one()
        if name != "cip_test":
            pytest.skip(f"database is {name}")
        version = session.execute(text("select version_num from alembic_version")).scalar_one()
        if version != "20261218_0070":
            pytest.skip(f"alembic is {version}")
        tenant_id = session.execute(text("select id from tenant order by id limit 1")).scalar_one()
        tag = secrets.token_hex(4)
        own = DimProduct(tenant_id=tenant_id, sku=f"SKU-APPLY-{tag}", name="Notebook", category="Notebook")
        session.add(own)
        session.flush()
        plan = {
            "approval": {"auto_min": 0.9, "review_min": 0.7},
            "candidates": [
                {
                    "id": "auto",
                    "product_id": own.id,
                    "url": f"https://shop.example.test/p/auto-{tag}",
                    "brand": "Example Brand",
                    "name": "Other notebook",
                    "score": 0.95,
                    "eligible": False,
                },
                {
                    "id": "review",
                    "product_id": own.id,
                    "url": f"https://shop.example.test/p/review-{tag}",
                    "brand": "Example Brand",
                    "name": "Review notebook",
                    "score": 0.8,
                    "eligible": True,
                },
                {
                    "id": "bare",
                    "product_id": own.id,
                    "url": f"https://shop.example.test/p/bare-{tag}",
                    "brand": "Example Brand",
                    "name": "Unscored",
                    "score": None,
                    "eligible": True,
                    "decision": "auto",
                },
            ],
        }
        user = {"tenant_id": tenant_id}
        first = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        assert first["auto"] == 1 and first["dropped"] == 0
        assert [row["id"] for row in first["queued"]] == ["review"]
        assert {"id": "bare", "reason": "unscored"} in first["skipped"]
        mapping = session.get(FactCompetitorMapping, first["mapping_ids"][0])
        assert mapping is not None and mapping.approval_status == "auto"
        product = session.get(DimCompetitorProduct, mapping.competitor_product_id)
        assert product is not None and product.tenant_id == tenant_id
        second = apply_competition_plan(session, plan, tenant_id=tenant_id, user=user)
        assert second["auto"] == 0
        assert {"id": "auto", "reason": "existing"} in second["skipped"]
        confirmed = confirm_competition_rows(
            session,
            plan,
            tenant_id=tenant_id,
            user=user,
            candidate_ids={"review", "bare"},
        )
        assert confirmed["confirmed"] == 1
        assert {"id": "bare", "reason": "not_review"} in confirmed["skipped"]
        undone = undo_auto_mappings(
            session,
            tenant_id=tenant_id,
            mapping_ids=first["mapping_ids"],
            user=user,
        )
        assert undone["mapping_ids"] == first["mapping_ids"]
        session.flush()
        assert session.get(FactCompetitorMapping, first["mapping_ids"][0]) is None
        assert session.get(DimCompetitorProduct, product.id) is not None
        session.rollback()

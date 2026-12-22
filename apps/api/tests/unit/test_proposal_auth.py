"""Proposal reads and decisions stay inside the signed-in tenant and steward role."""

from __future__ import annotations

from contextlib import nullcontext

from app.core.security import Role
from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from fastapi import HTTPException

TENANT = "unit-tenant"
OTHER = "other-tenant"


class _Session:
    def __init__(self, rows: dict[tuple[type, int], object] | None = None) -> None:
        self.rows = rows or {}
        self.added: list[object] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, model, ident, **_kwargs):
        return self.rows.get((model, int(ident)))

    def scalar(self, _stmt):
        return None

    def execute(self, *_args, **_kwargs):
        return None

    def add(self, row) -> None:
        self.added.append(row)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def refresh(self, _row) -> None:
        return None

    def flush(self) -> None:
        return None

    def begin_nested(self):
        return nullcontext()


def _customer(customer_id: int, tenant_id: str = TENANT) -> DimCustomer:
    return DimCustomer(id=customer_id, tenant_id=tenant_id, name=f"C{customer_id}")


def _product(product_id: int, tenant_id: str = TENANT) -> DimProduct:
    return DimProduct(
        id=product_id,
        tenant_id=tenant_id,
        sku=f"sku-{product_id}",
        name="MODEL",
        model_name="MODEL",
    )


def _seed(**fields) -> CstListingSeed:
    values = {
        "id": 9,
        "customer_id": 20,
        "marketplace": "takealot",
        "external_id": "PLID1",
        "product_id": 7,
        "status": "proposed",
    }
    values.update(fields)
    return CstListingSeed(**values)


def test_list_proposals_asks_for_the_signed_in_tenant(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    seen: dict[str, object] = {}

    def fake_list(session, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "list_proposals", fake_list)
    body = endpoint.get_proposals(
        status="proposed",
        customer_id=20,
        site_key="takealot",
        user={"role": Role.STEWARD, "tenant_id": TENANT, "id": "3", "email": "steward@local"},
    )
    assert body["items"] == []
    assert seen["tenant_id"] == TENANT
    assert seen["customer_id"] == 20
    assert seen["site_key"] == "takealot"


def test_confirm_proposal_refuses_another_tenant(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    session = _Session(
        {
            (CstListingSeed, 9): _seed(),
            (DimCustomer, 20): _customer(20, OTHER),
            (DimProduct, 7): _product(7, OTHER),
        }
    )
    monkeypatch.setattr(endpoint, "SessionLocal", lambda: session)
    try:
        endpoint.post_confirm_proposal(
            9,
            endpoint.ConfirmProposalBody(
                url="https://shop.example.test/p/1",
                reviewed=endpoint.ReviewedProposal(
                    id=9,
                    product_id=7,
                    external_id="PLID1",
                ),
            ),
            customer_id=None,
            site_key=None,
            user={"role": Role.STEWARD, "tenant_id": TENANT, "email": "steward@local"},
        )
    except HTTPException as exc:
        assert exc.status_code in {403, 404, 422}
    else:
        raise AssertionError("expected a refusal")
    assert session.added == []


def test_confirm_proposal_uses_the_authenticated_actor(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    captured: dict[str, object] = {}
    events: list[str] = []

    class CommitSession(_Session):
        def commit(self):
            events.append("commit")

        def refresh(self, _row):
            raise AssertionError("response refresh must not strand a committed activation")

    def fake_confirm(session, **kwargs):
        captured.update(kwargs)
        return CustomerListing(
            id=1,
            customer_id=20,
            product_id=7,
            url=kwargs["url"],
            marketplace="takealot",
            status="active",
            source="feed_proposal",
        )

    monkeypatch.setattr(endpoint, "SessionLocal", CommitSession)
    monkeypatch.setattr(endpoint, "confirm_proposal", fake_confirm)

    def dispatch(*_args, **_kwargs):
        events.append("dispatch")
        return []

    monkeypatch.setattr(endpoint, "_dispatch_activations", dispatch)
    monkeypatch.setattr(endpoint, "product_labels", lambda *_a, **_k: {})
    monkeypatch.setattr(endpoint.site_service, "site_for_listing", lambda *_a, **_k: None)
    monkeypatch.setattr(
        endpoint,
        "listing_to_dict",
        lambda listing, **_k: {"id": listing.id, "url": listing.url},
    )
    endpoint.post_confirm_proposal(
        9,
        endpoint.ConfirmProposalBody(
            url="https://shop.example.test/p/1",
            reviewed=endpoint.ReviewedProposal(
                id=9,
                product_id=7,
                external_id="PLID1",
            ),
        ),
        customer_id=None,
        site_key=None,
        user={"role": Role.STEWARD, "tenant_id": TENANT, "email": "steward@local"},
    )
    assert captured["registered_by"] == "steward@local"
    assert captured["tenant_id"] == TENANT
    assert events == ["commit", "dispatch"]


def test_reject_proposal_refuses_a_tampered_customer_scope(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    captured: dict[str, object] = {}

    def fake_reject(session, **kwargs):
        captured.update(kwargs)
        raise ValueError("seed scope does not match")

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "reject_proposal", fake_reject)
    try:
        endpoint.post_reject_proposal(
            9,
            customer_id=99,
            site_key="takealot",
            user={"role": Role.STEWARD, "tenant_id": TENANT, "email": "steward@local"},
        )
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("expected 422")
    assert captured["customer_id"] == 99
    assert captured["tenant_id"] == TENANT


def test_confirm_suggested_requires_customer_and_site(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    try:
        endpoint.post_confirm_suggested(
            limit=10,
            customer_id=None,
            site_key=None,
            user={"role": Role.STEWARD, "tenant_id": TENANT, "email": "steward@local"},
        )
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("expected 422")


def test_confirm_suggested_stays_on_the_requested_pair(monkeypatch) -> None:
    from app.api.v1.endpoints import listing_capture as endpoint

    captured: dict[str, object] = {}

    def fake_bulk(session, **kwargs):
        captured.update(kwargs)
        return {"confirmed": 1, "skipped": [], "proposed_remaining": 0}

    monkeypatch.setattr(endpoint, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(endpoint, "confirm_suggested_proposals", fake_bulk)
    body = endpoint.post_confirm_suggested(
        limit=10,
        customer_id=20,
        site_key="Takealot",
        user={"role": Role.STEWARD, "tenant_id": TENANT, "email": "steward@local"},
        body=endpoint.ConfirmSuggestedBody(
            reviewed=[
                endpoint.ReviewedProposal(
                    id=9,
                    product_id=7,
                    external_id="PLID1",
                    suggested_url="https://shop.example.test/p/1",
                )
            ]
        ),
    )
    assert body["confirmed"] == 1
    assert captured["tenant_id"] == TENANT
    assert captured["customer_id"] == 20
    assert captured["site_key"] == "takealot"
    assert captured["registered_by"] == "steward@local"


def test_owned_seed_rejects_a_product_from_another_tenant() -> None:
    from app.services.listing_capture.registry import require_owned_seed

    session = _Session(
        {
            (CstListingSeed, 9): _seed(),
            (DimCustomer, 20): _customer(20, TENANT),
            (DimProduct, 7): _product(7, OTHER),
        }
    )
    try:
        require_owned_seed(session, seed_id=9, tenant_id=TENANT)
    except ValueError as exc:
        assert "product" in str(exc).lower() or "tenant" in str(exc).lower()
    else:
        raise AssertionError("expected ValueError")


def test_confirm_suggested_skips_seeds_outside_the_pair(monkeypatch) -> None:
    from app.services.listing_capture import registry

    seeds = [
        _seed(id=1, customer_id=20, marketplace="takealot"),
        _seed(id=2, customer_id=52, marketplace="evetech"),
    ]
    confirmed: list[int] = []

    class _Rows(_Session):
        def scalar(self, _stmt):
            return 0

        def scalars(self, _stmt):
            class _Result:
                def all(self_inner):
                    return seeds

            return _Result()

    monkeypatch.setattr(
        registry, "suggested_url_for_seed", lambda *_a, **_k: "https://shop.example.test/p/1"
    )

    def fake_confirm(session, **kwargs):
        confirmed.append(int(kwargs["seed_id"]))
        return CustomerListing(id=1, customer_id=20, product_id=7, marketplace="takealot")

    monkeypatch.setattr(registry, "confirm_proposal", fake_confirm)
    monkeypatch.setattr(registry, "require_customer", lambda *_a: _customer(20))
    monkeypatch.setattr(
        registry,
        "require_owned_seed",
        lambda session, **kwargs: next(
            row for row in seeds if int(row.id) == int(kwargs["seed_id"])
        ),
    )
    out = registry.confirm_suggested_proposals(
        _Rows(),
        tenant_id=TENANT,
        customer_id=20,
        site_key="takealot",
        registered_by="steward@local",
    )
    assert confirmed == [1]
    assert out["confirmed"] == 1


def test_repeat_confirm_refuses_a_seed_that_is_no_longer_proposed() -> None:
    from app.services.listing_capture.registry import confirm_proposal

    session = _Session(
        {
            (CstListingSeed, 9): _seed(status="confirmed"),
            (DimCustomer, 20): _customer(20, TENANT),
            (DimProduct, 7): _product(7, TENANT),
        }
    )
    try:
        confirm_proposal(
            session,
            seed_id=9,
            url="https://shop.example.test/p/1",
            tenant_id=TENANT,
            registered_by="steward@local",
        )
    except ValueError as exc:
        assert "proposed" in str(exc)
    else:
        raise AssertionError("expected ValueError")
    assert session.added == []


def test_non_steward_cannot_confirm_a_proposal() -> None:
    from app.core.security import require_roles
    from fastapi import HTTPException

    checker = require_roles(Role.STEWARD)
    try:
        checker(user={"role": Role.VIEWER, "tenant_id": TENANT})
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("expected 403")


def test_concurrent_confirm_sees_the_first_writer() -> None:
    from app.services.listing_capture.registry import confirm_proposal

    seed = _seed()
    session = _Session(
        {
            (CstListingSeed, 9): seed,
            (DimCustomer, 20): _customer(20, TENANT),
            (DimProduct, 7): _product(7, TENANT),
        }
    )
    seed.status = "confirmed"
    try:
        confirm_proposal(
            session,
            seed_id=9,
            url="https://shop.example.test/p/1",
            tenant_id=TENANT,
        )
    except ValueError as exc:
        assert "confirmed" in str(exc)
    else:
        raise AssertionError("expected ValueError")

from datetime import datetime, timezone

from app.services.customer_duplicate_groups import (
    _CustomerRow,
    build_duplicate_groups,
    is_verified_for_survivor_hint,
    paginate_groups,
    survivor_hint_sort_key,
)
from app.services.imports.dsi_customer_name_normalization import normalize_customer_name_for_similarity


def _row(
    id: int,
    name: str,
    *,
    code: str | None = None,
    status: str = "active",
    created_at: datetime | None = None,
) -> _CustomerRow:
    return _CustomerRow(
        id=id,
        code=code or f"CUST-{id}",
        name=name,
        customer_status=status,
        created_at=created_at,
    )


def test_related_spelling_and_division_variants_stay_out_of_exact_groups():
    from app.services.customer_related_master_groups import build_related_master_groups

    rows = [
        _row(1, "Micro Point SA (Pty) Ltd"), _row(2, "Micropoint SA"),
        _row(3, "Pepkor Trading (PLS) CEHO"), _row(4, "Pepkor Trading (PLS) IC"),
        _row(5, "SopraTech"), _row(6, "Sopra Tech (Pty) Ltd"),
    ]
    assert not build_duplicate_groups(rows)
    pairs = [{member.id for member in group["members"]} for group in build_related_master_groups(rows)]
    for expected in ({1, 2}, {3, 4}, {5, 6}):
        assert expected in pairs


def test_hyphen_and_corporation_twins_are_related_and_import_keys_do_not_change():
    from app.services.customer_related_master_groups import build_related_master_groups
    from app.services.imports.dsi_customer_name_normalization import (
        customer_review_keys,
        normalize_customer_name_for_similarity,
    )

    rows = [_row(11, "Zeta"), _row(12, "Ze-ta Corporation"), _row(13, "Zetas Bakery"), _row(14, "Corporation")]
    groups = build_related_master_groups(rows)
    assert groups and all({m.id for m in g["members"]} == {11, 12} for g in groups)
    assert not build_duplicate_groups(rows)
    # Imports match on these keys: the twin rule must stay out of them.
    assert normalize_customer_name_for_similarity("Ze-ta Corporation") == "ze-ta corporation"
    assert not any(key.startswith("twin:") for key in customer_review_keys("ze-ta corporation"))


def test_build_duplicate_groups_filters_singletons_and_empty_keys():
    rows = [
        _row(1, "Acme Corp Pty Ltd"),
        _row(2, "ACME CORP (PTY) LTD"),
        _row(3, "Unique Retailer"),
        _row(4, "   "),
    ]
    groups = build_duplicate_groups(rows)
    assert len(groups) == 1
    assert groups[0]["member_count"] == 2
    assert groups[0]["similarity_key"] == normalize_customer_name_for_similarity("Acme Corp Pty Ltd")


def test_survivor_hint_prefers_verified_then_oldest():
    older = datetime(2020, 1, 1, tzinfo=timezone.utc)
    newer = datetime(2024, 1, 1, tzinfo=timezone.utc)
    members = [
        _row(2, "Acme Corp Pty Ltd", status="unverified", created_at=older),
        _row(3, "ACME CORP (PTY) LTD", status="active", created_at=newer),
        _row(1, "Acme Corp Limited", status="active", created_at=older),
    ]
    groups = build_duplicate_groups(members)
    sorted_ids = [m.id for m in groups[0]["members"]]
    assert sorted_ids[0] == 1
    assert is_verified_for_survivor_hint("active") is True
    assert is_verified_for_survivor_hint("unverified") is False


def test_survivor_hint_sort_key_orders_verified_before_unverified():
    verified = _row(1, "A", status="active", created_at=datetime(2024, 1, 1, tzinfo=timezone.utc))
    unverified = _row(2, "B", status="unverified", created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert survivor_hint_sort_key(verified) < survivor_hint_sort_key(unverified)


def test_paginate_groups():
    groups = [{"similarity_key": f"k{i}", "member_count": 2, "members": []} for i in range(5)]
    page, total = paginate_groups(groups, page=2, page_size=2)
    assert total == 5
    assert len(page) == 2
    assert page[0]["similarity_key"] == "k2"


def test_build_duplicate_groups_excludes_singleton_after_tombstone_removed():
    """Active-only scan: once a loser is soft-redirected it is not grouped (see list filter)."""
    survivor = _row(1, "Acme Corp Pty Ltd", status="active")
    groups = build_duplicate_groups([survivor])
    assert groups == []

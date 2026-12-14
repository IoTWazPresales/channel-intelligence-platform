"""Unit tests for ProductResolutionIndex process cache."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services.imports import product_resolution_index_cache as cache_mod


def test_cache_returns_same_index_within_ttl() -> None:
    cache_mod.invalidate_product_resolution_index_cache()
    idx = SimpleNamespace(sku_to_id={"a": 1})
    db = MagicMock()

    with patch.object(cache_mod, "_load_product_resolution_index_narrow", return_value=idx) as load:
        first = cache_mod.get_product_resolution_index(db)
        second = cache_mod.get_product_resolution_index(db)

    assert first is second
    load.assert_called_once()


def test_invalidate_forces_reload() -> None:
    cache_mod.invalidate_product_resolution_index_cache()
    db = MagicMock()
    calls = [SimpleNamespace(sku_to_id={"a": 1}), SimpleNamespace(sku_to_id={"b": 2})]

    with patch.object(cache_mod, "_load_product_resolution_index_narrow", side_effect=calls):
        first = cache_mod.get_product_resolution_index(db)
        cache_mod.invalidate_product_resolution_index_cache()
        second = cache_mod.get_product_resolution_index(db)

    assert first is not second
    assert first.sku_to_id == {"a": 1}
    assert second.sku_to_id == {"b": 2}



def test_restricted_request_cannot_read_or_replace_full_catalogue() -> None:
    from app.core.product_line_scope import request_product_lines

    cache_mod.invalidate_product_resolution_index_cache()
    db = MagicMock()
    full, limited = object(), object()
    with patch.object(cache_mod, "_load_product_resolution_index_narrow", side_effect=[full, limited, limited]):
        assert cache_mod.get_product_resolution_index(db) is full
        token = request_product_lines.set(frozenset({"restricted"}))
        try:
            assert cache_mod.get_product_resolution_index(db) is limited
            assert cache_mod.get_product_resolution_index(db, force_refresh=True) is limited
        finally:
            request_product_lines.reset(token)
        assert cache_mod.get_product_resolution_index(db) is full
    cache_mod.invalidate_product_resolution_index_cache()

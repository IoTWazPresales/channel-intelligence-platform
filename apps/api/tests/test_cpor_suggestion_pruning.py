"""CPOR plan compute speed (D-069 step 1): the pruned fuzzy scan gives what the full scan gives."""

from __future__ import annotations

import random
import string

from app.services.cpor.historical_import import resolve as r


def _full_scan(token_key: str, key_to_ids: dict[str, list[int]], labels: dict[int, str]) -> list[dict]:
    """The scan before D-069: every key through ``_score_fuzzy_key``."""
    best: dict[int, dict] = {}
    for index_key, raw_ids in key_to_ids.items():
        scored = r._score_fuzzy_key(token_key, str(index_key))
        if scored is None:
            continue
        score, reason = scored
        for dim_id in raw_ids:
            prev = best.get(int(dim_id))
            if prev is None or score > float(prev["score"]):
                best[int(dim_id)] = r._suggestion(int(dim_id), labels.get(int(dim_id), str(dim_id)), score, reason)
    return sorted(best.values(), key=lambda s: (-float(s["score"]), int(s["dim_id"])))[: r._MAX_SUGGESTIONS]


def _keys(rng: random.Random, n: int) -> dict[str, list[int]]:
    alphabet = string.ascii_uppercase[:8] + string.digits[:4] + " -"
    out: dict[str, list[int]] = {}
    for i in range(n):
        k = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14)))
        out.setdefault(k, []).append(i % 37)
    return out


def test_pruned_scan_matches_the_full_scan() -> None:
    rng = random.Random(20261213)
    key_to_ids = _keys(rng, 1500)
    labels = {i: f"label {i}" for i in range(37)}
    table = r._fuzzy_table(key_to_ids)
    tokens = list(key_to_ids)[:150] + ["", "A", "AB", "ABC", "ABCDEFGH", "ZZZZ"]
    tokens += ["".join(rng.choice("ABCDE12") for _ in range(rng.randint(2, 12))) for _ in range(300)]
    for tok in tokens:
        want = _full_scan(tok, key_to_ids, labels)
        assert r._fuzzy_suggestions_from_index(token_key=tok, labels=labels, table=table) == want, tok
        assert r._fuzzy_suggestions_from_index(token_key=tok, key_to_ids=key_to_ids, labels=labels) == want, tok


def test_left_out_keys_are_below_the_bar_and_not_prefixes() -> None:
    from difflib import SequenceMatcher

    rng = random.Random(7)
    key_to_ids = {}
    for i in range(3000):
        key_to_ids.setdefault("".join(rng.choice("ABC12 ") for _ in range(rng.randint(0, 10))), []).append(i)
    table = r._fuzzy_table(key_to_ids)
    for _ in range(300):
        tok = "".join(rng.choice("ABC12 ") for _ in range(rng.randint(1, 10)))
        kept = set(table.positions(tok))
        for pos, key in enumerate(table.keys):
            if pos not in kept:
                assert r._score_fuzzy_key(tok, key) is None, (tok, key)
                assert key == "" or SequenceMatcher(None, tok, key).ratio() < r._MEDIUM_SCORE, (tok, key)


def test_prefix_matches_are_never_pruned() -> None:
    # "ABC" vs a long key: the length bound alone would skip it, but it is a prefix match (0.92).
    key_to_ids = {"ABCDEFGHIJKLMNOP": [5]}
    got = r._fuzzy_suggestions_from_index(
        token_key="ABC", labels={5: "five"}, table=r._fuzzy_table(key_to_ids)
    )
    assert got == [r._suggestion(5, "five", 0.92, "prefix_match")]


def test_past_the_size_cap_every_key_is_scored(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(r._FuzzyTable, "MAX_CELLS", 0)
    rng = random.Random(3)
    key_to_ids = _keys(rng, 400)
    table = r._fuzzy_table(key_to_ids)
    assert table.positions("ABC") == list(range(len(table.keys)))
    labels = {i: str(i) for i in range(37)}
    for tok in list(key_to_ids)[:40] + ["ABCD", "12"]:
        assert r._fuzzy_suggestions_from_index(token_key=tok, labels=labels, table=table) == _full_scan(
            tok, key_to_ids, labels
        )

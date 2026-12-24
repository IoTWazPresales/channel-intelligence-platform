"""Every approved name serves the search, the Preview match and the Apply match (BACKLOG-312/313).

Pure except the last test. Synthetic names and ``.zz`` / ``.example.test`` hosts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.services.listing_capture.web_discovery import apply, preview, scoring
from app.services.listing_capture.web_discovery import candidates as cand
from app.services.listing_capture.web_discovery.names import (
    AliasRow,
    label_words,
    match_keys,
    rank_names,
    unshared,
)
from app.services.listing_capture.web_discovery.polite import Fetched
from tests.web_discovery_support import FakeGetter, FakeSearch, home_page, make_settings

STORED = "Zeta"
NAMES = {1: "Zeta", 2: "Orbit", 3: "Orbit Corp", 4: "Lumen Corp", 5: "Quartz"}
HIT = {"product_id": 9, "product_label": "Widget", "query": '"WID" Testland', "rank": 1}


def _alias(customer_id: int, token: str, **over: Any) -> AliasRow:
    return AliasRow(customer_id=customer_id, raw_token=token, **over)


ROWS = [
    _alias(1, "W7 ZETA"),
    _alias(1, "W8 Zeta PLN"),
    _alias(1, "W7 Zetta"),
    _alias(1, "ZETA"),
    _alias(1, "ZX"),
    _alias(1, "Zeta Corp", dealer_group="Ze-ta Corporation"),
    _alias(2, "W7 Orbit PLN"),
    _alias(3, "W8 Orbit"),
    _alias(5, "W7 Quartz"),
    _alias(5, "Quartz Corp"),
]


def _held(rows: list[AliasRow] = ROWS, merged: list[str] | None = None) -> list[str]:
    own = [r for r in rows if r.customer_id == 1]
    return rank_names(STORED, own, merged or [], label_words(rows, NAMES))[0]


# --------------------------------------------------------------------------- names


def test_label_words_are_learned_and_a_word_customers_are_named_with_is_not_one() -> None:
    labels = label_words(ROWS, NAMES)
    assert {"w7", "w8", "pln"} <= labels
    # "Corp" is added to two customers' aliases too, but customers are named with it.
    assert "corp" not in labels and "zeta" not in labels


def test_every_scope_is_held_best_first_and_labels_and_short_names_come_last() -> None:
    rows = [_alias(1, "Zeta Online", is_global=True), *ROWS]
    assert _held(rows, merged=["Zeta North"]) == [
        "Zeta Online",
        "Zeta North",
        "Ze-ta Corporation",
        "Zeta Corp",  # the normaliser reads it as the stored name, so it ranks after new names
        "Zetta",  # what is left of "W7 Zetta"
        "ZX",
    ]


def test_a_dealer_group_gives_its_trading_part_first_and_its_token_is_not_repeated() -> None:
    group = "HOLDCO (PTY) LTD T/A ZETA STORES"
    assert _held([_alias(1, f"dealer_group={group}", dealer_group=group)]) == ["ZETA STORES", group]


def test_report_labels_cannot_use_up_the_searches_and_the_stored_name_keeps_its_own() -> None:
    noise = [_alias(1, f"W7 Zeta {i}") for i in range(20)]
    names = _held([*noise, *ROWS])
    searches = cand.name_searches(STORED, names, "Testland")
    assert len(searches) == cand.MAX_NAME_SEARCHES
    assert searches[:2] == [("Zeta", '"Zeta" Testland'), ("Zeta", "Zeta Testland")]
    assert {"Ze-ta Corporation", "Zeta Corp"} <= {name for name, _query in searches}
    # A stored name with many variants still leaves room for the others.
    wide = cand.name_searches("Holdco (Pty) Ltd t/a Zeta Stores", names, "Testland")
    assert len(wide) == cand.MAX_NAME_SEARCHES and names[0] in {name for name, _query in wide}


def test_a_key_another_customer_holds_or_a_short_alias_identifies_nobody() -> None:
    keys = match_keys(["Zeta", "HOLDCO (PTY) LTD T/A ZETA STORES", "Zeta Corp", "ZX"])
    assert "holdco" in keys and "zx" not in keys
    kept = unshared(keys, ["Holdco Ltd T/A Other", "Unrelated"])
    assert "holdco" not in kept
    assert kept["zetacorp"] == "Zeta Corp" and "zetastores" in kept


# --------------------------------------------------------------------------- matching


def _evidence(host: str, title: str | None, aliases: list[str], **over: Any) -> dict[str, Any]:
    from app.services.listing_capture.web_discovery.homepage import parse_home

    values: dict[str, Any] = {
        "host": host,
        "customer_name": STORED,
        "sources": {scoring.SOURCE_NAME_SEARCH, scoring.SOURCE_PRODUCT_SEARCH},
        "endings": make_settings().domain_endings,
        "country": make_settings().country,
        "home": parse_home(home_page(title)) if title else None,
        "http_status": 200,
        "final_url": f"https://{host}/",
        "robots": "allowed",
        "product_hits": [HIT],
        "other_names": match_keys([STORED, *aliases]),
    }
    return scoring.build_evidence(**{**values, **over})


def test_a_domain_equal_to_an_alias_as_written_goes_to_review_never_auto() -> None:
    # Country ending, product hit, loaded page, robots: all present. The stored name would auto-accept.
    alias = _evidence("zetacorp.zz", "Welcome", ["Zeta Corp"])
    assert alias["name_match"]["alias"] == "Zeta Corp" and alias["name_match"]["exact"] is False
    outcome, reason = scoring.explain(alias)
    assert outcome == scoring.OUTCOME_QUEUE and "Zeta Corp" in str(reason)
    assert scoring.decide(_evidence("zeta.zz", "Welcome", ["Zeta Corp"])) == scoring.OUTCOME_AUTO


def test_a_home_page_naming_an_alias_goes_to_review() -> None:
    evidence = _evidence("shop-online.zz", "Ze-ta Corporation | Shop", ["Zeta Corporation"])
    assert evidence["homepage"]["alias"] == "Zeta Corporation"
    assert scoring.decide(evidence) == scoring.OUTCOME_QUEUE


def test_a_wrong_lookalike_is_still_rejected() -> None:
    for host, title in (
        ("zetacorporate.zz", "Zeta Corporate Gifts"),  # contains an approved name
        ("zetacorps.zz", "Zetacorps"),  # one letter away
        ("myzetacorp.zz", "My Zetacorp fan page"),
    ):
        evidence = _evidence(
            host, title, ["Zeta Corp", "Ze-ta Corporation"], sources={scoring.SOURCE_NAME_SEARCH}, product_hits=[]
        )
        assert scoring.explain(evidence) == (scoring.OUTCOME_DROPPED, scoring.REASON_NO_IDENTITY)


def test_a_blocked_alias_site_goes_to_review_with_the_country_ending_only() -> None:
    blocked = {"extra": {"blocked_by_site": True}, "home": None}
    assert scoring.explain(_evidence("zetacorp.zz", None, ["Zeta Corp"], **blocked)) == (
        scoring.OUTCOME_QUEUE,
        scoring.REASON_BLOCKED,
    )
    elsewhere = _evidence("zetacorp.test", None, ["Zeta Corp"], **blocked)
    assert scoring.decide(elsewhere) == scoring.OUTCOME_BLOCKED


def test_preview_and_apply_agree_and_preview_lists_the_names_searched() -> None:
    ctx = cand.CustomerContext(customer_id=1, name=STORED, aliases=["Zeta Corp"])
    search = FakeSearch({"Zeta Corp": ["zetacorp.zz", "zetacorps.zz"], "Zeta": ["zeta.zz"]})
    getter = FakeGetter(
        {
            f"https://{host}/": Fetched(200, home_page(title), f"https://{host}/")
            for host, title in (("zetacorp.zz", "Home"), ("zetacorps.zz", "Home"), ("zeta.zz", "Zeta"))
        }
    )
    items = cand.load_homepages(cand.own_site_candidates(ctx, make_settings(), search=search), getter)
    customer = SimpleNamespace(id=1, name=STORED, tenant_id="t")
    run = preview.CustomerRun(customer=customer, ctx=ctx, items=items)  # type: ignore[arg-type]
    block = preview.finish_customer(None, run, make_settings(), getter=getter, counter=[0])  # type: ignore[arg-type]

    assert block["names_searched"] == ["Zeta", "Zeta Corp"]
    entries = {entry["domain"]: entry for entry in block["candidates"]}
    assert entries["zetacorp.zz"]["outcome"] == scoring.OUTCOME_QUEUE
    # zeta.zz matches the stored name, but an approved name's own domain is no lookalike of it.
    assert "possible_lookalike" not in entries["zetacorp.zz"]["evidence"]
    assert entries["zetacorps.zz"]["outcome"] == scoring.OUTCOME_DROPPED

    entry = entries["zetacorp.zz"]
    derived = apply.rederive_evidence(None, "t", customer, entry, make_settings(), ctx.other_names)  # type: ignore[arg-type]
    assert scoring.explain(derived) == (entry["outcome"], entry["reason"])
    # The alias was removed after the preview: Apply no longer agrees, so it saves nothing.
    gone = apply.rederive_evidence(None, "t", customer, entry, make_settings(), {})  # type: ignore[arg-type]
    assert scoring.decide(gone) != entry["outcome"]


def test_other_names_are_guessed_as_written_after_the_stored_name_and_within_the_cap() -> None:
    hosts = cand.name_guess_hosts(STORED, [".zz", ".example.test"], other_names=["Zeta Corp", "Ze-ta Corporation"])
    assert hosts[:4] == ["zeta.zz", "zeta.example.test", "zetacorp.zz", "zetacorp.example.test"]
    assert len(hosts) == cand.MAX_NAME_GUESSES

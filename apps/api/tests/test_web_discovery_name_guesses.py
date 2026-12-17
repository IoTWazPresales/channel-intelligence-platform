"""Checked name guesses (D-0154) and names of customers merged into the target.

A guess is a domain built from a name variant and a tenant domain ending. It is proposed only when it
resolves, kept only when its fetched home page names the customer, and then only for review.

Pure: fakes for the session, search, DNS and getter. Synthetic names and ``.test`` / ``.zz`` hosts.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.services.listing_capture.web_discovery import candidates as cand
from app.services.listing_capture.web_discovery import preview, scoring
from app.services.listing_capture.web_discovery.polite import Fetched
from app.services.listing_capture.web_discovery.scoring import (
    OUTCOME_DROPPED,
    OUTCOME_QUEUE,
    REASON_GUESS_MATCH,
    REASON_GUESS_NO_MATCH,
    SOURCE_GUESS,
    SOURCE_NAME_SEARCH,
)
from tests.web_discovery_support import FakeGetter, FakeSearch, home_page, make_settings

NAME = "Delta Gear (Pty) Ltd"
HIT = {"product_id": 9, "product_label": "Widget One", "query": '"WID-1" Testland', "rank": 1}


def _customer(name: str = NAME) -> Any:
    return SimpleNamespace(id=1, name=name, tenant_id="t")


def _finish(ctx: cand.CustomerContext, items: list[cand.Candidate], getter: FakeGetter) -> dict[str, Any]:
    run = preview.CustomerRun(customer=_customer(ctx.name), ctx=ctx, items=items)
    return preview.finish_customer(None, run, make_settings(), getter=getter, counter=[0])


# --------------------------------------------------------------------------- building guesses


def test_guesses_come_from_the_stored_name_variants_and_every_tenant_ending() -> None:
    hosts = cand.name_guess_hosts(NAME, [".zz", ".example.test"], limit=20)
    # The name without its legal form (existing normaliser), joined then hyphenated.
    assert hosts == [
        "deltagear.zz",
        "deltagear.example.test",
        "delta-gear.zz",
        "delta-gear.example.test",
    ]
    # Trading-as parts are variants of the stored name too.
    assert "zetaoutlet.zz" in cand.name_guess_hosts("Delta Gear (Pty) Ltd t/a Zeta Outlet", [".zz"])


def test_guesses_are_capped_and_short_labels_are_not_guessed() -> None:
    many = cand.name_guess_hosts("Delta Gear t/a Zeta Outlet North", [".zz", ".example.test"])
    assert len(many) == cand.MAX_NAME_GUESSES
    assert cand.name_guess_hosts("AB", [".zz"]) == []


def test_aliases_are_searched_but_not_guessed() -> None:
    # The home-page match compares the stored name only, so an alias guess could never be kept.
    asked: list[str] = []
    ctx = cand.CustomerContext(customer_id=1, name=NAME, aliases=["Zeta Outlet"])
    search = FakeSearch()
    cand.own_site_candidates(
        ctx, make_settings(), search=search, resolve=lambda h: asked.append(h) or []
    )
    assert any("Zeta Outlet" in q for q in search.queries)
    assert asked and not any("zeta" in host for host in asked)


def test_only_a_resolving_guess_is_proposed_and_after_the_name_search() -> None:
    asked: list[str] = []

    def resolve(host: str) -> list[str]:
        asked.append(host)
        return ["8.8.8.8"] if host == "deltagear.zz" else []

    search = FakeSearch({'"Delta Gear (Pty) Ltd"': ["named.example.test"]})
    found = cand.own_site_candidates(
        cand.CustomerContext(customer_id=1, name=NAME), make_settings(), search=search, resolve=resolve
    )
    by_host = {c.host: c for c in found}
    assert by_host["deltagear.zz"].sources == {SOURCE_GUESS}
    assert by_host["deltagear.zz"].extra["name_guess"] is True
    assert by_host["named.example.test"].sources == {SOURCE_NAME_SEARCH}
    assert asked and set(asked) <= set(cand.name_guess_hosts(NAME, make_settings().domain_endings))


def test_a_host_the_name_search_already_found_is_not_also_a_guess() -> None:
    search = FakeSearch({"Delta Gear": ["deltagear.zz"]})
    found = cand.own_site_candidates(
        cand.CustomerContext(customer_id=1, name=NAME),
        make_settings(),
        search=search,
        resolve=lambda _h: ["8.8.8.8"],
    )
    assert {c.host: c.sources for c in found}["deltagear.zz"] == {SOURCE_NAME_SEARCH}


def test_the_steward_domain_scope_makes_no_guesses() -> None:
    asked: list[str] = []
    found = cand.own_site_candidates(
        cand.CustomerContext(customer_id=1, name=NAME),
        make_settings(),
        search=None,
        resolve=lambda h: asked.append(h) or ["8.8.8.8"],
        user_domain="typed.example.test",
    )
    assert [c.host for c in found] == ["typed.example.test"] and asked == []


# --------------------------------------------------------------------------- scoring


def _evidence(*, home_title: str | None, sources: set[str] | None = None, hits=None, status=200) -> dict:
    from app.services.listing_capture.web_discovery.homepage import parse_home

    return scoring.build_evidence(
        host="deltagear.zz",
        customer_name=NAME,
        sources=sources or {SOURCE_GUESS},
        endings=make_settings().domain_endings,
        country=make_settings().country,
        home=parse_home(home_page(home_title)) if home_title is not None else None,
        http_status=status,
        final_url="https://deltagear.zz/",
        robots="allowed",
        product_hits=hits or [],
    )


def test_a_guess_whose_home_page_names_the_customer_goes_to_review_never_auto() -> None:
    # Exact name, country ending, a product-search hit, a loaded home page and robots allowed would
    # auto-accept a name-search site; a guess still goes to review.
    evidence = _evidence(home_title="Delta Gear | Shop", sources={SOURCE_GUESS, "product_search"}, hits=[HIT])
    assert scoring.explain(evidence) == (OUTCOME_QUEUE, "The domain name matches this customer")
    alone = _evidence(home_title="Delta Gear | Shop")
    assert scoring.explain(alone) == (OUTCOME_QUEUE, REASON_GUESS_MATCH)
    same_by_name_search = _evidence(home_title="Delta Gear | Shop", sources={SOURCE_NAME_SEARCH}, hits=[HIT])
    assert scoring.decide(same_by_name_search) == scoring.OUTCOME_AUTO


def test_a_guess_a_product_search_also_found_keeps_the_ordinary_rules_below_auto() -> None:
    # A bot challenge on the customer's likely own domain: exact name, country ending, blocked.
    challenged = _evidence(home_title=None, sources={SOURCE_GUESS, "product_search"}, hits=[HIT])
    challenged["blocked_by_site"] = True
    assert scoring.explain(challenged) == (OUTCOME_QUEUE, scoring.REASON_BLOCKED)
    # An ordinary title that does not name the customer: exact name still holds, so review.
    plain = _evidence(home_title="Home", sources={SOURCE_GUESS, "product_search"}, hits=[HIT])
    assert scoring.explain(plain)[0] == OUTCOME_QUEUE


def test_a_guess_whose_home_page_does_not_name_the_customer_is_dropped() -> None:
    assert scoring.explain(_evidence(home_title="Parked domain")) == (OUTCOME_DROPPED, REASON_GUESS_NO_MATCH)
    # A challenge page or an unloaded page has no title to match.
    assert scoring.explain(_evidence(home_title=None, status=0)) == (OUTCOME_DROPPED, REASON_GUESS_NO_MATCH)


# --------------------------------------------------------------------------- preview


def test_preview_keeps_a_matching_guess_for_review_and_hides_the_rest_with_a_note() -> None:
    ctx = cand.CustomerContext(customer_id=1, name=NAME)
    getter = FakeGetter(
        {
            "https://deltagear.zz/": Fetched(200, home_page("Delta Gear | Official"), "https://deltagear.zz/"),
            "https://delta-gear.zz/": Fetched(200, home_page("Parked domain"), "https://delta-gear.zz/"),
            # deltagear.example.test answers 404.
        }
    )
    items = cand.load_homepages(
        [
            cand.Candidate(host=host, sources={SOURCE_GUESS}, extra={"name_guess": True})
            for host in ("deltagear.zz", "delta-gear.zz", "deltagear.example.test")
        ],
        getter,
    )
    block = _finish(ctx, items, getter)
    assert [(c["domain"], c["outcome"], c["reason"]) for c in block["candidates"]] == [
        ("deltagear.zz", OUTCOME_QUEUE, REASON_GUESS_MATCH)
    ]
    assert block["sites"] == [] and block["other_retailers"] == []
    assert any(
        note.startswith("2 domain(s) built from the customer name were checked and not kept")
        for note in block["notes"]
    )


def test_preview_lists_a_blocked_guess_a_product_search_also_found_for_review() -> None:
    from app.services.listing_capture.web_discovery.polite import REFUSED_ROBOTS_REDIRECT

    ctx = cand.CustomerContext(customer_id=1, name=NAME)
    getter = FakeGetter(
        {
            "https://deltagear.zz/": Fetched(
                0, "", "https://www.deltagear.zz/blocked", refused=REFUSED_ROBOTS_REDIRECT
            ),
        }
    )
    item = cand.Candidate(
        host="deltagear.zz",
        sources={SOURCE_GUESS, "product_search"},
        product_hits=[dict(HIT, url="https://deltagear.zz/p")],
        extra={"name_guess": True},
    )
    block = _finish(ctx, cand.load_homepages([item], getter), getter)
    assert [(c["domain"], c["outcome"], c["reason"]) for c in block["candidates"]] == [
        ("deltagear.zz", OUTCOME_QUEUE, scoring.REASON_BLOCKED)
    ]
    assert block["other_retailers"] == []
    assert not any("built from the customer name" in note for note in block["notes"])


# --------------------------------------------------------------------------- merged-in names


class _Rows:
    def __init__(self, rows: list[tuple[int, str]]) -> None:
        self._rows = [SimpleNamespace(id=i, name=n) for i, n in rows]

    def all(self) -> list[Any]:
        return self._rows


class _MergeSession:
    """Answers ``merged_into_customer_id IN (...)`` with the customers merged into those ids."""

    def __init__(self, merged_into: dict[int, list[tuple[int, str]]]) -> None:
        self.merged_into = merged_into

    def execute(self, stmt: Any) -> _Rows:
        params = stmt.compile().params
        wanted = next(v for k, v in params.items() if k.startswith("merged_into_customer_id"))
        rows = [row for target in wanted for row in self.merged_into.get(int(target), [])]
        return _Rows(sorted(rows))


def test_names_of_customers_merged_into_the_target_follow_the_chain() -> None:
    session = _MergeSession({1: [(7, "Delta Gear Entry")], 7: [(9, "DELTA GEAR NORTH")]})
    assert cand.merged_customer_names(session, "t", 1) == ["Delta Gear Entry", "DELTA GEAR NORTH"]


def test_merged_in_names_are_capped() -> None:
    many = [(100 + i, f"Merged {i}") for i in range(40)]
    names = cand.merged_customer_names(_MergeSession({1: many}), "t", 1)
    assert len(names) == cand._MAX_ALIASES  # noqa: SLF001


def test_a_merged_in_name_is_a_name_search_variant() -> None:
    merged = cand.merged_customer_names(_MergeSession({1: [(7, "Zeta Outlet")]}), "t", 1)
    assert "Zeta Outlet" in cand.name_variants(NAME, merged)
    assert '"Zeta Outlet" Testland' in cand.name_queries(NAME, merged, "Testland", limit=10)

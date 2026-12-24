"""Scoring and the auto-accept decision. Pure: no database, no network. Synthetic names and hosts."""

from __future__ import annotations

import itertools
import json

import pytest

from app.services.listing_capture.web_discovery import scoring
from app.services.listing_capture.web_discovery.homepage import HomeSignals, parse_home
from tests.web_discovery_support import COUNTRY, ENDINGS, fixture_text

NAME = "Alpha Gadgets (Pty) Ltd"
HIT = {"product_id": 9, "product_label": "Widget One", "query": '"WID-1" Testland', "rank": 1}


def _evidence(
    host: str,
    *,
    name: str = NAME,
    home: HomeSignals | None = None,
    hits: list | None = None,
    status: int = 200,
    robots: str = "allowed",
    sources: set[str] | None = None,
) -> dict:
    return scoring.build_evidence(
        host=host,
        customer_name=name,
        sources=sources or {scoring.SOURCE_NAME_SEARCH},
        endings=ENDINGS,
        country=COUNTRY,
        home=home if home is not None else HomeSignals(title="Home"),
        http_status=status,
        final_url=f"https://{host}/",
        robots=robots,
        product_hits=hits or [],
    )


# --------------------------------------------------------------------------- name keys


def test_customer_keys_strip_legal_suffixes_and_punctuation() -> None:
    assert scoring.customer_keys("Alpha Gadgets (Pty) Ltd") == ["alphagadgets"]
    assert scoring.customer_keys("  ALPHA   gadgets  ") == ["alphagadgets"]
    assert scoring.customer_keys("") == []
    assert scoring.customer_keys(None) == []


def test_customer_keys_include_the_trade_name_after_trading_as() -> None:
    keys = scoring.customer_keys("Gamma Supplies Ltd t/a Delta Shop")
    assert "deltashop" in keys
    assert all(key.isalnum() and key == key.lower() for key in keys)


def test_domain_key_strips_www_the_longest_ending_and_hyphens() -> None:
    assert scoring.domain_key("www.alpha-gadgets.example.test", ENDINGS) == "alphagadgets"
    assert scoring.domain_key("ALPHAGADGETS.ZZ", ENDINGS) == "alphagadgets"
    # No configured ending: the last label is dropped.
    assert scoring.domain_key("alphagadgets.unknown", ENDINGS) == "alphagadgets"
    # The longest configured ending wins over a shorter one.
    assert scoring.domain_key("alpha.co.zz", [".zz", ".co.zz"]) == "alpha"
    assert scoring.domain_key("alpha.co.zz", [".zz"]) == "co"


def test_name_exact_is_string_equality_only() -> None:
    assert scoring.name_match("alphagadgets.zz", NAME, ENDINGS)["exact"] is True
    assert scoring.name_match("www.alpha-gadgets.zz", NAME, ENDINGS)["exact"] is True
    # One letter off is not a match, in either direction. No fuzzy scoring anywhere.
    assert scoring.name_match("alphagadget.zz", NAME, ENDINGS)["exact"] is False
    assert scoring.name_match("alphagadgetz.zz", NAME, ENDINGS)["exact"] is False
    assert scoring.name_match("alphagadgets2.zz", NAME, ENDINGS)["exact"] is False
    assert scoring.name_match("alphagadgets.zz", "", ENDINGS)["exact"] is False


def test_trade_name_matches_the_domain() -> None:
    assert scoring.name_match("deltashop.zz", "Gamma Supplies Ltd t/a Delta Shop", ENDINGS)["exact"] is True


def test_matched_ending_needs_a_name_part_in_front_of_it() -> None:
    assert scoring.matched_ending("alphagadgets.example.test", ENDINGS) == ".example.test"
    assert scoring.matched_ending("alphagadgets.zz", ENDINGS) == ".zz"
    assert scoring.matched_ending("alphagadgets.other", ENDINGS) is None
    assert scoring.matched_ending(".zz", ENDINGS) is None


# --------------------------------------------------------------------------- country


def test_country_from_the_domain_ending_needs_a_two_letter_ending_equal_to_the_code() -> None:
    assert scoring.country_match("alphagadgets.zz", ENDINGS, COUNTRY, None) == {"value": True, "how": "cctld"}
    # ".example.test" ends in a long label: not a country ending.
    assert scoring.country_match("alphagadgets.example.test", ENDINGS, COUNTRY, None)["value"] is False
    # A two-letter ending for another country does not match.
    other = {"code": "YY", "name": "Otherland"}
    assert scoring.country_match("alphagadgets.zz", ENDINGS, other, None)["value"] is False


def test_country_from_the_page_address() -> None:
    home = parse_home(fixture_text("home_org_jsonld.html"))
    assert scoring.country_match("alphagadgets.example.test", ENDINGS, COUNTRY, home) == {
        "value": True,
        "how": "address_country",
    }
    wrong = HomeSignals(address_countries=["Elsewhere"])
    assert scoring.country_match("alphagadgets.example.test", ENDINGS, COUNTRY, wrong)["value"] is False


def test_country_from_the_page_locale_region() -> None:
    home = parse_home(fixture_text("home_locale.html"))
    assert scoring.country_match("alphagadgets.example.test", ENDINGS, COUNTRY, home) == {
        "value": True,
        "how": "page_locale",
    }
    # A bare language is not a region.
    assert scoring.country_match("x.example.test", ENDINGS, COUNTRY, HomeSignals(html_lang="en"))["value"] is False


def test_country_not_set_is_never_a_match() -> None:
    assert scoring.country_match("alphagadgets.zz", ENDINGS, None, None) == {"value": False, "how": None}


# --------------------------------------------------------------------------- home page


def test_homepage_match_from_the_organisation_name() -> None:
    home = parse_home(fixture_text("home_org_jsonld.html"))
    assert scoring.homepage_match(home, ["alphagadgets"]) == {"match": True, "via": "org_name", "alias": None}


def test_homepage_match_from_og_site_name() -> None:
    home = parse_home(fixture_text("home_locale.html"))
    assert scoring.homepage_match(home, ["alphagadgets"]) == {"match": True, "via": "og_site_name", "alias": None}


def test_homepage_match_from_a_title_segment() -> None:
    home = parse_home(fixture_text("home_title_segments.html"))
    assert scoring.homepage_match(home, ["alphagadgets"]) == {"match": True, "via": "title", "alias": None}
    assert scoring.homepage_match(home, ["somethingelse"])["match"] is False


def test_a_hyphen_without_spaces_does_not_split_a_title() -> None:
    home = HomeSignals(title="Alpha e-shop")
    assert scoring.homepage_match(home, ["alpha"])["match"] is False
    assert scoring.homepage_match(HomeSignals(title="Welcome - Alpha"), ["alpha"])["match"] is True


def test_homepage_match_without_a_page_or_keys() -> None:
    assert scoring.homepage_match(None, ["alpha"])["match"] is False
    assert scoring.homepage_match(HomeSignals(title="Alpha"), [])["match"] is False


# --------------------------------------------------------------------------- the decision


def _combination(name_ok: bool, country_ok: bool, product_ok: bool) -> dict:
    key = "alphagadgets" if name_ok else "othername"
    ending = ".zz" if country_ok else ".example.test"
    return _evidence(f"{key}{ending}", hits=[dict(HIT)] if product_ok else [])


@pytest.mark.parametrize(("name_ok", "country_ok", "product_ok"), list(itertools.product([True, False], repeat=3)))
def test_auto_accept_truth_table(name_ok: bool, country_ok: bool, product_ok: bool) -> None:
    evidence = _combination(name_ok, country_ok, product_ok)
    assert evidence["name_match"]["exact"] is name_ok
    assert evidence["country_match"]["value"] is country_ok
    if name_ok and country_ok and product_ok:
        expected = scoring.OUTCOME_AUTO
    elif name_ok:
        expected = scoring.OUTCOME_QUEUE
    else:
        expected = scoring.OUTCOME_DROPPED
    assert scoring.decide(evidence) == expected


def test_auto_accept_needs_the_home_page_to_load_and_robots_to_allow() -> None:
    assert scoring.decide(_evidence("alphagadgets.zz", hits=[dict(HIT)])) == scoring.OUTCOME_AUTO
    assert scoring.decide(_evidence("alphagadgets.zz", hits=[dict(HIT)], status=404)) == scoring.OUTCOME_QUEUE
    assert scoring.decide(_evidence("alphagadgets.zz", hits=[dict(HIT)], status=0)) == scoring.OUTCOME_QUEUE
    assert scoring.decide(_evidence("alphagadgets.zz", hits=[dict(HIT)], robots="disallowed")) == scoring.OUTCOME_QUEUE
    assert scoring.decide(_evidence("alphagadgets.zz", hits=[dict(HIT)], robots="unknown")) == scoring.OUTCOME_QUEUE


def test_country_from_the_page_can_stand_in_for_the_ending() -> None:
    home = parse_home(fixture_text("home_org_jsonld.html"))
    evidence = _evidence("alphagadgets.example.test", home=home, hits=[dict(HIT)])
    assert evidence["country_match"]["how"] == "address_country"
    assert scoring.decide(evidence) == scoring.OUTCOME_AUTO


def test_a_rejected_site_is_never_auto_accepted() -> None:
    evidence = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    assert scoring.decide(evidence, rejected=True) == scoring.OUTCOME_REJECTED
    assert scoring.decide(evidence, rejected=True, user_entered=True) == scoring.OUTCOME_REJECTED


def test_a_typed_domain_does_not_override_a_challenge_or_the_provider_host() -> None:
    blocked = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    blocked["blocked_by_site"] = True
    assert scoring.decide(blocked, user_entered=True) == scoring.OUTCOME_BLOCKED
    provider = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    provider["provider_host"] = True
    assert scoring.decide(provider, user_entered=True) == scoring.OUTCOME_DROPPED


def test_a_user_entered_domain_is_confirmed_by_the_user_even_without_evidence() -> None:
    evidence = _evidence("nothing-alike.example.test")
    assert scoring.decide(evidence) == scoring.OUTCOME_DROPPED
    assert scoring.explain(evidence)[1] == scoring.REASON_NO_IDENTITY
    assert scoring.decide(evidence, user_entered=True) == scoring.OUTCOME_USER


def test_already_monitored_is_reported_as_such() -> None:
    evidence = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    assert scoring.decide(evidence, already_monitored=True) == scoring.OUTCOME_MONITORED


def test_the_decision_ignores_any_outcome_written_into_the_evidence() -> None:
    evidence = _evidence("othername.example.test")
    evidence["outcome"] = scoring.OUTCOME_AUTO
    evidence["auto_accept"] = True
    assert scoring.decide(evidence) == scoring.OUTCOME_DROPPED


# --------------------------------------------------------------------------- evidence and ranking


def test_evidence_is_json_and_never_holds_an_email_address() -> None:
    evidence = _evidence(
        "alphagadgets.zz",
        home=parse_home(fixture_text("home_org_jsonld.html")),
        hits=[dict(HIT)],
        sources={scoring.SOURCE_EMAIL, scoring.SOURCE_GUESS},
    )
    blob = json.dumps(evidence)
    assert "@" not in blob
    assert evidence["sources"] == ["email", "guess"]
    assert evidence["ending_match"] == ".zz"
    assert evidence["homepage"]["org_name"] == "Alpha Gadgets"
    assert "home_signals" in evidence


def test_rank_key_orders_name_country_hits_homepage_file_email() -> None:
    strong = _evidence("alphagadgets.zz", hits=[dict(HIT)], sources={scoring.SOURCE_ON_FILE})
    name_only = _evidence("alphagadgets.example.test")
    country_only = _evidence("other.zz")
    nothing = _evidence("other.example.test", sources={scoring.SOURCE_EMAIL})
    ranked = sorted([nothing, country_only, name_only, strong], key=scoring.rank_key)
    assert ranked == [strong, name_only, country_only, nothing]
    two_hits = _evidence("alphagadgets.example.test", hits=[dict(HIT), dict(HIT, rank=2)])
    one_hit = _evidence("alphagadgets.example.test", hits=[dict(HIT)])
    assert scoring.rank_key(two_hits) < scoring.rank_key(one_hit)


def test_normalize_host() -> None:
    assert scoring.normalize_host(" WWW.Alpha.ZZ. ") == "alpha.zz"
    assert scoring.normalize_host("") == ""


def test_a_challenge_page_is_never_auto_accepted() -> None:
    # Name and country ending match: review, labelled, never auto.
    evidence = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    evidence["blocked_by_site"] = True
    outcome, reason = scoring.explain(evidence)
    assert outcome == scoring.OUTCOME_QUEUE
    assert reason == "This site blocks automated checks"
    # No name or no country ending: blocked, not queued.
    for host in ("othername.zz", "alphagadgets.example.test"):
        other = _evidence(host, hits=[dict(HIT)])
        other["blocked_by_site"] = True
        assert scoring.explain(other) == (scoring.OUTCOME_BLOCKED, "This site blocks automated checks")


def test_a_home_page_redirected_to_a_robots_disallowed_path_is_reviewed_when_name_and_ending_match() -> None:
    evidence = _evidence("alphagadgets.zz", status=0)
    evidence["redirect_refusal"] = {"requested": "alphagadgets.zz", "redirected_to_host": "www.alphagadgets.zz", "path": "/blocked"}
    assert scoring.own_site_blocked(evidence) is True
    assert scoring.explain(evidence) == (scoring.OUTCOME_QUEUE, scoring.REASON_BLOCKED)


def test_a_possible_lookalike_is_reviewed_never_auto_and_ranks_below() -> None:
    strong = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    assert scoring.decide(strong) == scoring.OUTCOME_AUTO
    flagged = dict(strong, possible_lookalike={"stronger": "alpha-gadgets.zz"})
    assert scoring.explain(flagged) == (scoring.OUTCOME_QUEUE, "Possible lookalike of alpha-gadgets.zz")
    assert scoring.rank_key(strong) < scoring.rank_key(flagged)


def test_product_search_only_is_another_seller() -> None:
    evidence = _evidence(
        "other.example.test",
        hits=[dict(HIT)],
        sources={scoring.SOURCE_PRODUCT_SEARCH},
    )
    outcome, reason = scoring.explain(evidence)
    assert outcome == scoring.OUTCOME_OTHER_SELLER
    assert reason == scoring.REASON_OTHER_SELLER


def test_product_search_only_without_shop_evidence_is_dropped() -> None:
    """A checked page with neither a Product/Offer nor a parsed price uses the shop drop."""
    bare = _evidence(
        "other.example.test",
        hits=[dict(HIT)],
        sources={scoring.SOURCE_PRODUCT_SEARCH},
    )
    bare["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": False}
    outcome, reason = scoring.explain(bare)
    assert outcome == scoring.OUTCOME_DROPPED
    assert reason == scoring.REASON_NO_SHOP
    priced = _evidence(
        "other.example.test",
        hits=[dict(HIT)],
        sources={scoring.SOURCE_PRODUCT_SEARCH},
    )
    priced["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": True}
    assert scoring.decide(priced) == scoring.OUTCOME_OTHER_SELLER
    offered = _evidence(
        "other.example.test",
        hits=[dict(HIT)],
        sources={scoring.SOURCE_PRODUCT_SEARCH},
    )
    offered["shop"] = {"checked": True, "has_product_or_offer": True, "has_price": False}
    assert scoring.decide(offered) == scoring.OUTCOME_OTHER_SELLER
    unchecked = _evidence(
        "other.example.test",
        hits=[dict(HIT)],
        sources={scoring.SOURCE_PRODUCT_SEARCH},
    )
    unchecked["shop"] = {"checked": False, "has_product_or_offer": False, "has_price": False}
    assert scoring.decide(unchecked) == scoring.OUTCOME_OTHER_SELLER


def test_missing_shop_evidence_never_removes_a_site_that_has_identity() -> None:
    # A retailer home page rarely carries a price or Product markup.
    missing = _evidence("alphagadgets.example.test")
    missing["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": False}
    outcome, reason = scoring.explain(missing)
    assert outcome == scoring.OUTCOME_QUEUE
    assert reason == "The domain name matches this customer"
    assert scoring.decide(missing, user_entered=True) == scoring.OUTCOME_USER
    priced = _evidence("alphagadgets.example.test")
    priced["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": True}
    assert scoring.decide(priced) == scoring.OUTCOME_QUEUE
    searched = _evidence("alphagadgets.example.test", hits=[dict(HIT)])
    searched["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": False}
    assert scoring.decide(searched) == scoring.OUTCOME_QUEUE
    auto = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    auto["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": False}
    assert scoring.decide(auto) == scoring.OUTCOME_AUTO


def test_no_shop_evidence_still_drops_a_site_with_no_identity() -> None:
    stranger = _evidence("unrelated.example.test")
    stranger["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": False}
    assert scoring.explain(stranger) == (scoring.OUTCOME_DROPPED, "no shop evidence")
    seller = _evidence("unrelated.example.test", hits=[dict(HIT)], sources={scoring.SOURCE_PRODUCT_SEARCH})
    seller["shop"] = {"checked": True, "has_product_or_offer": False, "has_price": False}
    assert scoring.explain(seller) == (scoring.OUTCOME_DROPPED, "no shop evidence")


def test_a_domain_that_is_the_start_of_the_name_queues_but_never_auto_saves() -> None:
    assert scoring.leading_keys("Alpha Gadgets") == ["alpha"]
    assert scoring.leading_keys("Alpha") == []
    for host in ("alpha.example.test", "alpha.zz"):
        evidence = _evidence(host, name="Alpha Gadgets", hits=[dict(HIT)])
        assert evidence["name_match"]["exact"] is False
        assert evidence["name_match"]["leading"] is True
        outcome, reason = scoring.explain(evidence)
        assert outcome == scoring.OUTCOME_QUEUE
        assert reason == "The domain name is the start of this customer's name"
    # Whole words only: a prefix of a word is not a leading word.
    assert scoring.name_match("alp.example.test", "Alpha Gadgets", ENDINGS)["leading"] is False
    assert scoring.name_match("gadgets.example.test", "Alpha Gadgets", ENDINGS)["leading"] is False


def test_a_home_page_title_that_is_the_start_of_the_name_gives_identity_for_review() -> None:
    home = HomeSignals(title="Alpha | Laptops and Electronics")
    evidence = _evidence("someothername.example.test", name="Alpha Gadgets", home=home)
    assert evidence["homepage"]["match"] is True
    assert scoring.decide(evidence) == scoring.OUTCOME_QUEUE


def test_the_search_provider_host_is_dropped_even_when_auto_signals_match() -> None:
    evidence = _evidence("alphagadgets.zz", hits=[dict(HIT)])
    evidence["provider_host"] = True
    outcome, reason = scoring.explain(evidence)
    assert outcome == scoring.OUTCOME_DROPPED
    assert reason == scoring.REASON_PROVIDER_HOST


def test_exact_identity_without_one_auto_signal_still_queues() -> None:
    home = parse_home(fixture_text("home_org_jsonld.html"))
    by_page = _evidence("other.example.test", home=home)
    assert by_page["name_match"]["exact"] is False
    assert by_page["homepage"]["match"] is True
    assert scoring.decide(by_page) == scoring.OUTCOME_QUEUE
    on_file = _evidence("other.example.test", sources={scoring.SOURCE_ON_FILE})
    assert scoring.decide(on_file) == scoring.OUTCOME_QUEUE
    by_email = _evidence("other.example.test", sources={scoring.SOURCE_EMAIL})
    assert scoring.decide(by_email) == scoring.OUTCOME_QUEUE


def test_shop_evidence_reads_schema_product_and_a_parsed_price() -> None:
    from app.services.listing_capture.web_discovery.page_facts import shop_evidence_from_html

    empty = shop_evidence_from_html("<html><title>Hello</title></html>")
    assert empty == {"checked": True, "has_product_or_offer": False, "has_price": False}
    page = (
        '<html><head><script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Product","name":"Widget",'
        '"offers":{"@type":"Offer","price":"10.00","priceCurrency":"XXX"}}'
        "</script></head></html>"
    )
    found = shop_evidence_from_html(page)
    assert found["checked"] is True
    assert found["has_product_or_offer"] is True
    assert found["has_price"] is True


def test_a_title_substring_is_not_identity() -> None:
    home = HomeSignals(title="The alphagadgetsoutlet")
    assert scoring.homepage_match(home, ["alphagadgets"])["match"] is False
    evidence = _evidence("other.example.test", home=home)
    assert scoring.decide(evidence) == scoring.OUTCOME_DROPPED

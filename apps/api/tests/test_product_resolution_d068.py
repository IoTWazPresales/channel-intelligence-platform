"""D-068 (Warren 2026-12-07 / 2026-12-10): the product resolution standard, steps 2 to 8.

Pure: a hand-built Product Master index, no database. Product ids echo the job 1712 evidence where
that makes a case easier to recognise (2972 E1504TA-N82B0W, 3033 M515DA-382G3W, 70085 FX608JHI-...).
"""

from __future__ import annotations

from datetime import date

import pytest
from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    ProductResolutionProductRow,
    _product_token_key,
)
from app.services.imports.product_identifier_keys import (
    embedded_codes,
    exact_key,
    is_restricted_circulation_barcode,
    peeled_key,
)
from app.services.imports.product_resolution_standard import (
    MATCH_RESTRICTED_CIRCULATION,
    STATUS_ABSTAINED,
    FLAG_BARCODE_MISSING,
    FLAG_DISAGREES_WITH_BARCODE,
    FLAG_NARROWED_BY_LIFECYCLE,
    FLAG_OUTSIDE_LIFECYCLE,
    MATCH_EMBEDDED,
    MATCH_EXACT,
    MATCH_PEELED,
    RESULT_AMBIGUOUS,
    RESULT_CONFLICT,
    RESULT_RESOLVED,
    RESULT_SUGGESTED,
    RESULT_UNMATCHED,
    SHIPMENT_TIEBREAK_SKIPPED,
    SLOT_ANY,
    SLOT_BARCODE,
    SLOT_CUSTOMER_CODE,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
    SUGGEST_CATALOGUE_BARCODE_DIFFERS,
    SUGGEST_SHORTLIST,
    TIER_BARCODE_DIFFERS,
    _exact_maps,
    apply_customer_memory,
    resolve_product_by_identifiers,
)


def _row(pid: int, *, active: bool = True, status: str | None = "Published", launch=None, retired=None, **kw):
    return ProductResolutionProductRow(
        id=pid, sku=kw.get("sku", f"sku-{pid}"), part_number=kw.get("part_number"),
        sales_model_name=kw.get("sales_model_name"), model_name=kw.get("model_name"),
        marketing_name=kw.get("marketing_name"), ean=kw.get("ean"), upc=kw.get("upc"),
        is_active=active, lifecycle_status=status, launch_date=launch, retired_date=retired,
    )


def _index(rows: list[ProductResolutionProductRow], steward: dict[str, int] | None = None) -> ProductResolutionIndex:
    """The index exactly as the cache builds it: ``_product_token_key`` keys per field."""

    def multi(attr: str) -> dict[str, tuple[int, ...]]:
        out: dict[str, set[int]] = {}
        for r in rows:
            key = _product_token_key(getattr(r, attr))
            if key:
                out.setdefault(key, set()).add(r.id)
        return {k: tuple(sorted(v)) for k, v in out.items()}

    return ProductResolutionIndex(
        sku_to_id={_product_token_key(r.sku): r.id for r in rows if r.sku},
        part_number_to_ids=multi("part_number"),
        sales_model_name_to_ids=multi("sales_model_name"),
        model_name_to_ids=multi("model_name"),
        marketing_name_to_ids=multi("marketing_name"),
        ean_to_ids=multi("ean"),
        upc_to_ids=multi("upc"),
        alias_value_to_ids={},
        products_by_id={r.id: r for r in rows},
        steward_alias_by_key=dict(steward or {}),
    )


CATALOGUE = [
    _row(2972, part_number="90NB1542-M007D0", sales_model_name="E1504TA-N82B0W", model_name="E1504TA",
         ean="4711636287296.0", upc="199291287297.0"),
    _row(3033, part_number="90NB0T41-M00RR0", sales_model_name="M515DA-382G3W", model_name="X515DA",
         ean="4711387154762.0"),
    _row(3811, part_number="90NB17I1-M00T90", sales_model_name="X1504MA-I716512BL0W", model_name="X1504MA"),
    _row(65109, part_number="90NB17I2-M01W10", sales_model_name="X1504MA-I382S0W", model_name="X1504MA"),
    _row(70085, part_number="90NR0NA1-M00LJ0", sales_model_name="FX608JHI-I716512G0W", model_name="FX608JHR",
         ean="4711636577038.0", launch=date(1970, 1, 1), retired=date(1970, 1, 1)),
    # A running change: one barcode on two products (dated), each with its own part number.
    _row(501, part_number="RC-OLD", sales_model_name="RC100-AAAA", ean="4700000000501",
         launch=date(2024, 1, 1), retired=date(2024, 12, 31)),
    _row(502, part_number="RC-NEW", sales_model_name="RC100-BBBB", ean="4700000000501",
         launch=date(2025, 1, 1)),
    # Separator twins: two products whose codes differ only by a separator are ambiguous.
    _row(601, sales_model_name="TW-12"),
    _row(602, sales_model_name="TW12"),
]
IDX = _index(CATALOGUE)


# --------------------------------------------------------------------------- step 2: exact keys


def test_keys_are_lower_case_trimmed_without_excel_suffix_or_separators() -> None:
    assert exact_key("  FX608JHI-I716512G0W ") == "fx608jhii716512g0w"
    assert exact_key("fx608jhi i716512g0w") == exact_key("FX608JHI_I716512G0W") == exact_key("FX608JHI/I716512G0W")
    assert exact_key("4711636287296.0") == "4711636287296"
    assert exact_key(None) == exact_key("nan") == ""


def test_a_code_without_its_separator_matches_the_catalogue_code_exactly() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "FX608JHII716512G0W"})
    assert (m.result, m.product_id, m.tier) == (RESULT_RESOLVED, 70085, "sales_model_name")
    assert m.outcomes[0].match == MATCH_EXACT and m.outcomes[0].key == "fx608jhii716512g0w"


def test_one_final_segment_is_peeled_only_onto_one_full_code_product() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "M515DA-382G3W-BUNDLE"})
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 3033)
    o = m.outcomes[0]
    assert (o.match, o.key, o.peeled_ending) == (MATCH_PEELED, "m515da382g3w", "bundle")
    # The ending is evidence in the stored check.
    assert m.to_json()["outcomes"][0]["peeled_ending"] == "bundle"


def test_a_peel_never_lands_on_a_family_name_and_only_one_segment_is_taken() -> None:
    # "X1504MA" is only a model_name (shared by 3811 and 65109): never a peel target.
    assert resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "X1504MA-NEW"}).result == RESULT_UNMATCHED
    # "M515DA-382G3W-A-B": peeling one segment leaves "M515DA-382G3W-A", which is not in the catalogue.
    assert resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "M515DA-382G3W-A-B"}).result == RESULT_UNMATCHED


def test_a_peeled_base_naming_several_products_is_not_accepted() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "TW-12-DEMO"})
    assert (m.result, m.product_id) == (RESULT_UNMATCHED, None)


def test_the_full_key_is_tried_before_any_peel() -> None:
    idx = _index([_row(1, sales_model_name="FA506NF-58512B0W"), _row(2, part_number="FA506NF")])
    m = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "FA506NF-58512B0W"})
    assert (m.product_id, m.outcomes[0].match) == (1, MATCH_EXACT)


def test_model_codes_inside_long_text_are_found_with_or_without_their_hyphen() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "ASUS TUF FX608JHII716512G0W 16in Grey"})
    assert (m.result, m.product_id, m.outcomes[0].match) == (RESULT_RESOLVED, 70085, MATCH_EMBEDDED)
    held = {"e1504tan82b0w", "m515da382g3w"}.__contains__
    assert embedded_codes("Asus E1504TA-N82B0W laptop", held) == (("e1504tan82b0w", "e1504ta-n82b0w", None),)
    assert embedded_codes("M515DA-382G3W-A-B", held) == ()  # one token: whole or one peel only


@pytest.mark.parametrize("text", ["{}", "Laptop {}", "Laptop ({}), grey", "{} 16in Grey"])
@pytest.mark.parametrize(
    ("code", "product"),
    [
        ("M515DA-382G3W", 1),
        ("M515DA-382G3W-CM", 1),  # one last part
        ("M515DA-382G3W-A-B", None),
        ("CM-M515DA-382G3W", None),
        ("M515DA-382G3W-", 1),
        ("M515DA-382G3W.A.B", None),
        ("M515DA-382G3W,A,B", None),
        ("TWIN123-45678-CM", None),  # without its last part it names two products
        ("TWIN123-45678", None),
    ],
)
def test_other_words_give_a_code_no_more_freedom_than_it_has_alone(text: str, code: str, product: int | None) -> None:
    idx = _index([
        _row(1, sales_model_name="M515DA-382G3W"),
        _row(2, sales_model_name="TWIN123-45678"), _row(3, sales_model_name="TWIN123-45678"),
    ])
    assert resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: text.format(code)}).product_id == product


def test_a_name_of_several_words_drops_its_ending_only_when_no_code_follows() -> None:
    """Distributor files write "KW100 KEYBOARD/GN/US/80-CM"; the ending is an ending, not a second code."""
    idx = _index([
        _row(1, sales_model_name="KW100 KEYBOARD/GN/US/80"),
        _row(2, sales_model_name="X1504ZA-I38512BL0W"), _row(3, sales_model_name="X1504ZA-I38512BL0W"),
        _row(4, sales_model_name="FX608JHII716512G0W"), _row(5, sales_model_name="TUF"),
    ])

    def match(text: str, tie_break=None):
        return resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: text}, tie_break=tie_break)

    m = match("KW100 KEYBOARD/GN/US/80-CM")
    assert (m.product_id, m.outcomes[0].match, m.outcomes[0].peeled_ending) == (1, MATCH_PEELED, "cm")
    # A code after the last "-" is a second code: the first part is not a name with an ending.
    assert match("KW100 KEYBOARD/GN/US/80 - FX608JHII716512G0W").product_id == 4
    assert match("KW100 KEYBOARD/GN/US/80 - TUF").product_id is None
    # Too short to be a code, and part of a name.
    assert match("TUF - gaming bag").product_id is None
    assert match("KW100 KEYBOARD/GN/US-CM").product_id is None
    # Several products: open, and only a tie-break may choose.
    assert match("X1504ZA-I38512BL0W-OPT DEALP2").product_id is None
    asked = []
    match("X1504ZA-I38512BL0W-OPT DEALP2", lambda ids, codes: asked.append((ids, codes)))
    assert asked == [((2, 3), ("x1504za-i38512bl0w",))]


def test_more_than_one_product_on_a_key_is_ambiguous_and_nothing_fuzzy_matches() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "tw 12"})
    assert (m.result, m.suggested_product_ids) == (RESULT_AMBIGUOUS, (601, 602))
    for token in ("FX608JHI-I716512G", "FX608JHI", "E1504TA-N82B0"):
        assert resolve_product_by_identifiers(IDX, {SLOT_PART_NUMBER: token}).product_id is None, token
    assert peeled_key("FX608JHI") is None


# --------------------------------------------------------------------------- step 3: barcode wins


def test_a_unique_barcode_decides_and_every_disagreeing_identifier_is_flagged() -> None:
    m = resolve_product_by_identifiers(
        IDX,
        {SLOT_BARCODE: "4711636287296", SLOT_PART_NUMBER: "90NB0T41-M00RR0", SLOT_SALES_MODEL: "X1504MA",
         SLOT_CUSTOMER_CODE: "ART-1"},
        customer_code_alias=lambda _: 3811,
    )
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 2972)
    flagged = {f["slot"] for f in m.flags if f["code"] == FLAG_DISAGREES_WITH_BARCODE}
    assert flagged == {SLOT_PART_NUMBER, SLOT_SALES_MODEL, SLOT_CUSTOMER_CODE}
    assert all(f["barcode"] == "4711636287296" for f in m.flags)


def test_an_older_single_column_holding_a_barcode_also_wins() -> None:
    m = resolve_product_by_identifiers(
        IDX, [(SLOT_ANY, "4711387154762"), (SLOT_CUSTOMER_CODE, "ART-9")], customer_code_alias=lambda _: 2972
    )
    assert (m.result, m.product_id, m.tier) == (RESULT_RESOLVED, 3033, "barcode_override")


# --------------------------------------------------------------------------- step 4: running change


def test_a_barcode_on_several_products_is_decided_by_the_other_identifiers() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "4700000000501", SLOT_PART_NUMBER: "RC-NEW"})
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 502)


def test_a_running_change_with_no_deciding_identifier_narrows_by_lifecycle_as_of_the_row_date() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "4700000000501"}, as_of=date(2024, 6, 3))
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 501)
    assert m.flags[-1] == {"code": FLAG_NARROWED_BY_LIFECYCLE, "product_id": 501}
    assert m.narrowing["shipment"] == SHIPMENT_TIEBREAK_SKIPPED
    # No row date: both products are current, so the steward gets the shortlist.
    s = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "4700000000501"})
    assert (s.result, s.suggested_product_ids, s.suggestion_reason) == (RESULT_AMBIGUOUS, (501, 502), SUGGEST_SHORTLIST)


# --------------------------------------------------------------------------- step 5: barcode names nothing


def test_identifiers_agreeing_on_a_product_without_a_catalogue_barcode_resolve_it() -> None:
    m = resolve_product_by_identifiers(
        IDX, {SLOT_BARCODE: "4719900012345", SLOT_SALES_MODEL: "X1504MA-I716512BL0W"}
    )
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 3811)
    assert m.flags[0] == {"code": FLAG_BARCODE_MISSING, "barcode": "4719900012345", "product_id": 3811,
                          "catalogue_barcodes": []}


def test_a_product_holding_a_different_catalogue_barcode_is_a_ready_suggestion_not_a_resolution() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "4711000099999", SLOT_SALES_MODEL: "E1504TA-N82B0W"})
    assert (m.result, m.product_id, m.tier) == (RESULT_SUGGESTED, None, TIER_BARCODE_DIFFERS)
    assert (m.suggested_product_ids, m.suggestion_reason) == ((2972,), SUGGEST_CATALOGUE_BARCODE_DIFFERS)
    assert m.flags[0]["catalogue_barcodes"] == ["199291287297", "4711636287296"]
    assert m.to_json()["suggested_product_ids"] == [2972]


def test_an_in_store_barcode_abstains_and_the_agreed_product_resolves() -> None:
    """1712: FX608JHI rows carry 2050002265141, a GS1 restricted-circulation number (in-store);
    70085 holds 4711636577038. The in-store code is no barcode, so step 5 does not apply and the
    sales model loads 70085 (Warren 2026-12-11, D-068 addendum)."""
    m = resolve_product_by_identifiers(
        IDX, {SLOT_BARCODE: "2050002265141", SLOT_SALES_MODEL: "FX608JHII716512G0W"}, as_of=date(2026, 11, 2)
    )
    assert (m.result, m.product_id, m.suggested_product_ids) == (RESULT_RESOLVED, 70085, ())
    assert FLAG_BARCODE_MISSING not in {f["code"] for f in m.flags}
    barcode = next(o for o in m.outcomes if o.slot == SLOT_BARCODE)
    assert (barcode.status, barcode.match, barcode.product_ids) == (
        STATUS_ABSTAINED, MATCH_RESTRICTED_CIRCULATION, ()
    )
    assert m.to_json()["outcomes"][0]["status"] == STATUS_ABSTAINED


def test_restricted_circulation_numbers_are_recognised_by_their_gs1_prefix() -> None:
    restricted = [
        "0212345678905", "0299999999999", "0401234567890", "0499999999999",  # EAN-13 020-029, 040-049
        "2001234567890", "2050002265141", "2999999999999",  # EAN-13 200-299
        "212345678901", "412345678901",  # UPC-A number systems 2 and 4
        "2050002265141.0", " 2050002265141 ", "205-0002-265141",  # Excel suffix, spaces, separators
    ]
    ordinary = [
        "4711636577038", "0123456789012", "0312345678901", "0501234567890", "3001234567890",
        "199291577039", "512345678901", "012345678905", "02050002265141", "2050002265141A",
        "20500", "", None, "FX608JHII716512G0W",
    ]
    assert [t for t in restricted if not is_restricted_circulation_barcode(t)] == []
    assert [t for t in ordinary if is_restricted_circulation_barcode(t)] == []


def test_an_in_store_barcode_alone_is_unmatched_without_a_catalogue_gap_flag() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "2050002265141"})
    assert (m.result, m.product_id, m.flags) == (RESULT_UNMATCHED, None, ())


def test_an_in_store_barcode_never_blocks_and_never_decides() -> None:
    # A catalogue barcode on the row still decides, with the in-store code beside it.
    m = resolve_product_by_identifiers(
        IDX, [(SLOT_BARCODE, "2050002265141"), (SLOT_BARCODE, "4711636287296"), (SLOT_SALES_MODEL, "X1504MA-I716512BL0W")]
    )
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 2972)
    assert m.flags[0]["barcode"] == "4711636287296"
    # Identifiers that disagree are still a conflict, without a catalogue-gap flag.
    c = resolve_product_by_identifiers(
        IDX, [(SLOT_BARCODE, "2050002265141"), (SLOT_PART_NUMBER, "90NB17I1-M00T90"), (SLOT_PART_NUMBER, "90NB17I2-M01W10")]
    )
    assert (c.result, c.flags) == (RESULT_CONFLICT, ())


def test_customer_memory_applies_beside_an_in_store_barcode_but_never_looks_the_code_up() -> None:
    match = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "2050002265141", SLOT_CUSTOMER_CODE: "10328683"})
    pid, check = apply_customer_memory(
        IDX, match, ["2050002265141", "10328683"], _memory({"10328683": 3811}), independent=["10328683"]
    )
    assert (pid, check["tier"]) == (3811, "customer_alias")
    looked_up: list[str] = []

    def memory(token: str) -> int | None:
        looked_up.append(token)
        return 3811

    match = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "2050002265141"})
    assert apply_customer_memory(IDX, match, ["2050002265141"], memory, independent=["2050002265141"])[0] is None
    assert looked_up == []


def test_a_missing_barcode_with_several_products_is_a_shortlist_even_when_lifecycle_picks_one() -> None:
    """Step 5 loads only when the identifiers agree on exactly one product; lifecycle orders the list."""
    idx = _index([
        _row(501, sales_model_name="TWIN-1", launch=date(2024, 1, 1), retired=date(2024, 12, 31)),
        _row(502, sales_model_name="TWIN-1", launch=date(2025, 1, 1)),
    ])
    m = resolve_product_by_identifiers(
        idx, {SLOT_BARCODE: "4719900054321", SLOT_SALES_MODEL: "TWIN-1"}, as_of=date(2025, 6, 1)
    )
    assert (m.result, m.product_id) == (RESULT_AMBIGUOUS, None)
    assert m.suggested_product_ids == (502, 501)  # the product current on the row date first
    assert m.flags[0]["code"] == FLAG_BARCODE_MISSING
    # Without a barcode on the row, lifecycle narrowing still resolves (step 6).
    assert resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "TWIN-1"}, as_of=date(2025, 6, 1)).product_id == 502


def test_an_exact_family_name_on_several_fields_is_unique_only_across_all_of_them() -> None:
    idx = _index([_row(1, model_name="FAMILY7"), _row(2, model_name="FAMILY7"), _row(3, marketing_name="FAMILY7")])
    m = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "FAMILY7"})
    assert (m.result, m.product_id, m.suggested_product_ids) == (RESULT_AMBIGUOUS, None, (1, 2, 3))


def test_two_skus_differing_only_in_case_are_ambiguous_not_unique() -> None:
    idx = _index([_row(1, sku="Ax1"), _row(2, sku="AX1")])
    assert len(idx.sku_to_id) == 1  # the shared index keeps one id per key; the matcher must not
    m = resolve_product_by_identifiers(idx, {SLOT_PART_NUMBER: "ax1"})
    assert (m.result, m.product_id) == (RESULT_AMBIGUOUS, None)


def test_identifiers_that_disagree_with_each_other_are_a_conflict_for_the_steward() -> None:
    # Two part numbers for two products. A part number against a model name is decided since
    # 29 Dec 2026 (test_product_matcher_decisions.py).
    m = resolve_product_by_identifiers(
        IDX, [(SLOT_BARCODE, "4719900012345"), (SLOT_PART_NUMBER, "90NB17I1-M00T90"), (SLOT_PART_NUMBER, "90NB17I2-M01W10")]
    )
    assert (m.result, m.product_id) == (RESULT_CONFLICT, None)
    assert m.flags[0]["code"] == FLAG_BARCODE_MISSING


def test_a_barcode_naming_nothing_with_nothing_else_is_unmatched_and_flagged() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "4719900012345"})
    assert (m.result, m.product_id) == (RESULT_UNMATCHED, None)
    assert m.flags[0]["code"] == FLAG_BARCODE_MISSING


# --------------------------------------------------------------------------- step 6: lifecycle


def test_lifecycle_dates_never_reject_a_single_match() -> None:
    m = resolve_product_by_identifiers(IDX, {SLOT_SALES_MODEL: "FX608JHI-I716512G0W"}, as_of=date(2026, 11, 2))
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 70085)
    assert m.flags[0]["code"] == FLAG_OUTSIDE_LIFECYCLE


def test_a_shortlist_keeps_the_eligible_products_when_several_remain() -> None:
    rows = [_row(1, sales_model_name="DUP"), _row(2, sales_model_name="DUP"), _row(3, sales_model_name="DUP", active=False)]
    m = resolve_product_by_identifiers(_index(rows), {SLOT_SALES_MODEL: "DUP"}, as_of=date(2026, 1, 5))
    assert (m.result, m.suggested_product_ids) == (RESULT_AMBIGUOUS, (1, 2))
    assert m.narrowing["candidates"] == [1, 2, 3]


# --------------------------------------------------------------------------- step 7: memory


def test_a_steward_approved_alias_binds_a_non_barcode_identifier_and_a_barcode_beats_it() -> None:
    idx = _index(CATALOGUE, steward={"vivobook special": 3811, "4711636287296": 65109})
    m = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "Vivobook Special"})
    assert (m.result, m.product_id, m.tier) == (RESULT_RESOLVED, 3811, "steward_alias")
    beaten = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4711636287296", SLOT_SALES_MODEL: "Vivobook Special"})
    assert (beaten.product_id, beaten.flags[0]["code"]) == (2972, FLAG_DISAGREES_WITH_BARCODE)


def _memory(mapping: dict[str, int]):
    return lambda token: mapping.get(token.lower())


def test_customer_memory_replaces_a_lifecycle_guess_and_the_evidence_describes_the_loaded_product() -> None:
    idx = _index([
        _row(501, sales_model_name="TWIN-1", launch=date(2024, 1, 1), retired=date(2024, 12, 31)),
        _row(502, sales_model_name="TWIN-1", launch=date(2025, 1, 1)),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "TWIN-1"}, as_of=date(2025, 6, 1))
    assert (match.product_id, match.tier) == (502, "lifecycle_narrowed")
    pid, check = apply_customer_memory(idx, match, ["TWIN-1"], _memory({"twin-1": 501}), as_of=date(2025, 6, 1))
    assert pid == 501
    assert (check["result"], check["product_id"], check["tier"]) == (RESULT_RESOLVED, 501, "customer_alias")
    assert check["steward_alias"]["catalogue_product_id"] == 502
    # The lifecycle flags now describe 501, the product actually loaded.
    assert [(f["code"], f["product_id"]) for f in check["flags"]] == [(FLAG_OUTSIDE_LIFECYCLE, 501)]


def test_customer_memory_stays_inside_a_running_change_barcode_and_never_beats_a_unique_barcode() -> None:
    idx = _index([
        _row(501, sales_model_name="RC-A", ean="4700000000501", launch=date(2024, 1, 1), retired=date(2024, 12, 31)),
        _row(502, sales_model_name="RC-B", ean="4700000000501", launch=date(2025, 1, 1)),
        _row(503, sales_model_name="OTHER"),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000501"}, as_of=date(2025, 6, 1))
    assert match.product_id == 502
    inside, _ = apply_customer_memory(idx, match, ["ART-1"], _memory({"art-1": 501}), as_of=date(2025, 6, 1))
    assert inside == 501
    outside, check = apply_customer_memory(idx, match, ["ART-1"], _memory({"art-1": 503}), as_of=date(2025, 6, 1))
    assert outside == 502 and check["customer_alias_outside_barcode"][0]["product_id"] == 503
    unique = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000501", SLOT_SALES_MODEL: "RC-B"})
    assert apply_customer_memory(idx, unique, ["ART-1"], _memory({"art-1": 501}))[0] == 502
    # A barcode missing from the catalogue leaves the row to step 5.
    missing = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4719900054321"})
    assert apply_customer_memory(idx, missing, ["ART-1"], _memory({"art-1": 503}))[0] is None


def test_an_alias_outside_the_barcode_products_does_not_veto_the_one_inside() -> None:
    """Re-review: barcode names A and B; aliases name A and C. C is outside the barcode, so A applies."""
    idx = _index([
        _row(501, sales_model_name="RC-A", ean="4700000000501", launch=date(2024, 1, 1), retired=date(2024, 12, 31)),
        _row(502, sales_model_name="RC-B", ean="4700000000501", launch=date(2025, 1, 1)),
        _row(503, sales_model_name="OTHER"),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000501"}, as_of=date(2025, 6, 1))
    pid, check = apply_customer_memory(
        idx, match, ["ART-1", "ART-2"], _memory({"art-1": 501, "art-2": 503}), as_of=date(2025, 6, 1)
    )
    assert pid == 501 and check["customer_alias_outside_barcode"] == [{"token": "ART-2", "product_id": 503}]


def test_a_unique_barcode_records_a_disagreeing_customer_alias_without_applying_it() -> None:
    match = resolve_product_by_identifiers(IDX, {SLOT_BARCODE: "4711636287296"})
    pid, check = apply_customer_memory(IDX, match, ["ART-9", "ART-10"], _memory({"art-9": 3033, "art-10": 3033}))
    assert pid == 2972
    # Every disagreeing token is kept, and each reaches the Product Master worklist as a flag.
    assert check["customer_alias_disagrees_with_barcode"] == [
        {"token": "ART-9", "product_id": 3033}, {"token": "ART-10", "product_id": 3033},
    ]
    disagree = [f for f in check["flags"] if f["code"] == FLAG_DISAGREES_WITH_BARCODE and f.get("token") in ("ART-9", "ART-10")]
    assert len(disagree) == 2 and disagree[0]["barcode"] == "4711636287296"


def test_customer_memory_cannot_restore_a_product_the_rows_other_identifiers_excluded() -> None:
    """Second re-review: barcode names A, B and C; the part number names only A and B. A customer
    alias to C must not load C, because the part number contradicts it."""
    idx = _index([
        _row(601, part_number="PN-AB", ean="4700000000601"),
        _row(602, part_number="PN-AB", ean="4700000000601"),
        _row(603, part_number="PN-C", ean="4700000000601"),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000601", SLOT_PART_NUMBER: "PN-AB"})
    assert match.product_id is None
    pid, check = apply_customer_memory(idx, match, ["ART-C"], _memory({"art-c": 603}))
    assert pid is None and check["customer_alias_outside_barcode"] == [{"token": "ART-C", "product_id": 603}]
    chosen, _ = apply_customer_memory(idx, match, ["ART-A"], _memory({"art-a": 601}))
    assert chosen == 601


def test_a_sales_model_key_held_by_a_full_code_and_a_family_name_is_ambiguous() -> None:
    idx = _index([_row(1, sku="FAMILY7"), _row(2, model_name="FAMILY7")])
    m = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "FAMILY7"})
    assert (m.result, m.suggested_product_ids) == (RESULT_AMBIGUOUS, (1, 2))


def test_customer_memory_does_not_choose_when_the_rows_aliases_disagree() -> None:
    match = resolve_product_by_identifiers(IDX, {SLOT_ANY: "NOPE-1"})
    pid, check = apply_customer_memory(IDX, match, ["A-1", "B-2"], _memory({"a-1": 2972, "b-2": 3033}))
    assert pid is None and {e["product_id"] for e in check["customer_alias_disagrees"]} == {2972, 3033}


def test_the_customers_own_alias_for_a_token_keeps_precedence_over_a_global_steward_alias() -> None:
    """Twins FA608PM (4959, 13394): a DSI steward bound the model to 13394 tenant-wide; this customer's
    steward memory says 4959. The customer's memory is unchanged, so the global alias steps aside."""
    rows = [_row(4959, sales_model_name="FA608PM-91610G0W"), _row(13394, sales_model_name="FA608PM-91610G0W")]
    idx = _index(rows, steward={"fa608pm-91610g0w": 13394})
    without_memory = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "FA608PM-91610G0W"})
    assert (without_memory.product_id, without_memory.tier) == (13394, "steward_alias")
    with_memory = resolve_product_by_identifiers(
        idx, {SLOT_SALES_MODEL: "FA608PM-91610G0W"}, customer_code_alias=lambda t: {"fa608pm-91610g0w": 4959}.get(t.lower())
    )
    # Back to the catalogue (twins: a shortlist); the caller's steward-memory fallback then applies.
    assert (with_memory.result, with_memory.suggested_product_ids) == (RESULT_AMBIGUOUS, (4959, 13394))


def test_the_customer_alias_resolves_the_customers_code_and_loses_to_a_barcode() -> None:
    lookup = {"10289811": 3811}.get
    m = resolve_product_by_identifiers(IDX, {SLOT_CUSTOMER_CODE: "10289811"}, customer_code_alias=lookup)
    assert (m.result, m.product_id, m.tier) == (RESULT_RESOLVED, 3811, "customer_alias")
    m = resolve_product_by_identifiers(
        IDX, {SLOT_BARCODE: "4711636577038", SLOT_CUSTOMER_CODE: "10289811"}, customer_code_alias=lookup
    )
    assert m.product_id == 70085 and m.overridden_slots[0].slot == SLOT_CUSTOMER_CODE


# --------------------------------------------------------------------------- step 8: evidence


def test_every_identifier_is_recorded_with_what_it_matched() -> None:
    check = resolve_product_by_identifiers(
        IDX, {SLOT_BARCODE: "4719900012345", SLOT_SALES_MODEL: "E1504TA-N82B0W", SLOT_PART_NUMBER: "NOPE"}
    ).to_json()
    assert [(o["slot"], o["status"]) for o in check["outcomes"]] == [
        (SLOT_PART_NUMBER, "no_match"), (SLOT_BARCODE, "no_match"), (SLOT_SALES_MODEL, "unique")
    ]
    assert check["outcomes"][2]["match"] == MATCH_EXACT
    assert check["flags"][0]["code"] == FLAG_BARCODE_MISSING


def test_several_tokens_in_one_slot_are_all_considered() -> None:
    m = resolve_product_by_identifiers(IDX, [(SLOT_ANY, "no-such"), (SLOT_ANY, "E1504TA-N82B0W")])
    assert (m.product_id, len(m.outcomes)) == (2972, 2)


def test_exact_maps_are_built_once_per_index_and_never_change_the_index() -> None:
    before = dict(IDX.sales_model_name_to_ids)
    assert _exact_maps(IDX) is _exact_maps(IDX)
    assert IDX.sales_model_name_to_ids == before
    other = _index(CATALOGUE[:1])
    assert _exact_maps(other) is not _exact_maps(IDX)


def test_a_steward_mapping_fallback_rewrites_the_stored_decision() -> None:
    """Second re-review: when a steward's candidate mapping supplies the product, the stored check
    says so; the matcher's own result is kept alongside."""
    from app.services.imports.customer_sell_through import STEWARD_MAPPING_TIER, record_steward_mapping

    out = record_steward_mapping({"result": "unmatched", "tier": None, "suggested_product_ids": [1, 2]}, 7)
    assert (out["result"], out["product_id"], out["tier"]) == ("resolved", 7, STEWARD_MAPPING_TIER)
    assert out["steward_mapping"] == {"product_id": 7, "catalogue_result": "unmatched", "catalogue_tier": None}
    assert "suggested_product_ids" not in out


def test_an_older_layout_payload_barcode_column_is_a_barcode() -> None:
    """Re-review item 3: a payload column headed Barcode/EAN/UPC takes the barcode rules; the mapped
    column and the article stay any-identifier."""
    from app.services.imports.customer_sell_through import older_column_identifiers

    ids = older_column_identifiers(
        "FX608", article_token="ART-1", raw_row_payload={"Barcode": "4719999900017", "Model Name": "FX608"}
    )
    assert ids == [(SLOT_ANY, "FX608"), (SLOT_ANY, "ART-1"), (SLOT_BARCODE, "4719999900017")]
    # A barcode stays a barcode when the mapped column is the barcode column.
    assert older_column_identifiers("4719999900017", raw_row_payload={"EAN": "4719999900017"}) == [
        (SLOT_BARCODE, "4719999900017")
    ]


def test_a_shared_barcode_is_never_its_own_tie_breaker_through_memory() -> None:
    """Third re-review: barcode names twins A and B; a customer alias keyed by that barcode must not
    pick between them (step 4 needs another identifier)."""
    idx = _index([
        _row(701, sales_model_name="TW-A", ean="4700000000701"),
        _row(702, sales_model_name="TW-B", ean="4700000000701"),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000701"})
    assert match.product_id is None
    pid, check = apply_customer_memory(idx, match, ["4700000000701"], _memory({"4700000000701": 702}))
    assert pid is None and "steward_alias" not in check


def test_a_customer_code_disagreement_is_flagged_once() -> None:
    """Third re-review: the slot matcher and memory both see a customer-code alias that disagrees with
    a unique barcode; the worklist gets one flag for it."""
    memory = _memory({"art-9": 3033})
    match = resolve_product_by_identifiers(
        IDX, {SLOT_BARCODE: "4711636287296", SLOT_CUSTOMER_CODE: "ART-9"}, customer_code_alias=memory
    )
    pid, check = apply_customer_memory(IDX, match, ["ART-9"], memory)
    assert pid == 2972
    flags = [f for f in check.get("flags") or () if f["code"] == FLAG_DISAGREES_WITH_BARCODE and f.get("token") == "ART-9"]
    assert len(flags) == 1


def test_a_shortlisted_row_with_conflicting_aliases_puts_every_named_product_before_the_steward() -> None:
    from app.services.imports.cst_mapping_candidates import _collect_identifier_evidence

    ctx: dict = {}
    check = {
        "result": "ambiguous",
        "suggested_product_ids": [1, 2],
        "customer_alias_disagrees": [{"token": "A1", "product_id": 1}, {"token": "C1", "product_id": 3}],
        "outcomes": [],
    }
    _collect_identifier_evidence(ctx, check, {}, "cand")
    assert sorted(ctx["identifier_suggestions"]) == ["1", "2", "3"]


def test_an_article_column_repeating_the_barcode_still_consults_memory() -> None:
    """Fourth re-review: the barcode occurrence is skipped, the customer's own article column is not."""
    idx = _index([
        _row(701, sales_model_name="TW-A", ean="4700000000701"),
        _row(702, sales_model_name="TW-B", ean="4700000000701"),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000701"})
    memory = _memory({"4700000000701": 702})
    assert apply_customer_memory(idx, match, ["4700000000701"], memory)[0] is None
    assert apply_customer_memory(idx, match, ["4700000000701"], memory, independent=["4700000000701"])[0] == 702


def test_distinct_identifiers_with_the_same_key_keep_their_own_flags() -> None:
    """Fourth re-review: the part number "90NB0T41-M00RR0" (catalogue, product 3033) and a customer
    code "90NB0T41M00RR0" aliased to 3033 are two identifiers; each disagreement is flagged."""
    match = resolve_product_by_identifiers(
        IDX, {SLOT_BARCODE: "4711636287296", SLOT_PART_NUMBER: "90NB0T41-M00RR0"}
    )
    assert match.product_id == 2972
    pid, out = apply_customer_memory(IDX, match, ["90NB0T41M00RR0"], _memory({"90nb0t41m00rr0": 3033}))
    assert pid == 2972
    tokens = [f["token"] for f in out["flags"] if f["code"] == FLAG_DISAGREES_WITH_BARCODE]
    assert tokens == ["90NB0T41-M00RR0", "90NB0T41M00RR0"]


def test_a_full_shortlist_keeps_a_product_a_conflicting_alias_names() -> None:
    from app.services.imports import cst_mapping_candidates as cmc

    full = list(range(1, cmc._MAX_EVIDENCE_IDS + 1))
    ctx: dict = {}
    check = {"result": "ambiguous", "suggested_product_ids": full, "outcomes": [],
             "customer_alias_disagrees": [{"token": "A1", "product_id": 1}, {"token": "Z9", "product_id": 999}]}
    cmc._collect_identifier_evidence(ctx, check, {}, "cand")
    assert "999" in ctx["identifier_suggestions"]


def test_memory_eligibility_follows_the_occurrence_not_the_key() -> None:
    """Final check: the barcode "4700000000701" is not looked up through memory even when an
    independent article spells the same key differently; the article is looked up as written."""
    idx = _index([
        _row(701, sales_model_name="TW-A", ean="4700000000701"),
        _row(702, sales_model_name="TW-B", ean="4700000000701"),
    ])
    match = resolve_product_by_identifiers(idx, {SLOT_BARCODE: "4700000000701"})
    asked: list[str] = []

    def memory(token: str) -> int | None:
        asked.append(token)
        return 702 if token == "4700000000701" else None

    pid, _ = apply_customer_memory(idx, match, ["4700000000701"], memory, independent=["470-0000000701"])
    assert pid is None and asked == ["470-0000000701"]


def test_a_contradicting_product_in_the_truncated_tail_is_kept() -> None:
    from app.services.imports import cst_mapping_candidates as cmc

    long = list(range(1, cmc._MAX_EVIDENCE_IDS + 2))
    ctx: dict = {}
    check = {"result": "ambiguous", "suggested_product_ids": long, "outcomes": [],
             "customer_alias_disagrees": [{"token": "A1", "product_id": 1}, {"token": "Z9", "product_id": long[-1]}]}
    cmc._collect_identifier_evidence(ctx, check, {}, "cand")
    assert str(long[-1]) in ctx["identifier_suggestions"]


def test_an_in_store_barcode_never_keys_a_candidate_and_is_never_stored_as_an_alias() -> None:
    """D-068 addendum: the steward candidate is keyed by the next identifier, and every alias
    writer refuses the in-store code before touching the database."""
    from app.services.imports import cst_d1
    from app.services.imports.customer_sell_through import line_primary_token
    from app.services.imports.product_master_gap_resolve import _ensure_product_alias

    line = {"raw_barcode_token": "2050002265141", "raw_sales_model_token": "FX608JHII716512G0W"}
    assert line_primary_token(line) == "FX608JHII716512G0W"
    assert line_primary_token({"raw_barcode_token": "4711636577038", "raw_sales_model_token": "X"}) == "4711636577038"
    assert line_primary_token({"raw_barcode_token": "2050002265141"}) is None

    assert cst_d1.propose_customer_article_alias(
        None, customer_id=1, article_token="2050002265141", product_id=70085  # type: ignore[arg-type]
    ) is None
    out = cst_d1.remember_cst_product_mapping(
        None, customer_id=1, token="2050002265141.0", product_id=70085, valid_from=None, actor="t"  # type: ignore[arg-type]
    )
    assert out["outcome"] == "restricted_circulation_barcode"
    assert _ensure_product_alias(None, "2050002265141", 70085) == (False, False)  # type: ignore[arg-type]


def test_cpor_treats_a_word_without_its_last_part_like_the_code_alone() -> None:
    from app.services.cpor.historical_import.resolve import _product_exact_ids

    idx = _index([_row(1, sales_model_name="M515DA-382G3W"), _row(2, part_number="90NB-0QQ1-M00")])
    for text in ("{}", "Laptop {}"):
        assert _product_exact_ids(idx, text.format("M515DA-382G3W-CM")) == ([1], "trailer_stripped")
        assert _product_exact_ids(idx, text.format("90NB-0QQ1-M00-CM")) == ([2], "inferred_base")


TWO_IN_ONE_TEXT = [
    _row(1, part_number="PART000001", sales_model_name="MODEL123456", retired=date(2024, 6, 30)),
    _row(2, part_number="PART000002", sales_model_name="MODEL987654", launch=date(2024, 7, 1), ean="4711636287296"),
    _row(3, part_number="PART000003", sales_model_name="SERIES-7777777"),
    _row(4, part_number="PART000004", sales_model_name="SERIES-7777777"),
]


@pytest.mark.parametrize(
    "text",
    [
        "MODEL123456 MODEL987654",
        "MODEL123456-CM MODEL987654",  # the last "-" stands in the first word
        "MODEL987654-CM MODEL123456",
        "Laptop MODEL123456, MODEL987654-CM",
    ],
)
@pytest.mark.parametrize("slot", [SLOT_SALES_MODEL, SLOT_PART_NUMBER, SLOT_ANY])
def test_two_codes_of_different_products_in_one_text_are_a_conflict(slot: str, text: str) -> None:
    """Neither the dates nor what the distributor received chooses between them."""
    from app.services.imports.product_resolution_standard import TieBreak

    idx = _index(TWO_IN_ONE_TEXT)
    for tie_break in (None, lambda _ids, _codes: TieBreak(1, "receipts", {})):
        m = resolve_product_by_identifiers(idx, {slot: text}, as_of=date(2024, 9, 1), tie_break=tie_break)
        assert (m.result, m.product_id) == (RESULT_CONFLICT, None)


def test_another_code_of_the_row_still_decides_over_a_text_with_two_codes() -> None:
    idx, text = _index(TWO_IN_ONE_TEXT), "MODEL123456 MODEL987654"
    assert resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: text, SLOT_PART_NUMBER: "PART000001"}).product_id == 1
    assert resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: text, SLOT_BARCODE: "4711636287296"}).product_id == 2


def test_two_codes_in_one_text_that_name_the_same_product_agree() -> None:
    idx = _index(TWO_IN_ONE_TEXT)
    m = resolve_product_by_identifiers(idx, {SLOT_SALES_MODEL: "SERIES-7777777 PART000004"})
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 4)


def test_cpor_shows_both_products_of_a_text_with_two_codes_and_chooses_none() -> None:
    from app.services.cpor.historical_import.resolve import _product_exact_ids

    idx = _index(TWO_IN_ONE_TEXT)
    for text in ("MODEL123456 MODEL987654", "MODEL123456-CM MODEL987654"):
        assert _product_exact_ids(idx, text) == ([1, 2], "inferred_base")  # never applied without a person


def test_a_shared_name_of_several_words_without_its_ending_is_shown_for_a_cpor_case():
    from app.services.cpor.historical_import.resolve import _product_exact_ids

    idx = _index([_row(i, sales_model_name="KW100 KEYBOARD/GN/US/80") for i in (1, 2)])
    assert _product_exact_ids(idx, "KW100 KEYBOARD/GN/US/80-CM") == ([1, 2], "trailer_stripped")

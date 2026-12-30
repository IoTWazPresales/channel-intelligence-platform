"""Warren's decisions of 29 Dec 2026 on the one product matcher (D-068).

2. No barcode decides, the part number names one product and the model name another: the part number.
3. Several products are left and the row names a distributor: what it received, before the dates.
Pure: a hand-built catalogue, no database.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.services.imports import product_resolution_standard as std
from app.services.imports.product_resolution_standard import (
    FLAG_BARCODE_MISSING,
    FLAG_DISAGREES_WITH_BARCODE,
    FLAG_OUTSIDE_LIFECYCLE,
    RESULT_AMBIGUOUS,
    RESULT_CONFLICT,
    RESULT_RESOLVED,
    RESULT_SUGGESTED,
    SLOT_ANY,
    SLOT_BARCODE,
    SLOT_CUSTOMER_CODE,
    SLOT_PART_NUMBER,
    SLOT_SALES_MODEL,
    apply_customer_memory,
    resolve_product_by_identifiers,
)
from tests.test_product_resolution_d068 import _index, _row

ROWS = [
    _row(1, part_number="PN-0001-AA", sales_model_name="ALPHA-1000"),
    _row(2, part_number="PN-0002-BB", sales_model_name="BRAVO-2000"),
    _row(3, part_number="PN-0003-CC", sales_model_name="CHARLIE-3000", ean="4711000000033"),
    # Two versions of one model: the older one retired in 2024.
    _row(11, part_number="PN-0011-OLD", sales_model_name="TWIN-7000", retired=date(2024, 6, 30)),
    _row(12, part_number="PN-0012-NEW", sales_model_name="TWIN-7000", launch=date(2024, 7, 1)),
    # Two versions that share a barcode.
    _row(21, part_number="PN-0021-AA", sales_model_name="SHARE-1", ean="4711000000217"),
    _row(22, part_number="PN-0022-BB", sales_model_name="SHARE-2", ean="4711000000217"),
]
IDX = _index(ROWS)
FLAG = "part_number_over_model"


def _match(ids, **kw):
    return resolve_product_by_identifiers(kw.pop("idx", IDX), ids, **kw)


# --------------------------------------------------------------------------- decision 2


@pytest.mark.parametrize("slots", [(SLOT_PART_NUMBER, SLOT_SALES_MODEL), (SLOT_ANY, SLOT_ANY)])
def test_the_part_number_wins_over_a_model_of_another_product_and_the_row_shows_both(slots) -> None:
    m = _match([(slots[0], "PN-0001-AA"), (slots[1], "BRAVO-2000")])
    assert (m.result, m.product_id, m.decided_by) == (RESULT_RESOLVED, 1, FLAG)
    assert m.flags == ({
        "code": FLAG, "product_id": 1, "part_number": "PN-0001-AA",
        "slot": slots[1], "token": "BRAVO-2000", "product_ids": [2],
    },)
    assert m.to_json()["decided_by"] == FLAG


def test_the_part_number_wins_over_a_model_of_several_other_products() -> None:
    m = _match({SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "TWIN-7000"})
    assert (m.product_id, m.decided_by) == (1, FLAG)
    assert m.flags[0]["product_ids"] == [11, 12]


def test_a_link_saved_on_the_model_does_not_override_the_part_number_and_still_serves_a_model_only_row() -> None:
    idx = _index(ROWS, steward={"house-name": 2, "alpha-1000": 2})
    m = _match({SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "HOUSE-NAME"}, idx=idx)
    assert (m.product_id, m.decided_by) == (1, FLAG)
    assert _match({SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "ALPHA-1000"}, idx=idx).product_id == 1
    alone = _match({SLOT_SALES_MODEL: "HOUSE-NAME"}, idx=idx)
    assert (alone.product_id, alone.decided_by) == (2, "saved_link")


def test_a_link_saved_on_the_part_number_itself_comes_first() -> None:
    idx = _index(ROWS, steward={"pn-0001-aa": 3})
    m = _match({SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "BRAVO-2000"}, idx=idx)
    assert (m.product_id, m.decided_by) == (3, FLAG)
    # Also in one mixed column, where the catalogue says the code is a part number.
    assert _match([(SLOT_ANY, "PN-0001-AA"), (SLOT_ANY, "BRAVO-2000")], idx=idx).product_id == 3


def test_a_barcode_that_names_one_product_still_wins_over_the_part_number() -> None:
    m = _match({SLOT_BARCODE: "4711000000033", SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "BRAVO-2000"})
    assert (m.product_id, m.decided_by) == (3, "barcode")
    assert {f["code"] for f in m.flags} == {FLAG_DISAGREES_WITH_BARCODE}


def test_a_barcode_outside_the_catalogue_keeps_its_rule_after_the_part_number_decided() -> None:
    ids = {SLOT_BARCODE: "4719999999999", SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "BRAVO-2000"}
    m = _match(ids)
    assert (m.result, m.product_id) == (RESULT_RESOLVED, 1)
    assert {f["code"] for f in m.flags} == {FLAG, FLAG_BARCODE_MISSING}
    m = _match({**ids, SLOT_PART_NUMBER: "PN-0003-CC"})  # this product has another barcode
    assert (m.result, m.product_id, m.suggested_product_ids) == (RESULT_SUGGESTED, None, (3,))


def test_a_shared_barcode_leaves_the_part_number_to_decide_among_its_products() -> None:
    m = _match({SLOT_BARCODE: "4711000000217", SLOT_PART_NUMBER: "PN-0021-AA", SLOT_SALES_MODEL: "SHARE-2"})
    assert (m.product_id, m.decided_by) == (21, FLAG)


def test_two_part_numbers_or_a_customers_own_article_link_still_leave_the_row_open() -> None:
    two = _match([(SLOT_PART_NUMBER, "PN-0001-AA"), (SLOT_PART_NUMBER, "PN-0002-BB"), (SLOT_SALES_MODEL, "CHARLIE-3000")])
    assert (two.result, two.product_id) == (RESULT_CONFLICT, None)
    ids = {SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "BRAVO-2000", SLOT_CUSTOMER_CODE: "ART-9"}
    assert _match(ids, customer_code_alias=lambda t: {"ART-9": 3}.get(t)).product_id is None
    assert _match(ids, customer_code_alias=lambda t: {"ART-9": 1}.get(t)).product_id == 1


def test_customer_memory_on_the_article_keeps_the_row_open_and_on_the_model_does_not_override() -> None:
    m = _match([(SLOT_ANY, "PN-0001-AA"), (SLOT_ANY, "BRAVO-2000"), (SLOT_ANY, "ART-9")])
    assert m.product_id == 1
    tokens = ["PN-0001-AA", "BRAVO-2000", "ART-9"]
    pid, check = apply_customer_memory(IDX, m, tokens, {"ART-9": 3}.get)
    assert (pid, check["result"]) == (None, RESULT_CONFLICT)
    assert check["customer_alias_disagrees_with_part_number"] == [{"token": "ART-9", "product_id": 3}]
    pid, check = apply_customer_memory(IDX, m, tokens, {"BRAVO-2000": 3}.get)
    assert (pid, check["decided_by"]) == (1, FLAG)


def test_an_ambiguous_part_number_does_not_win() -> None:
    idx = _index([*ROWS, _row(4, part_number="PN-0001-AA", sales_model_name="DELTA-4000")])
    m = _match({SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "BRAVO-2000"}, idx=idx)
    assert (m.result, m.product_id) == (RESULT_CONFLICT, None)


# --------------------------------------------------------------------------- decision 3


def _received(pid, seen=None):
    def tie_break(ids, codes):
        if seen is not None:
            seen.append((ids, codes))
        return std.TieBreak(pid, "distributor_received", {"why": "test"}) if pid else None

    return tie_break


def test_what_the_distributor_received_comes_before_the_catalogue_dates() -> None:
    day = date(2024, 9, 1)  # the dates alone say 12
    assert _match({SLOT_SALES_MODEL: "TWIN-7000"}, as_of=day).product_id == 12
    seen: list = []
    m = _match({SLOT_SALES_MODEL: "TWIN-7000"}, as_of=day, tie_break=_received(11, seen))
    assert (m.result, m.product_id, m.tier, m.decided_by) == (RESULT_RESOLVED, 11, "tie_break", "distributor_received")
    assert seen == [((11, 12), ("TWIN-7000",))]
    assert m.narrowing["shipment"] == "distributor_received" and m.narrowing["tie_break"] == {"why": "test"}
    # It is outside its dates, so the row says so.
    assert [f["code"] for f in m.flags] == [FLAG_OUTSIDE_LIFECYCLE]


def test_the_dates_decide_when_the_tie_break_cannot() -> None:
    m = _match({SLOT_SALES_MODEL: "TWIN-7000"}, as_of=date(2024, 9, 1), tie_break=_received(None))
    assert (m.product_id, m.decided_by, m.narrowing["shipment"]) == (12, "catalogue_dates", "undecided")


def test_a_tie_break_outside_the_products_left_is_not_taken() -> None:
    m = _match({SLOT_SALES_MODEL: "TWIN-7000"}, tie_break=_received(1))
    assert (m.result, m.product_id, m.suggested_product_ids) == (RESULT_AMBIGUOUS, None, (11, 12))


def test_the_tie_break_is_not_asked_when_one_product_is_named() -> None:
    seen: list = []
    assert _match({SLOT_PART_NUMBER: "PN-0011-OLD", SLOT_SALES_MODEL: "TWIN-7000"}, tie_break=_received(12, seen)).product_id == 11
    assert _match({SLOT_PART_NUMBER: "PN-0001-AA", SLOT_SALES_MODEL: "TWIN-7000"}, tie_break=_received(12, seen)).product_id == 1
    assert seen == []


def test_an_ending_may_be_dropped_before_the_tie_break_but_only_the_tie_break_may_then_choose() -> None:
    day = date(2024, 9, 1)
    ids = {SLOT_SALES_MODEL: "TWIN-7000-SHOP"}
    assert _match(ids, as_of=day).product_id is None  # several without the ending: never by the dates
    held = _match(ids, as_of=day, tie_break=_received(None))
    assert (held.result, held.product_id, held.suggested_product_ids) == (RESULT_AMBIGUOUS, None, (11, 12))
    seen: list = []
    m = _match(ids, as_of=day, tie_break=_received(12, seen))
    assert (m.product_id, m.decided_by) == (12, "distributor_received")
    assert seen == [((11, 12), ("twin-7000",))] and m.narrowing["without_ending"] == ["twin-7000"]


# --------------------------------------------------------------------------- what decided


@pytest.mark.parametrize(
    ("ids", "decided_by"),
    [
        ({SLOT_BARCODE: "4711000000033"}, "barcode"),
        ({SLOT_PART_NUMBER: "PN-0001-AA"}, "identifiers"),
        ({SLOT_SALES_MODEL: "alpha 1000"}, "identifiers"),
        ({SLOT_SALES_MODEL: "nothing"}, None),
    ],
)
def test_every_decision_names_its_step(ids, decided_by) -> None:
    m = _match(ids)
    assert m.decided_by == decided_by and m.to_json().get("decided_by") == decided_by


def test_a_code_inside_text_needs_no_brand_pattern() -> None:
    idx = _index([_row(31, part_number="77-0042-XK19", sales_model_name="Q7/88-ZEBRA42")])
    assert _match({SLOT_SALES_MODEL: "Display unit 77-0042-XK19 (black)"}, idx=idx).product_id == 31
    assert _match({SLOT_SALES_MODEL: "Display Q7/88-ZEBRA42, black"}, idx=idx).product_id == 31
    assert _match({SLOT_SALES_MODEL: "Display 77-0042 black"}, idx=idx).product_id is None  # part of a code

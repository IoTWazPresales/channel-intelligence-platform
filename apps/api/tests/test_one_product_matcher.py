"""Every importer turns a code into a product through the one product matcher (D-068, BACKLOG-302).

Each importer that switched gets the same rows: a barcode, a part number, a model only, two codes
that disagree, and several versions. Pure: a hand-built catalogue, no database.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pytest

from tests.test_product_resolution_d068 import _index, _row

CATALOGUE = [
    _row(1, part_number="PN-0001-AA", sales_model_name="ALPHA-1000", ean="4711000000019"),
    _row(2, part_number="PN-0002-BB", sales_model_name="BRAVO-2000", upc="199000000027"),
    _row(3, part_number="PN-0003-CC-", sales_model_name="CHARLIE-3000"),  # a stray dash in the catalogue
    _row(4, part_number="PN-0004-DD", sales_model_name="DELTA-4000", retired=date(2020, 1, 1)),
    _row(11, part_number="PN-0011-OLD", sales_model_name="TWIN-7000", retired=date(2024, 6, 30)),
    _row(12, part_number="PN-0012-NEW", sales_model_name="TWIN-7000", launch=date(2024, 7, 1)),
    _row(13, part_number="PN-0013-X", sales_model_name="SAME-8000"),
    _row(14, part_number="PN-0014-X", sales_model_name="SAME-8000"),
]
#: A link a person saved on a model name, and one on a part number.
LINKS = {"house-name": 2, "old-part-77": 1}
IDX = _index(CATALOGUE, steward=LINKS)
DAY = date(2024, 9, 1)

#: name -> (codes it can carry, the importer's own function as ``f(part, barcode, model, day)``)
Match = Callable[[str | None, str | None, str | None, date | None], int | None]


def _shipments(part, barcode, model, day):
    from app.services.imports.shipment_evidence_import import resolve_product_for_evidence

    return resolve_product_for_evidence(
        IDX, item_code=part, ean_code=barcode, upc_code=None, sales_model_name=model, evidence_date=day
    )[0]


IMPORTERS: dict[str, tuple[set[str], Match]] = {
    "shipments": ({"part", "barcode", "model", "date"}, _shipments),
}

#: (what it shows, needs, part, barcode, model, product)
ROWS = [
    ("barcode", {"barcode"}, None, "4711000000019", None, 1),
    ("a UPC with Excel's .0", {"barcode"}, None, "199000000027.0", None, 2),
    ("part number", {"part"}, "PN-0001-AA", None, None, 1),
    ("part number without its dashes", {"part"}, "PN0003CC", None, None, 3),
    ("part number retired long ago", {"part"}, "PN-0004-DD", None, None, 4),
    ("part number a person linked", {"part"}, "OLD-PART-77", None, None, 1),
    ("model only", {"model"}, None, None, "ALPHA-1000", 1),
    ("model with an ending", {"model"}, None, None, "ALPHA-1000-SHOP", 1),
    ("model a person linked", {"model"}, None, None, "HOUSE-NAME", 2),
    ("barcode against the other codes", {"part", "barcode", "model"}, "PN-0002-BB", "4711000000019", "CHARLIE-3000", 1),
    ("part number against the model", {"part", "model"}, "PN-0001-AA", None, "BRAVO-2000", 1),
    ("part number against a linked model", {"part", "model"}, "PN-0001-AA", None, "HOUSE-NAME", 1),
    ("two versions, one valid on the date", {"model", "date"}, None, None, "TWIN-7000", 12),
    ("two versions, no way to choose", {"model"}, None, None, "SAME-8000", None),
    ("two versions, the part number says which", {"part", "model"}, "PN-0011-OLD", None, "TWIN-7000", 11),
    ("part of a code", {"model"}, None, None, "ALPHA", None),
    ("nothing the catalogue holds", {"model"}, None, None, "ZULU-9", None),
]


@pytest.mark.parametrize(
    ("importer", "row"),
    [(name, row) for name, (can, _f) in IMPORTERS.items() for row in ROWS if row[1] <= can],
    ids=lambda v: v if isinstance(v, str) else v[0],
)
def test_every_importer_gives_the_product_of_the_one_matcher(importer: str, row) -> None:
    _name, _needs, part, barcode, model, expected = row
    match = IMPORTERS[importer][1]
    assert match(part, barcode, model, DAY) == expected
    assert match(part, barcode, model, DAY) == expected  # the same row twice: the same product


def test_a_shipment_line_says_in_plain_words_that_the_part_number_decided() -> None:
    from app.services.imports.shipment_evidence_import import resolve_product_for_evidence

    pid, status, token, detail = resolve_product_for_evidence(
        IDX, item_code="PN-0001-AA", ean_code=None, upc_code=None, sales_model_name="BRAVO-2000", evidence_date=DAY
    )
    assert (pid, status, token) == (1, "resolved_unique", "PN-0001-AA")
    assert detail == (
        "Matched on the part number. The model name points to another product. "
        "Part number PN-0001-AA: PN-0001-AA. Model name BRAVO-2000: PN-0002-BB."
    )
    *_, detail = resolve_product_for_evidence(
        IDX, item_code="PN-0001-AA", ean_code=None, upc_code=None, sales_model_name=None, evidence_date=DAY
    )
    assert detail == "product_resolved_part_number"

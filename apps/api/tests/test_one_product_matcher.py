"""Every importer turns a code into a product through the one product matcher (D-068, BACKLOG-302).

Each importer that switched gets the same rows: a barcode, a part number, a model only, two codes
that disagree, and several versions. Pure: a hand-built catalogue, no database.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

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


def _lineup_file(part, barcode, model, day):
    from app.services.commercial_planner.lineup_case_parser import _parse_file_to_row_dicts

    content = f"SKU,Part Number,Model,Qty\n,{part or ''},{model or ''},5\n".encode()
    rows, *_ = _parse_file_to_row_dicts(
        "lineup.csv", content, product_index=IDX, customer_map={}, distributor_map={}, period_start=day
    )
    return rows[0]["product_id"]


def _lineup_bulk_preview(part, barcode, model, day):
    from app.services.commercial_planner.lineup_business_unit_resolution import (
        LineupRowProductTokens,
        resolve_row_product_id,
    )

    return resolve_row_product_id(IDX, LineupRowProductTokens(None, part, model), as_of=day)


def _claim_file(part, barcode, model, day):
    from app.services.cpor.claim_evidence import resolve_claim_product_id

    return resolve_claim_product_id(IDX, item_code=part, ean=barcode, sales_model=model, as_of=day)[0]


def _costs(part, barcode, model, day):
    from app.services.commercial_planner.sku_economics_import import resolve_product_id

    return resolve_product_id({"sku": "", "part_number": part or "", "sales_model": model or ""}, IDX)[0]


def _article_list(part, barcode, model, day):
    from app.services.imports.cst_article_alias_import import alias_model_product

    return alias_model_product(IDX, model).product_id


def _catalogue_gap(part, barcode, model, day):
    from unittest.mock import MagicMock, patch

    from app.services.imports import product_master_gap_resolve as gap

    with patch.object(gap, "get_product_resolution_index", return_value=IDX):
        return gap.match_token_to_product(MagicMock(), part or barcode or model).get("product_id")


def _sku_only(part, barcode, model, day):
    from app.services.imports.product_code_lookup import product_id_for_code

    return product_id_for_code(IDX, part or barcode or model)[0]


def _distributor_sales(part, barcode, model, day):
    from app.services.imports.dsi_product_match import DsiProductMatchContext

    codes = [c for c in (part, barcode, model) if c]
    return DsiProductMatchContext(index=IDX).resolve(
        codes[0], codes[1] if len(codes) > 1 else None, evidence_date=day, distributor_id=None
    ).product_id


IMPORTERS: dict[str, tuple[set[str], Match]] = {
    "shipments": ({"part", "barcode", "model", "date"}, _shipments),
    "line-ups (file and saved rows)": ({"part", "model", "date"}, _lineup_file),
    "line-ups (bulk preview)": ({"part", "model", "date"}, _lineup_bulk_preview),
    "customer claim files": ({"part", "barcode", "model", "date"}, _claim_file),
    "distributor sales and stock": ({"part", "model", "date"}, _distributor_sales),
    "costs": ({"part", "model"}, _costs),
    "article links and periods": ({"model"}, _article_list),
    "catalogue gaps": ({"one code"}, _catalogue_gap),
    "SKU-only uploads and hand entry": ({"one code"}, _sku_only),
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


#: A distributor's columns do not say which one holds the part number. A name the catalogue does not
#: hold, with a link a person saved, may be either: when it disagrees with the other code, a person chooses.
LEFT_TO_A_PERSON = {("distributor sales and stock", "part number against a linked model")}


@pytest.mark.parametrize(
    ("importer", "row"),
    [(name, row) for name, (can, _f) in IMPORTERS.items() for row in ROWS
     if row[1] <= can or (can == {"one code"} and len(row[1]) == 1)],
    ids=lambda v: v if isinstance(v, str) else v[0],
)
def test_every_importer_gives_the_product_of_the_one_matcher(importer: str, row) -> None:
    _name, _needs, part, barcode, model, expected = row
    match = IMPORTERS[importer][1]
    if (importer, _name) in LEFT_TO_A_PERSON:
        expected = None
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


def test_a_lineup_row_carries_the_flag_and_the_note() -> None:
    from app.services.commercial_planner.lineup_case_parser import _parse_file_to_row_dicts

    content = b"Part Number,Model,Qty\nPN-0001-AA,BRAVO-2000,5\nPN-0001-AA,ALPHA-1000,5\n,SAME-8000,5\n"
    rows, *_ = _parse_file_to_row_dicts(
        "lineup.csv", content, product_index=IDX, customer_map={}, distributor_map={}, period_start=DAY
    )
    assert [r["product_id"] for r in rows] == [1, 1, None]
    assert [r["diagnostic_codes"] for r in rows] == [["part_number_over_model"], [], ["unresolved_product"]]
    notes = [r["raw_row_payload"]["product_match"]["note"] for r in rows]
    assert notes[0].startswith("Matched on the part number. The model name points to another product.")
    assert notes[1] is None
    assert notes[2] == "Several products fit: PN-0013-X, PN-0014-X."


def test_the_month_columns_date_a_lineup_when_the_case_has_no_period() -> None:
    from app.services.commercial_planner.lineup_case_parser import _parse_file_to_row_dicts

    def product(label: str) -> int | None:
        rows, *_ = _parse_file_to_row_dicts(
            "lineup.csv", b"Model,Qty\nTWIN-7000,5\n", product_index=IDX,
            customer_map={}, distributor_map={}, period_label=label,
        )
        return rows[0]["product_id"]

    assert (product("Q1 2024"), product("Q4 2024")) == (11, 12)


APP = Path(__file__).resolve().parents[1] / "app"
#: Reading the catalogue by code: the maps of the loaded index, or a query on a code column.
OWN_LOOKUP = re.compile(
    r"\.(?:sku_to_id|(?:part_number|sales_model_name|model_name|marketing_name|ean|upc|alias_value)_to_ids|steward_alias_by_key)\b"
    r"|DimProduct\.(?:sku|part_number|ean|upc|sales_model_name|model_name|marketing_name)\)*\s*(?:==|\.in_\()"
)
#: The files that read the catalogue by code themselves: how often, and why each may.
MAY_READ_CODES: dict[str, tuple[int, str]] = {
    "services/imports/product_resolution_standard.py": (8, "the one matcher"),
    "services/cpor/historical_import/product_evidence.py": (1, "shows a saved link next to a suggestion; a person chooses"),
    "services/cpor/historical_import/resolve.py": (4, "suggestions for a person, and why one was made"),
    "services/imports/ai_resolver_wiring.py": (2, "the products an AI answer may choose from; the answer is a suggestion"),
    "services/imports/cst_candidate_suggestions.py": (2, "suggestions for a person"),
    "services/imports/customer_sell_through.py": (2, "the products an AI answer may choose from"),
    "services/imports/pm_staging.py": (1, "the Product Master import writes the catalogue itself"),
    "services/imports/product_master_workflow.py": (2, "the Product Master import writes the catalogue itself"),
    "api/v1/endpoints/products.py": (1, "a person edits the catalogue itself"),
    "services/pricing_unknown_sku.py": (1, "no caller: pricing writes are retired"),
}


def _own_lookups(root: Path) -> Counter:
    found = {
        p.relative_to(root).as_posix(): len(OWN_LOOKUP.findall(p.read_text(encoding="utf-8"))) for p in root.rglob("*.py")
    }
    return Counter({path: n for path, n in found.items() if n})


def test_no_importer_looks_a_product_up_itself() -> None:
    assert dict(_own_lookups(APP)) == {path: n for path, (n, _why) in MAY_READ_CODES.items()}, (
        "Use product_resolution_standard.resolve_product_by_identifiers (or product_code_lookup for one code)."
    )


@pytest.mark.parametrize(
    "line",
    ["pid = idx.sku_to_id.get(key)", "ids = idx.ean_to_ids[key]", "select(DimProduct.id).where(DimProduct.sku == code)",
     "q.where(func.lower(DimProduct.part_number) == code)", "q.where(DimProduct.ean.in_(codes))"],
)
def test_the_check_sees_a_lookup_of_its_own(tmp_path: Path, line: str) -> None:
    (tmp_path / "new_import.py").write_text(line, encoding="utf-8")
    assert _own_lookups(tmp_path) == {"new_import.py": 1}

"""Pure check (no database): the Import Centre draft choice parses the two-sheet fixture exactly as the profile does.

Usage: python scripts/ops/cpor_ic_choice_parity.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
API = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, API)
sys.path.insert(0, os.path.join(API, "tests"))

from test_cpor_historical_import_h1 import _build_fixture_workbook  # noqa: E402

from app.services.cpor.historical_import import asus_default_profile_dict, parse_historical_workbook  # noqa: E402
from app.services.cpor.historical_import.parser import read_historical_headers  # noqa: E402
from app.services.cpor.historical_import.profile_defaults import normalize_header  # noqa: E402
from app.services.cpor.import_column_choice import draft_from_profile, profile_with_column_choice  # noqa: E402

data = _build_fixture_workbook()
profile = asus_default_profile_dict()
headers: list[str] = []
for sheet in read_historical_headers(data, profile=profile):
    for h in sheet.get("headers") or []:
        if h not in headers:
            headers.append(h)
draft = draft_from_profile(headers, profile["column_map_json"], normalize_header)
by_profile = parse_historical_workbook(data, profile=profile)["rows"]
by_choice = parse_historical_workbook(data, profile=profile_with_column_choice(profile, draft))["rows"]
keys = sorted({k for r in by_profile for k in r} - {"raw_source_row"})
diffs = [
    (i, k, a.get(k), b.get(k))
    for i, (a, b) in enumerate(zip(by_profile, by_choice))
    for k in keys
    if a.get(k) != b.get(k)
]
print("rows", len(by_profile), len(by_choice), "differences", len(diffs))
for d in diffs[:20]:
    print("  ", d)
print("cost_basis per row:", [r.get("cost_basis") for r in by_choice])

"""Where every row of a payment file goes. The groups together are the file, per currency."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

#: Each row is in exactly one. The last two were never a payment of their own.
GROUPS = ("with_case", "new_case", "without_case", "ignored", "no_case_id", "repeated")
#: Only when there are such rows: they wait for a person, or a person said they are not the payment.
CHECKED = ("to_check", "not_used")


def account_for_payments(
    rows: Iterable[Any], groups: Mapping[int, str], left_out: Mapping[str, Any] | None, own_currency: str
) -> dict[str, dict[str, Any]]:
    """Per group and for the whole file: rows, case codes and the amount per currency. A row without
    a currency counts in the tenant's own, as it is stored."""
    count: dict[str, int] = defaultdict(int)
    codes: dict[str, set[str]] = defaultdict(set)
    amounts: dict[str, dict[str, float]] = {g: defaultdict(float) for g in (*GROUPS, *CHECKED, "file")}
    for row in rows:
        currency = (row.currency_code or "").strip().upper() or own_currency
        for g in (groups[int(row.id)], "file"):
            count[g] += 1
            codes[g].add((row.external_case_code or "").strip())
            amounts[g][currency] += float(row.amount or 0)
    for g, said in (left_out or {}).items():
        for name in (g, "file"):
            count[name] += int(said.get("rows") or 0)
            for currency, amount in (said.get("amounts") or {}).items():
                amounts[name][currency or own_currency] += float(amount or 0)
    return {
        g: {
            "rows": count[g],
            "cases": len(codes[g] - {""}),
            "amounts": {c: round(v, 4) for c, v in sorted(amounts[g].items())},
        }
        for g in (*GROUPS, *(c for c in CHECKED if count[c]), "file")
    }

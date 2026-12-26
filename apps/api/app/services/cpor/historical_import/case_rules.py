"""Rules that turn the file rows of one historical case into one case and its lines.

Pure functions, no database. Validate, the job summary and apply all use them, so what the
screen says and what apply does cannot differ. Rows are staging ORM rows or parsed dicts.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Callable, Iterable

from app.utils.json_safe import to_jsonable

CANCELLED = "cancelled"
# Least finished first (``lifecycle.LIFECYCLE_TRANSITIONS`` order, without the side exits).
STATUS_ORDER = ("draft", "proposed", "approved", "active", "ended", "settled")

_MONEY = Decimal("0.0001")
RATE = Decimal("0.000001")

# Rows become one line only when every one of these is the same (with the line key).
COMPARE_FIELDS: tuple[tuple[str, str], ...] = (
    ("window_end", "end date"),
    ("srp", "SRP"),
    ("dealer_margin_pct", "dealer margin"),
    ("cost_basis", "cost"),
    ("support_unit", "support per unit"),
    ("dealer_price", "dealer price"),
    ("vat_rate", "VAT rate"),
    ("channel", "channel"),
)
SUM_FIELDS = (
    "estimate_qty",
    "result_qty",
    "soh_snapshot",
    "ttl_support",
    "ttl_support_usd",
    "ttl_result",
    "ttl_result_usd",
)
_ROW_FIELDS = (
    "case_name",
    "promotion_type_raw",
    "status_raw",
    "lifecycle_status",
    "channel",
    "customer_token",
    "distributor_token",
    "sales_model_token",
    "pod_quarter",
    "window_start",
    "window_end",
    "srp",
    "vat_rate",
    "dealer_margin_pct",
    "cost_basis",
    "dealer_price",
    "support_unit",
    "support_usd",
    "roe_snapshot",
    *SUM_FIELDS,
    "remark",
)

NOT_IN_FILE_KEY = "not_in_file"
SOURCE_ROWS_KEY = "source_rows"
FILE_RATE_KEY = "file_rate"


def get(row: Any, name: str) -> Any:
    return row.get(name) if isinstance(row, dict) else getattr(row, name, None)


def number(value: Any, places: Decimal = _MONEY) -> Decimal | None:
    """The value as the database stores it, or None. Never a made-up zero."""
    if value is None:
        return None
    return Decimal(str(value)).quantize(places)


def text_or_none(value: Any) -> str | None:
    s = str(value).strip() if value is not None else ""
    return s or None


# --- row order ---------------------------------------------------------------


def in_workbook_order(rows: Iterable[Any], sheet_order: list[str] | None = None) -> list[Any]:
    """Sheet, then row number. ``sheet_order`` is the workbook's own (saved at validate).

    Jobs validated before it was saved fall back to the lowest staging id per sheet: rows are
    first inserted in workbook order.
    """
    rows = list(rows)
    rank = {name: i for i, name in enumerate(sheet_order or [])}
    first_id: dict[str, int] = {}
    for r in rows:
        sheet = str(get(r, "sheet_name") or "")
        rid = int(get(r, "id") or 0)
        first_id[sheet] = min(first_id.get(sheet, rid), rid)
    return sorted(
        rows,
        key=lambda r: (
            rank.get(str(get(r, "sheet_name") or ""), len(rank)),
            first_id[str(get(r, "sheet_name") or "")],
            str(get(r, "sheet_name") or ""),
            int(get(r, "source_row_number") or 0),
            str(get(r, "source_key") or ""),
        ),
    )


def row_label(row: Any) -> str:
    return f"row {get(row, 'source_row_number')} ({get(row, 'sheet_name')})"


# --- status ------------------------------------------------------------------


@dataclass(frozen=True)
class StatusDecision:
    status: str | None  # None: no row gives a status that can be used
    counts: dict[str, int]

    @property
    def differs(self) -> bool:
        return len(self.counts) > 1

    def describe(self) -> str:
        return ", ".join(f"{name} {n}" for name, n in self.counts.items())


def decide_status(rows: Iterable[Any]) -> StatusDecision:
    """All rows of the case, also the ones that are not loaded.

    Same everywhere: that status. Different: the least finished. Cancelled only when every row
    is cancelled.
    """
    seen = Counter((text_or_none(get(r, "lifecycle_status")) or "unknown") for r in rows)
    ranked = sorted(seen, key=lambda s: (STATUS_ORDER.index(s) if s in STATUS_ORDER else 99, s))
    counts = {s: seen[s] for s in ranked}
    live = [s for s in ranked if s in STATUS_ORDER]
    if live:
        return StatusDecision(live[0], counts)
    return StatusDecision(CANCELLED if set(seen) == {CANCELLED} else None, counts)


# --- exchange rate -----------------------------------------------------------


def file_rates(rows: Iterable[Any]) -> list[Decimal]:
    """The different rates the rows give, lowest first. A blank cell is not a rate."""
    rates = {number(get(r, "roe_snapshot"), RATE) for r in rows}
    return sorted(r for r in rates if r is not None and r > 0)


def plain(value: Any) -> str:
    if value is None:
        return "blank"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        s = f"{value:,f}"
        return s.rstrip("0").rstrip(".") if "." in s else s
    return str(value)


# --- lines -------------------------------------------------------------------


def resolved_line_key(row: Any) -> tuple[Any, ...]:
    """The database line key without the case. A name not matched yet stands for itself."""
    product = get(row, "resolved_product_id") or (text_or_none(get(row, "sales_model_token")) or "").upper()
    distributor = (
        get(row, "resolved_distributor_id")
        or (text_or_none(get(row, "distributor_token")) or "").upper()
        or None
    )
    return product, distributor, text_or_none(get(row, "pod_quarter")), get(row, "window_start")


def group_rows(
    rows: Iterable[Any], key: Callable[[Any], tuple[Any, ...]] = resolved_line_key
) -> dict[tuple[Any, ...], list[Any]]:
    out: dict[tuple[Any, ...], list[Any]] = {}
    for r in rows:
        out.setdefault(key(r), []).append(r)
    return out


def _compare_value(row: Any, name: str) -> Any:
    raw = get(row, name)
    return raw if name in ("window_end", "channel") else number(raw)


def line_differences(rows: list[Any]) -> list[str]:
    """Why rows with one line key cannot be one line. Empty: they can be added together."""
    if len(rows) < 2:
        return []
    out = []
    for name, label in COMPARE_FIELDS:
        values = list(dict.fromkeys(_compare_value(r, name) for r in rows))
        if len(values) > 1:
            out.append(f"{label} {' / '.join(plain(v) for v in values)}")
    # A cancelled quantity is never added to a live one.
    if len({get(r, "lifecycle_status") == CANCELLED for r in rows}) > 1:
        out.append("status cancelled / not cancelled")
    return out


def describe_line_conflicts(rows: Iterable[Any]) -> list[str]:
    out = []
    for group in group_rows(rows).values():
        differences = line_differences(group)
        if differences:
            labels = ", ".join(row_label(r) for r in group)
            model = text_or_none(get(group[0], "sales_model_token")) or "no product"
            out.append(
                f"{model}: {labels} have the same product, distributor, POD quarter and start date, "
                f"but not the same {'; '.join(differences)}."
            )
    return out


def describe_multiple_customers(rows: Iterable[Any]) -> str:
    names = list(dict.fromkeys(text_or_none(get(r, "customer_token")) or "no name" for r in rows))
    return (
        f"The case covers more than one customer ({', '.join(names)}). A case holds one customer, "
        "so it stays held. It is not split."
    )


def total(rows: list[Any], name: str) -> Decimal | None:
    values = [v for v in (number(get(r, name)) for r in rows) if v is not None]
    return sum(values, Decimal(0)) if values else None


def source_row(row: Any) -> dict[str, Any]:
    """The whole file row, kept on the line it went into."""
    return to_jsonable(
        {
            "source_key": get(row, "source_key"),
            "sheet_name": get(row, "sheet_name"),
            "row_number": get(row, "source_row_number"),
            **{name: get(row, name) for name in _ROW_FIELDS},
            "raw": get(row, "raw_source_row"),
        }
    )


def _same(rows: list[Any], name: str) -> Decimal | None:
    values = {number(get(r, name)) for r in rows}
    return values.pop() if len(values) == 1 else None


@dataclass
class LinePlan:
    """One case line as the file gives it."""

    values: dict[str, Any]
    rows: list[Any] = field(repr=False)

    @property
    def group(self) -> tuple[int, int | None, str | None]:
        return self.values["product_id"], self.values["distributor_id"], self.values["pod_quarter"]

    @property
    def source_keys(self) -> set[str]:
        return {str(get(r, "source_key")) for r in self.rows}

    @property
    def exact_copies(self) -> bool:
        """Rows that repeat each other in every column: maybe typed twice."""
        seen = [{k: v for k, v in source_row(r).items() if k not in ("source_key", "row_number")} for r in self.rows]
        return any(a == b for i, a in enumerate(seen) for b in seen[i + 1 :])


def build_line_plans(rows: list[Any], *, tenant_vat_rate: float | None) -> list[LinePlan]:
    """One plan per line key. Raises when rows of one key differ or totals do not add up."""
    plans = []
    for group in group_rows(rows).values():
        differences = line_differences(group)
        if differences:
            raise ValueError("duplicate_line_grain")
        head = group[0]
        vat = get(head, "vat_rate") if get(head, "vat_rate") is not None else tenant_vat_rate
        if vat is None:
            raise ValueError("vat_rate_not_configured")
        srp, margin = number(get(head, "srp")), number(get(head, "dealer_margin_pct"))
        cost = number(get(head, "cost_basis"))
        missing = [n for n, v in (("srp", srp), ("dealer_margin_pct", margin)) if v is None]
        flags = {f for r in group for f in ((get(r, "flags_json") or {}).get("flags") or [])}
        rates = file_rates(group)
        remarks = list(dict.fromkeys(x for x in (text_or_none(get(r, "remark")) for r in group) if x))
        snapshot = {
            **(get(head, "source_snapshot_json") or {}),
            # The stored duplicate flag is from validate; these rows passed the check above.
            "flags": sorted(flags - {"duplicate_line_grain"}),
            "staging_source_key": get(head, "source_key"),
            SOURCE_ROWS_KEY: [source_row(r) for r in group],
            FILE_RATE_KEY: rates[0] if len(rates) == 1 else None,
        }
        if missing:
            snapshot[NOT_IN_FILE_KEY] = missing
        plans.append(
            LinePlan(
                rows=group,
                values={
                    "product_id": int(get(head, "resolved_product_id")),
                    "distributor_id": get(head, "resolved_distributor_id"),
                    "pod_quarter": text_or_none(get(head, "pod_quarter")),
                    "window_start": get(head, "window_start"),
                    "window_end": get(head, "window_end"),
                    # The columns cannot be empty. ``not_in_file`` says a 0 here is not a price.
                    "srp": srp if srp is not None else Decimal(0),
                    "dealer_margin_pct": margin if margin is not None else Decimal(0),
                    "vat_rate": number(vat),
                    "margin_source": "historical_import",
                    "cost_basis": cost,
                    "cost_source": "historical_import" if cost is not None else None,
                    "dealer_price": number(get(head, "dealer_price")),
                    "support_unit": number(get(head, "support_unit")),
                    # Rows at different rates have no single USD price; their totals still add up.
                    "support_usd": _same(group, "support_usd"),
                    **{n: total(group, n) for n in SUM_FIELDS},
                    "estimate_qty": total(group, "estimate_qty") or Decimal(0),
                    "remark": "\n".join(remarks) or None,
                    "source_snapshot_json": to_jsonable(snapshot),
                },
            )
        )
    for name in SUM_FIELDS:
        loaded = sum((p.values[name] or Decimal(0) for p in plans), Decimal(0))
        if loaded != (total(rows, name) or Decimal(0)):
            raise ValueError(f"totals_do_not_match_file:{name}")
    return plans


# --- matching planned lines to stored lines ----------------------------------


def _stored_keys(line: Any) -> set[str]:
    snap = line.source_snapshot_json if isinstance(line.source_snapshot_json, dict) else {}
    keys = {str(r.get("source_key")) for r in snap.get(SOURCE_ROWS_KEY) or [] if isinstance(r, dict)}
    if snap.get("staging_source_key"):
        keys.add(str(snap["staging_source_key"]))
    return keys


def match_stored_lines(
    plans: list[LinePlan], stored: list[Any], *, case_window: tuple[date, date] | None
) -> tuple[dict[int, Any], list[Any]]:
    """``({plan index: stored line}, stored lines the file does not account for)``.

    The unique key treats an empty distributor or POD quarter as different every time, so lines
    are matched here instead. A line that still has the old case-wide dates is found by its
    source row and moves to that row's dates. Surplus copies stay unmatched and are never deleted.
    """
    matched: dict[int, Any] = {}
    groups: dict[tuple[Any, ...], list[Any]] = {}
    for line in sorted(stored, key=lambda x: int(x.id)):
        key = (int(line.product_id), line.distributor_id, text_or_none(line.pod_quarter))
        groups.setdefault(key, []).append(line)

    def case_wide(line: Any) -> bool:
        return case_window is not None and (line.window_start, line.window_end) == case_window

    def same_start(plan: LinePlan, line: Any) -> bool:
        return line.window_start == plan.values["window_start"]

    rules: tuple[Callable[[LinePlan, Any], bool], ...] = (
        lambda plan, line: same_start(plan, line) and not case_wide(line),
        lambda plan, line: bool(plan.source_keys & _stored_keys(line)),
        same_start,
        lambda plan, line: case_wide(line),
    )
    for rule in rules:
        for i, plan in enumerate(plans):
            if i in matched:
                continue
            left = groups.get(plan.group) or []
            hit = next((line for line in left if rule(plan, line)), None)
            if hit is not None:
                matched[i] = hit
                left.remove(hit)
    # A line found by its source row must not move onto the date of a line still left over (the
    # unique key). The line that already holds that date takes the row instead.
    for i, plan in enumerate(plans):
        if i not in matched or same_start(plan, matched[i]):
            continue
        left = groups[plan.group]
        holder = next((line for line in left if same_start(plan, line)), None)
        if holder is not None:
            left.remove(holder)
            left.append(matched[i])
            matched[i] = holder
    # The same file row, now matched to another product or distributor: its line moves with it. A new
    # line beside the old one would count the row twice.
    for i, plan in enumerate(plans):
        if i in matched:
            continue
        for left in groups.values():
            hit = next((line for line in left if plan.source_keys & _stored_keys(line)), None)
            if hit is not None:
                matched[i] = hit
                left.remove(hit)
                break
    unmatched = sorted((line for left in groups.values() for line in left), key=lambda x: int(x.id))
    return matched, unmatched

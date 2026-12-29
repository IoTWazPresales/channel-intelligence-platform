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

# Rows are added together only when every one of these is the same (with the line key and customer).
# Rows that differ in one of them are each their own line, numbered by ``split_no``.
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


class Note(str):
    """A plain sentence about a case, with the reason it belongs to (``case_reasons.REASONS``)."""

    reason: str

    def __new__(cls, reason: str, text: str) -> Note:
        note = super().__new__(cls, text)
        note.reason = reason
        return note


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
    counts: dict[str, int]  # the rows that count for the status
    #: Ended rows without a result, next to settled rows. They do not keep the case open.
    ended_without_result: int = 0

    @property
    def differs(self) -> bool:
        return len(self.counts) > 1

    def describe(self) -> str:
        return ", ".join(f"{name} {n}" for name, n in self.counts.items())


def has_result(row: Any) -> bool:
    """A result quantity or a result amount. Blank and zero are both no result."""
    return any(number(get(row, name)) for name in ("result_qty", "ttl_result", "ttl_result_usd"))


def decide_status(rows: Iterable[Any]) -> StatusDecision:
    """All rows of the case, also the ones that are not loaded.

    Same everywhere: that status. Different: the least finished. Cancelled only when every row
    is cancelled. Next to settled rows, an ended row without a result has nothing left to pay, so it
    does not count.
    """
    rows = list(rows)
    seen = Counter((text_or_none(get(r, "lifecycle_status")) or "unknown") for r in rows)
    idle = 0
    if seen["settled"]:
        idle = sum(get(r, "lifecycle_status") == "ended" and not has_result(r) for r in rows)
        seen["ended"] -= idle
    seen = +seen  # without the names that have no row
    ranked = sorted(seen, key=lambda s: (STATUS_ORDER.index(s) if s in STATUS_ORDER else 99, s))
    counts = {s: seen[s] for s in ranked}
    live = [s for s in ranked if s in STATUS_ORDER]
    if live:
        return StatusDecision(live[0], counts, idle)
    return StatusDecision(CANCELLED if set(seen) == {CANCELLED} else None, counts, idle)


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


def _cancelled(row: Any) -> bool:
    return get(row, "lifecycle_status") == CANCELLED


def line_signature(row: Any) -> tuple[Any, ...]:
    """Rows with one line key and one signature are one line. A cancelled quantity is never added to
    a live one, and one customer's never to another's."""
    customer = get(row, "resolved_customer_id") or (text_or_none(get(row, "customer_token")) or "").upper()
    return (customer, _cancelled(row), *(_compare_value(row, name) for name, _label in COMPARE_FIELDS))


def line_groups(rows: Iterable[Any]) -> list[tuple[int, list[Any]]]:
    """``(number within its line key, rows)`` per line, in workbook order."""
    out = []
    for same_key in group_rows(rows).values():
        out += list(enumerate(group_rows(same_key, line_signature).values()))
    return out


def line_differences(rows: list[Any]) -> list[str]:
    """What differs between rows with one line key. Empty: they are one line."""
    if len(rows) < 2:
        return []
    out = []
    for name, label in COMPARE_FIELDS:
        values = list(dict.fromkeys(_compare_value(r, name) for r in rows))
        if len(values) > 1:
            out.append(f"{label} {' / '.join(plain(v) for v in values)}")
    if len({_cancelled(r) for r in rows}) > 1:
        out.append("status cancelled / not cancelled")
    return out


def split_notes(rows: list[Any]) -> list[Note]:
    """What a person should know when rows of one line key became several lines."""
    out = []
    told, beside = [], []
    for group in group_rows(rows).values():
        differences = line_differences(group)
        if differences:
            labels = ", ".join(row_label(r) for r in group)
            model = text_or_none(get(group[0], "sales_model_token")) or "no product"
            told.append(f"{model}: {labels} differ in {'; '.join(differences)}.")
            if len({_cancelled(r) for r in group}) > 1:
                beside += [r for r in group if _cancelled(r)]
    if told:
        more = f" And {len(told) - 3} more." if len(told) > 3 else ""
        out.append(
            Note(
                "separate_lines",
                "Rows with the same product, distributor, POD quarter and start date but different figures "
                f"are each their own line. {' '.join(told[:3])}{more}",
            )
        )
    if beside:
        planned = plain(total(beside, "estimate_qty") or Decimal(0))
        out.append(
            Note(
                "cancelled_beside_live",
                f"{', '.join(row_label(r) for r in beside)} are cancelled in the file, next to a row that is "
                f"not. They are their own line and count as the file has them ({planned} planned units).",
            )
        )
    return out


def customers_note(rows: Iterable[Any]) -> Note | None:
    names = list(dict.fromkeys(text_or_none(get(r, "customer_token")) or "no name" for r in rows))
    if len({get(r, "resolved_customer_id") for r in rows}) < 2:
        return None
    return Note(
        "several_customers",
        f"The case covers more than one customer ({', '.join(names)}). It stays one case. "
        "Each line keeps its own customer.",
    )


def first_customer(rows: list[Any], current: int | None) -> int:
    """The customer on the case itself: the one it has, else the one with the most rows, then support."""
    by_customer = group_rows(rows, lambda r: (get(r, "resolved_customer_id"),))
    ids = [int(k[0]) for k in by_customer if k[0] is not None]
    if len(ids) != len(by_customer) or not ids:
        raise ValueError("A historical case requires a resolved customer on every row")
    if current in ids:
        return int(current)  # type: ignore[arg-type]
    return min(ids, key=lambda c: (-len(by_customer[(c,)]), -(total(by_customer[(c,)], "ttl_support") or 0), c))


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
    """One plan per line. Raises when the totals do not add up to the file's."""
    plans = []
    for split_no, group in line_groups(rows):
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
            # An older validate put this on rows it would have held.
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
                    "customer_id": int(get(head, "resolved_customer_id")),
                    "split_no": split_no,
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

_KEY = ("product_id", "distributor_id", "pod_quarter", "window_start")
_NAMES = ("sales_model_token", "distributor_token", "customer_token")
_PRICES = ("window_end", "srp", "dealer_margin_pct", "cost_basis", "support_unit", "dealer_price", "vat_rate")
_FIGURES = (*_PRICES, *SUM_FIELDS)


def _stored_rows(line: Any) -> list[dict[str, Any]]:
    snap = line.source_snapshot_json if isinstance(line.source_snapshot_json, dict) else {}
    rows = [r for r in snap.get(SOURCE_ROWS_KEY) or [] if isinstance(r, dict)]
    # Lines loaded before the whole rows were kept have only the key of the first one.
    return rows or ([{"source_key": snap["staging_source_key"]}] if snap.get("staging_source_key") else [])


def _row_marks(row: Any) -> tuple[str, tuple[Any, ...] | None]:
    known = isinstance(row, dict) and not any(n in row for n in _NAMES)
    names = None if known else tuple((text_or_none(get(row, n)) or "").upper() for n in _NAMES)
    return str(get(row, "source_key")), names


def same_file_row(plan: LinePlan, line: Any) -> bool:
    """The line came from one of these rows. The key is a place in the sheet, so when rows moved
    another row can have it: then the names on it are different too."""
    stored = dict(_row_marks(r) for r in _stored_rows(line))
    for key, names in map(_row_marks, plan.rows):
        if key in stored and (stored[key] is None or stored[key] == names):
            return True
    return False


def _equal(plan: LinePlan, line: Any, name: str) -> bool:
    old, new = getattr(line, name), plan.values[name]
    return old == new if name == "window_end" else number(old) == number(new)


def _likeness(plan: LinePlan, line: Any) -> tuple[bool, int, bool]:
    """How much a stored line is this row: same prices, then the most equal figures, then its place."""
    stored = _stored_rows(line)
    status = stored[0].get("lifecycle_status") if stored else None
    alike = status is None or (status == CANCELLED) == _cancelled(plan.rows[0])
    return (
        alike and all(_equal(plan, line, n) for n in _PRICES),
        sum(_equal(plan, line, n) for n in _FIGURES),
        same_file_row(plan, line),
    )


def match_stored_lines(
    plans: list[LinePlan], stored: list[Any], *, case_window: tuple[date, date] | None
) -> tuple[dict[int, Any], list[Any]]:
    """``({plan index: stored line}, stored lines the file does not account for)``.

    The unique key treats an empty distributor or POD quarter as different every time, and several
    lines may share it, so lines are matched here instead. Where a customer has several rows with one
    start date, the most alike pairs go first: a row that only moved in the sheet finds its own line.
    A line that still has the old case-wide dates is found by its source row and moves to that row's
    dates. Surplus copies stay unmatched and are never deleted.
    """
    matched: dict[int, Any] = {}
    groups: dict[tuple[Any, ...], list[Any]] = {}
    for line in sorted(stored, key=lambda x: int(x.id)):
        key = (int(line.product_id), line.distributor_id, text_or_none(line.pod_quarter))
        groups.setdefault(key, []).append(line)

    def case_wide(line: Any) -> bool:
        """Loaded before lines had their own dates. A line that keeps its file rows has them."""
        return (
            case_window is not None
            and (line.window_start, line.window_end) == case_window
            and not any("window_start" in r for r in _stored_rows(line))
        )

    def same_customer(plan: LinePlan, line: Any) -> bool:
        return line.customer_id == plan.values["customer_id"]

    def same_start(plan: LinePlan, line: Any) -> bool:
        return line.window_start == plan.values["window_start"] and same_customer(plan, line)

    def take(i: int, line: Any, left: list[Any]) -> None:
        matched[i] = line
        left.remove(line)

    def by_likeness(rule: Callable[[LinePlan, Any], bool]) -> None:
        buckets: dict[tuple[Any, ...], list[int]] = {}
        for i, plan in enumerate(plans):
            if i not in matched and groups.get(plan.group):
                buckets.setdefault((plan.group, plan.values["window_start"], plan.values["customer_id"]), []).append(i)
        for (group, _start, _customer), wanted in buckets.items():
            left = groups[group]
            fits = [(i, line) for i in wanted for line in left if rule(plans[i], line)]
            if len(fits) > 1:
                rank = {(i, int(line.id)): _likeness(plans[i], line) for i, line in fits}
                fits.sort(key=lambda f: rank[f[0], int(f[1].id)], reverse=True)  # stable: then file order
            for i, line in fits:
                if i not in matched and any(line is x for x in left):
                    take(i, line, left)

    def by_rule(rule: Callable[[LinePlan, Any], bool]) -> None:
        for i, plan in enumerate(plans):
            left = groups.get(plan.group) or []
            hit = next((line for line in left if rule(plan, line)), None) if i not in matched else None
            if hit is not None:
                take(i, hit, left)

    by_likeness(lambda plan, line: same_start(plan, line) and not case_wide(line))
    by_rule(same_file_row)
    by_likeness(same_start)
    by_rule(lambda plan, line: case_wide(line) and same_customer(plan, line))
    # The row moved in the sheet and its dates were corrected as well: every other figure still says so.
    dates_only = [n for n in _FIGURES if n != "window_end"]
    for i, plan in enumerate(plans):
        if i in matched:
            continue
        left = groups.get(plan.group) or []
        hits = [x for x in left if same_customer(plan, x) and all(_equal(plan, x, n) for n in dates_only)]
        if len(hits) == 1:
            take(i, hits[0], left)
    # A line found by its source row must not move onto the date of a line still left over. The line
    # that already holds that date takes the row instead.
    for i, plan in enumerate(plans):
        if i not in matched or matched[i].window_start == plan.values["window_start"]:
            continue
        left = groups[plan.group]
        holder = next((line for line in left if same_start(plan, line)), None)
        if holder is not None:
            left.append(matched[i])
            take(i, holder, left)
    # The same file row, now matched to another product or distributor: its line moves with it. A new
    # line beside the old one would count the row twice.
    for i, plan in enumerate(plans):
        if i in matched:
            continue
        for left in groups.values():
            hit = next((line for line in left if same_file_row(plan, line)), None)
            if hit is not None:
                take(i, hit, left)
                break
    unmatched = sorted((line for left in groups.values() for line in left), key=lambda x: int(x.id))
    return matched, unmatched


def match_voided_lines(plans: dict[int, LinePlan], voided: list[Any]) -> dict[int, Any]:
    """Rows whose line a person voided: ``{plan index: voided line}``. They are not loaded again.

    Only the same row counts, or the same prices on the same date. Another row is a new line.
    """
    out: dict[int, Any] = {}
    left = sorted(voided, key=lambda x: int(x.id))
    for i, plan in plans.items():
        for line in left:
            same = all(getattr(line, k) == plan.values[k] for k in (*_KEY, "customer_id"))
            if same_file_row(plan, line) or (same and _likeness(plan, line)[0]):
                out[i] = line
                left.remove(line)
                break
    return out


def number_lines(plans: list[LinePlan], matched: dict[int, Any], others: list[Any]) -> None:
    """Set ``split_no`` so no two live lines share the unique key. A line keeps the number it has."""

    def key(value: Callable[[str], Any]) -> tuple[Any, ...]:
        return tuple(value(k) for k in _KEY)

    used: dict[tuple[Any, ...], set[int]] = {}
    for line in others:
        k = key(lambda f: getattr(line, f))
        if None not in k:  # with an empty distributor or quarter the database lets both stand
            used.setdefault(k, set()).add(int(line.split_no))
    waiting = []
    for i, plan in enumerate(plans):
        line, k = matched.get(i), key(plan.values.__getitem__)
        taken = used.setdefault(k, set())
        if line is not None and key(lambda f: getattr(line, f)) == k and int(line.split_no) not in taken:
            plan.values["split_no"] = int(line.split_no)
            taken.add(int(line.split_no))
        else:
            waiting.append((plan, taken))
    for plan, taken in waiting:
        plan.values["split_no"] = next(n for n in range(len(taken) + 1) if n not in taken)
        taken.add(plan.values["split_no"])

"""Append-only budget ledger.

Nobody types a pot. A lineup approval writes a campaign reserve and a non-campaign reserve. The campaign view is the budget. A case
approval commits. Settlement consumes and releases the unused commitment. Support below zero is no
claim and no credit: it commits, consumes and waits as zero (``cpor/pivot.py``).
Payment is a separate paid row. Draft and cancelled cases are not left as
open commitment. Caps flag and never block.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.my_accounts import apply_account_predicate
from app.models.budget_ledger import ENTRY_TYPES, BudgetLedgerEntry
from app.models.cpor import CporCase, CporCaseLine
from app.models.dimensions import DimCustomer, DimProduct
from app.services.cpor.case_customers import line_customer_id
from app.services.commercial_tenant_profile import claims_back_negative_support
from app.services.cpor.lifecycle import assert_support_step_allowed
from app.services.cpor.pivot import claims_back_by_tenant, counted_support, counted_support_sql

# Row kinds that ``balances_from_amounts`` turns into draw (open commitment + consumed).
# Reserve, transfer and paid rows add no draw; cap rows are filtered out before the sum.
DRAW_ENTRY_TYPES = frozenset({"commit", "commit_adjust", "release", "consume"})


def balances_from_amounts(rows: list[tuple[str, float]]) -> dict[str, float]:
    """Sum rows of (entry_type, amount_usd). Remaining is reserve minus what is still drawn."""
    totals = {key: 0.0 for key in ENTRY_TYPES}
    for entry_type, amount in rows:
        if entry_type in totals:
            totals[entry_type] += float(amount or 0)
    commit = totals["commit"] + totals["commit_adjust"]
    open_commit = commit - totals["release"] - totals["consume"]
    if open_commit < 0:
        open_commit = 0.0
    used = totals["consume"] + open_commit
    remaining = totals["reserve"] + totals["transfer"] - used
    return {
        "reserved": round(totals["reserve"], 4),
        "transfer": round(totals["transfer"], 4),
        "committed": round(commit, 4),
        "released": round(totals["release"], 4),
        "consumed": round(totals["consume"], 4),
        "paid": round(totals["paid"], 4),
        "pending_headroom_used": round(used, 4),
        "remaining": round(remaining, 4),
    }


def _money(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(round(float(value), 4)))


def add_entry(session: Session, **fields: Any) -> BudgetLedgerEntry:
    entry_type = str(fields.get("entry_type") or "")
    if entry_type not in ENTRY_TYPES:
        raise ValueError(f"unknown budget entry type {entry_type}")
    row = BudgetLedgerEntry(
        tenant_id=str(fields.get("tenant_id") or "default"),
        entry_type=entry_type,
        product_line=str(fields.get("product_line") or ""),
        customer_id=fields.get("customer_id"),
        product_id=fields.get("product_id"),
        landed_quarter=str(fields.get("landed_quarter") or ""),
        amount_usd=_money(fields.get("amount_usd")),
        amount_local=_money(fields.get("amount_local")),
        fx_rate=_money(fields.get("fx_rate")) if fields.get("fx_rate") is not None else None,
        case_id=fields.get("case_id"),
        case_line_id=fields.get("case_line_id"),
        lineup_item_id=fields.get("lineup_item_id"),
        payment_evidence_id=fields.get("payment_evidence_id"),
        source_event_id=fields.get("source_event_id"),
        actor=fields.get("actor"),
        reverses_entry_id=fields.get("reverses_entry_id"),
        source_tag=fields.get("source_tag"),
    )
    session.add(row)
    session.flush()
    return row


def _select_across_product_lines(session: Session, stmt):
    """Run one ledger read for every product line, then restore the caller's scope.

    The portfolio ceiling and the campaign draw count the whole tenant. Product-line
    row security stays on the table, so listing reads are unchanged. This statement
    opens the read gate and puts the caller's lines back before it returns. None when
    the table is not there yet.

    On any other error the savepoint is rolled back before the error propagates. The
    open scope is a transaction-local setting made inside that savepoint, so the
    rollback puts the caller's scope back and a later read in the same transaction
    cannot see more than the caller may.
    """
    nested = session.begin_nested()
    try:
        saved = session.execute(
            text("SELECT current_setting('cip.product_lines', true)")
        ).scalar_one()
        session.execute(text("SELECT set_config('cip.product_lines', '*', true)"))
        rows = list(session.execute(stmt).all())
        # '' matches an unset gate. A named scope is restored unchanged.
        session.execute(
            text("SELECT set_config('cip.product_lines', :saved, true)"),
            {"saved": "" if saved is None else str(saved)},
        )
        nested.commit()
    except ProgrammingError:
        nested.rollback()
        return None
    except BaseException:
        nested.rollback()
        raise
    return rows


def used_usd(session: Session, *, landed_quarter: str | None = None) -> float | None:
    """Campaign headroom for every product line. None when the table is not there yet.

    A cap is not money in the draw. A non-campaign reserve is not the campaign
    budget. Draft and cancelled cases are not left as open commitment. The sum is
    the tenant's draw, not the caller's product-line listing.
    """
    stmt = select(
        BudgetLedgerEntry.entry_type,
        func.coalesce(func.sum(BudgetLedgerEntry.amount_usd), 0),
        BudgetLedgerEntry.source_tag,
    ).group_by(BudgetLedgerEntry.entry_type, BudgetLedgerEntry.source_tag)
    if landed_quarter:
        stmt = stmt.where(BudgetLedgerEntry.landed_quarter == landed_quarter)
    rows = _select_across_product_lines(session, stmt)
    if rows is None:
        return None
    tagged = [(str(kind), float(amount), tag) for kind, amount, tag in rows]
    return headroom_used_from_tagged(tagged)


def case_has_draw_rows(session: Session, case_id: int) -> bool:
    """True when the ledger already holds a row the draw sums for this case, on any product line.

    The draw (``used_usd``) sums commit, commit_adjust, release and consume rows and leaves
    out caps and non-campaign rows. A case with any such row is already represented in the
    draw, whether it was committed or only consumed (settled history), so its planned
    support must not be added again. Reads every product line, like the draw. False when
    the table is not there yet.
    """
    stmt = (
        select(BudgetLedgerEntry.id)
        .where(
            BudgetLedgerEntry.case_id == int(case_id),
            BudgetLedgerEntry.entry_type.in_(sorted(DRAW_ENTRY_TYPES)),
            or_(
                BudgetLedgerEntry.source_tag.is_(None),
                BudgetLedgerEntry.source_tag != "non_campaign",
            ),
        )
        .limit(1)
    )
    rows = _select_across_product_lines(session, stmt)
    return bool(rows)


def position_with_pending(
    rows: list[dict[str, Any]],
    pending: list[tuple[str, str, float]],
) -> list[dict[str, Any]]:
    """Add proposed-case support beside the ledger sums.

    Pending does not change remaining. A cap is attached afterwards from
    cap rows. Nobody types a pot.
    """
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        item["pending"] = 0.0
        item["cap"] = None
        index[(str(item.get("product_line") or ""), str(item.get("landed_quarter") or ""))] = item
    for product_line, quarter, amount in pending:
        key = (str(product_line or ""), str(quarter or ""))
        item = index.get(key)
        if item is None:
            item = {
                "product_line": key[0],
                "landed_quarter": key[1],
                **balances_from_amounts([]),
                "pending": 0.0,
                "cap": None,
            }
            index[key] = item
        item["pending"] = round(float(amount or 0), 4)
    return [index[key] for key in sorted(index)]


def annotate_buckets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Name the blank quarter and the spend that has no reserve.

    The amounts stay on the same row. A bucket is a label, not a second copy.
    """
    named: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        quarter = str(item.get("landed_quarter") or "")
        product_line = str(item.get("product_line") or "")
        item["quarter_label"] = "Unknown quarter" if not quarter else quarter
        item["line_label"] = "No product line" if not product_line else product_line
        reserved = float(item.get("reserved") or 0)
        consumed = float(item.get("consumed") or 0)
        item["bucket"] = "unplanned" if consumed > reserved + 0.0001 else "planned"
        named.append(item)
    return named


def current_cap(amounts_in_order: list[float | None]) -> float | None:
    """The latest cap wins. A null amount clears the cap. Absence means no cap."""
    if not amounts_in_order:
        return None
    latest = amounts_in_order[-1]
    if latest is None:
        return None
    return round(float(latest), 4)


def attach_caps(
    rows: list[dict[str, Any]],
    caps: list[tuple[str, str, float | None]],
) -> list[dict[str, Any]]:
    """Put the current cap on each product line and quarter.

    A cap does not change remaining. Spend over the cap is a flag.
    """
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        item = dict(row)
        item["cap"] = None
        item["over_cap"] = False
        index[(str(item.get("product_line") or ""), str(item.get("landed_quarter") or ""))] = item
    for product_line, quarter, amount in caps:
        key = (str(product_line or ""), str(quarter or ""))
        cap = None if amount is None else round(float(amount), 4)
        item = index.get(key)
        if item is None:
            if cap is None:
                continue
            item = {
                "product_line": key[0],
                "landed_quarter": key[1],
                **balances_from_amounts([]),
                "pending": 0.0,
                "cap": None,
                "over_cap": False,
            }
            index[key] = item
        item["cap"] = cap
        used = float(item.get("pending_headroom_used") or 0)
        item["over_cap"] = cap is not None and used > cap + 0.0001
    return [index[key] for key in sorted(index)]


def include_in_view(source_tag: str | None, view: str) -> bool:
    """Non-campaign reserves stay out of the campaign budget. Everything else stays in."""
    if view == "non_campaign":
        return source_tag == "non_campaign"
    return source_tag != "non_campaign"


def headroom_used_from_tagged(
    rows: list[tuple[str, float | None, str | None]],
) -> float:
    """Campaign draw. Caps and the non-campaign reserve are not headroom."""
    kept = [
        (str(entry_type), float(amount or 0))
        for entry_type, amount, source_tag in rows
        if entry_type != "cap" and include_in_view(source_tag, "campaign")
    ]
    return balances_from_amounts(kept)["pending_headroom_used"]


def plan_transfer(
    *,
    amount: float,
    source: tuple[str, str],
    dest: tuple[str, str],
    source_remaining: float,
    confirm_over: bool,
) -> dict[str, Any]:
    """Two transfer rows that move campaign headroom. The pair sums to zero.

    A move larger than remaining is refused until confirm_over is set. That
    warning does not block once the caller confirms.
    """
    if amount is None or not (float(amount) > 0):
        raise ValueError("Transfer amount must be greater than zero.")
    source_key = (str(source[0] or ""), str(source[1] or ""))
    dest_key = (str(dest[0] or ""), str(dest[1] or ""))
    if source_key == dest_key:
        raise ValueError("Choose a different product line or quarter.")
    rounded = round(float(amount), 4)
    over = rounded > float(source_remaining) + 0.0001
    if over and not confirm_over:
        return {
            "needs_confirm": True,
            "over_remaining": True,
            "source_remaining": round(float(source_remaining), 4),
            "entries": [],
            "written": 0,
        }
    event_id = f"transfer:{uuid4()}"
    entries = [
        {
            "entry_type": "transfer",
            "product_line": source_key[0],
            "landed_quarter": source_key[1],
            "amount_usd": -rounded,
            "source_event_id": event_id,
        },
        {
            "entry_type": "transfer",
            "product_line": dest_key[0],
            "landed_quarter": dest_key[1],
            "amount_usd": rounded,
            "source_event_id": event_id,
        },
    ]
    return {
        "needs_confirm": False,
        "over_remaining": over,
        "source_remaining": round(float(source_remaining), 4),
        "entries": entries,
        "written": 0,
    }


def _pending_usd() -> Any:
    return counted_support_sql(CporCaseLine, "ttl_support_usd", tenant=CporCase.tenant_id)


def proposed_pending(session: Session) -> list[tuple[str, str, float]]:
    """Support on proposed cases, by product line and landed quarter.

    Draft and cancelled cases are excluded. A missing result amount is skipped.
    """
    line_expr = func.coalesce(DimProduct.product_line, "")
    quarter_expr = func.coalesce(CporCaseLine.pod_quarter, "")
    stmt = (
        select(line_expr, quarter_expr, func.coalesce(func.sum(_pending_usd()), 0))
        .select_from(CporCaseLine)
        .join(CporCase, CporCase.id == CporCaseLine.case_id)
        .outerjoin(DimProduct, DimProduct.id == CporCaseLine.product_id)
        .where(CporCase.status == "proposed", CporCaseLine.ttl_support_usd.is_not(None))
        .group_by(line_expr, quarter_expr)
    )
    return [
        (str(product_line or ""), str(quarter or ""), float(amount or 0))
        for product_line, quarter, amount in session.execute(stmt).all()
    ]


def position_rows(session: Session, *, view: str = "campaign") -> list[dict[str, Any]]:
    chosen = view if view in {"campaign", "non_campaign"} else "campaign"
    stmt = select(
        BudgetLedgerEntry.product_line,
        BudgetLedgerEntry.landed_quarter,
        BudgetLedgerEntry.entry_type,
        func.coalesce(func.sum(BudgetLedgerEntry.amount_usd), 0),
    )
    stmt = stmt.where(BudgetLedgerEntry.entry_type != "cap")
    if chosen == "non_campaign":
        stmt = stmt.where(BudgetLedgerEntry.source_tag == "non_campaign")
    else:
        stmt = stmt.where(
            or_(BudgetLedgerEntry.source_tag.is_(None), BudgetLedgerEntry.source_tag != "non_campaign")
        )
    stmt = stmt.group_by(
        BudgetLedgerEntry.product_line,
        BudgetLedgerEntry.landed_quarter,
        BudgetLedgerEntry.entry_type,
    )
    grouped: dict[tuple[str, str], list[tuple[str, float]]] = {}
    for product_line, quarter, entry_type, amount in session.execute(stmt).all():
        grouped.setdefault((str(product_line or ""), str(quarter or "")), []).append(
            (str(entry_type), float(amount))
        )
    out = []
    for (product_line, quarter), pairs in sorted(grouped.items()):
        balances = balances_from_amounts(pairs)
        out.append({"product_line": product_line, "landed_quarter": quarter, **balances})
    pending = [] if chosen == "non_campaign" else proposed_pending(session)
    positioned = position_with_pending(out, pending)
    if chosen == "non_campaign":
        return annotate_buckets(positioned)
    caps = latest_line_caps(session)
    return annotate_buckets(attach_caps(positioned, caps or []))


def _customer_label(customer_id: int | None, names: dict[int, str]) -> str:
    if customer_id is None:
        return "No customer"
    name = names.get(int(customer_id))
    return name if name else "Unnamed customer"


def fold_customer_amounts(
    rows: list[tuple[int | None, str, str, float]],
) -> dict[tuple[int | None, str], list[tuple[str, float]]]:
    """Sum every product line into one customer and quarter. Cap rows are not money."""
    grouped: dict[tuple[int | None, str], list[tuple[str, float]]] = {}
    for customer_id, quarter, entry_type, amount in rows:
        if entry_type == "cap":
            continue
        key = (customer_id, str(quarter or ""))
        grouped.setdefault(key, []).append((entry_type, float(amount or 0)))
    return grouped


def assemble_customer_position(
    grouped: dict[tuple[int | None, str], list[tuple[str, float]]],
    pending: list[tuple[int | None, str, float]],
    names: dict[int, str],
) -> list[dict[str, Any]]:
    """Customer by quarter. Pending does not change remaining. No line cap is applied."""
    index: dict[tuple[int | None, str], dict[str, Any]] = {}
    for (customer_id, quarter), pairs in grouped.items():
        key = (customer_id, str(quarter or ""))
        index[key] = {
            "customer_id": customer_id,
            "customer_label": _customer_label(customer_id, names),
            "product_line": "",
            "landed_quarter": key[1],
            **balances_from_amounts(pairs),
            "pending": 0.0,
            "cap": None,
            "over_cap": False,
        }
    for customer_id, quarter, amount in pending:
        key = (customer_id, str(quarter or ""))
        item = index.get(key)
        if item is None:
            item = {
                "customer_id": customer_id,
                "customer_label": _customer_label(customer_id, names),
                "product_line": "",
                "landed_quarter": key[1],
                **balances_from_amounts([]),
                "pending": 0.0,
                "cap": None,
                "over_cap": False,
            }
            index[key] = item
        item["pending"] = round(float(amount or 0), 4)
    ordered = sorted(
        index.values(),
        key=lambda item: (
            str(item["customer_label"]).lower(),
            str(item["landed_quarter"]),
            -1 if item["customer_id"] is None else int(item["customer_id"]),
        ),
    )
    return annotate_buckets(ordered)


def proposed_pending_by_customer(session: Session) -> list[tuple[int | None, str, float]]:
    """Proposed-case support by customer and landed quarter. Draft and cancelled are excluded."""
    quarter_expr = func.coalesce(CporCaseLine.pod_quarter, "")
    stmt = (
        select(CporCaseLine.customer_id, quarter_expr, func.coalesce(func.sum(_pending_usd()), 0))
        .select_from(CporCaseLine)
        .join(CporCase, CporCase.id == CporCaseLine.case_id)
        .where(CporCase.status == "proposed", CporCaseLine.ttl_support_usd.is_not(None))
        .group_by(CporCaseLine.customer_id, quarter_expr)
    )
    return [
        (None if customer_id is None else int(customer_id), str(quarter or ""), float(amount or 0))
        for customer_id, quarter, amount in session.execute(stmt).all()
    ]


def customer_position_rows(session: Session, *, view: str = "campaign") -> list[dict[str, Any]]:
    """Same ledger, summed by customer and quarter. Caps stay on the product-line view."""
    chosen = view if view in {"campaign", "non_campaign"} else "campaign"
    stmt = select(
        BudgetLedgerEntry.customer_id,
        BudgetLedgerEntry.landed_quarter,
        BudgetLedgerEntry.entry_type,
        func.coalesce(func.sum(BudgetLedgerEntry.amount_usd), 0),
    ).where(BudgetLedgerEntry.entry_type != "cap")
    if chosen == "non_campaign":
        stmt = stmt.where(BudgetLedgerEntry.source_tag == "non_campaign")
    else:
        stmt = stmt.where(
            or_(BudgetLedgerEntry.source_tag.is_(None), BudgetLedgerEntry.source_tag != "non_campaign")
        )
    stmt = stmt.group_by(
        BudgetLedgerEntry.customer_id,
        BudgetLedgerEntry.landed_quarter,
        BudgetLedgerEntry.entry_type,
    )
    raw = [
        (None if customer_id is None else int(customer_id), str(quarter or ""), str(entry_type), float(amount or 0))
        for customer_id, quarter, entry_type, amount in session.execute(stmt).all()
    ]
    grouped = fold_customer_amounts(raw)
    pending = [] if chosen == "non_campaign" else proposed_pending_by_customer(session)
    ids = {customer_id for customer_id, _quarter in grouped if customer_id is not None}
    ids.update(customer_id for customer_id, _quarter, _amount in pending if customer_id is not None)
    names: dict[int, str] = {}
    if ids:
        name_rows = session.execute(select(DimCustomer.id, DimCustomer.name).where(DimCustomer.id.in_(ids))).all()
        names = {int(customer_id): str(name) for customer_id, name in name_rows}
    return assemble_customer_position(grouped, pending, names)


def latest_line_caps(session: Session) -> list[tuple[str, str, float | None]] | None:
    """Latest cap per product line and quarter. None if the table is missing."""
    stmt = (
        select(
            BudgetLedgerEntry.product_line,
            BudgetLedgerEntry.landed_quarter,
            BudgetLedgerEntry.amount_usd,
        )
        .where(BudgetLedgerEntry.entry_type == "cap")
        .distinct(BudgetLedgerEntry.product_line, BudgetLedgerEntry.landed_quarter)
        .order_by(
            BudgetLedgerEntry.product_line,
            BudgetLedgerEntry.landed_quarter,
            BudgetLedgerEntry.id.desc(),
        )
    )
    nested = session.begin_nested()
    try:
        rows = list(session.execute(stmt).all())
        nested.commit()
    except ProgrammingError:
        nested.rollback()
        return None
    return [
        (str(line or ""), str(quarter or ""), None if amount is None else float(amount))
        for line, quarter, amount in rows
    ]


def apply_line_cap(
    session: Session,
    *,
    product_line: str,
    landed_quarter: str,
    amount_usd: float | None,
    actor: str | None,
) -> dict[str, Any]:
    """Append a cap row. A null amount clears the cap. Does not commit."""
    if amount_usd is not None and float(amount_usd) < 0:
        raise ValueError("A cap cannot be negative.")
    amount = None if amount_usd is None else round(float(amount_usd), 4)
    add_entry(
        session,
        entry_type="cap",
        product_line=product_line or "",
        landed_quarter=landed_quarter or "",
        amount_usd=amount,
        actor=actor,
        source_tag="line_cap",
        source_event_id=f"cap:{uuid4()}",
    )
    return {"cap": amount}


def campaign_remaining_usd(session: Session, product_line: str, landed_quarter: str) -> float | None:
    """Campaign remaining for one product line and quarter. None if the table is missing."""
    stmt = select(
        BudgetLedgerEntry.entry_type,
        BudgetLedgerEntry.amount_usd,
        BudgetLedgerEntry.source_tag,
    ).where(
        BudgetLedgerEntry.product_line == (product_line or ""),
        BudgetLedgerEntry.landed_quarter == (landed_quarter or ""),
    )
    nested = session.begin_nested()
    try:
        rows = list(session.execute(stmt).all())
        nested.commit()
    except ProgrammingError:
        nested.rollback()
        return None
    amounts = [
        (str(kind), float(amount or 0))
        for kind, amount, tag in rows
        if include_in_view(tag, "campaign")
    ]
    return balances_from_amounts(amounts)["remaining"]


def apply_budget_transfer(
    session: Session,
    *,
    source_product_line: str,
    source_landed_quarter: str,
    dest_product_line: str,
    dest_landed_quarter: str,
    amount_usd: float,
    actor: str | None,
    confirm_over: bool,
) -> dict[str, Any]:
    """Write the transfer pair on this session. Does not commit."""
    remaining = campaign_remaining_usd(session, source_product_line, source_landed_quarter)
    if remaining is None:
        raise RuntimeError("Budget ledger is not available.")
    plan = plan_transfer(
        amount=amount_usd,
        source=(source_product_line, source_landed_quarter),
        dest=(dest_product_line, dest_landed_quarter),
        source_remaining=remaining,
        confirm_over=confirm_over,
    )
    if plan["needs_confirm"]:
        return plan
    for entry in plan["entries"]:
        add_entry(session, actor=actor, **entry)
    plan["written"] = len(plan["entries"])
    return plan


def _product_line(session: Session, product_id: int | None) -> str:
    if product_id is None:
        return ""
    product = session.get(DimProduct, int(product_id))
    if product is None or not product.product_line:
        return ""
    return str(product.product_line)


def _net_for_line(session: Session, case_line_id: int, entry_types: set[str]) -> tuple[float, int | None]:
    rows = session.execute(
        select(BudgetLedgerEntry.id, BudgetLedgerEntry.entry_type, BudgetLedgerEntry.amount_usd).where(
            BudgetLedgerEntry.case_line_id == int(case_line_id),
            BudgetLedgerEntry.entry_type.in_(tuple(entry_types)),
        )
    ).all()
    total = 0.0
    last_id = None
    for row_id, entry_type, amount in rows:
        sign = 1.0
        total += sign * float(amount or 0)
        last_id = int(row_id)
    return total, last_id


def apply_case_transition(session: Session, case: CporCase, action: str, *, actor: str | None) -> int:
    """Write ledger rows for approve, cancel, and settle. Same session, no commit.

    A stock-action case (move or return) is not a support claim: approve and
    settle are refused here too, so no caller can book support money for it.
    """
    assert_support_step_allowed(case, action)
    lines = list(session.scalars(select(CporCaseLine).where(CporCaseLine.case_id == int(case.id))).all())
    written = 0
    claims_back = claims_back_negative_support(getattr(case, "tenant_id", None))
    for line in lines:
        product_line = _product_line(session, line.product_id)
        common = {
            "tenant_id": getattr(case, "tenant_id", None) or "default",
            "product_line": product_line,
            "customer_id": line_customer_id(line, case),
            "product_id": line.product_id,
            "landed_quarter": line.pod_quarter or "",
            "case_id": case.id,
            "case_line_id": line.id,
            "actor": actor,
            "fx_rate": float(case.roe_snapshot) if getattr(case, "roe_snapshot", None) is not None else None,
        }
        if action == "approve":
            amount = float(counted_support(line, "ttl_support_usd", claims_back=claims_back) or 0)
            if amount == 0:
                continue
            add_entry(session, entry_type="commit", amount_usd=amount, source_event_id=f"approve:{case.id}", **common)
            written += 1
        elif action == "cancel":
            committed, last_id = _net_for_line(session, int(line.id), {"commit", "commit_adjust"})
            released, _ = _net_for_line(session, int(line.id), {"release"})
            consumed, _ = _net_for_line(session, int(line.id), {"consume"})
            open_amount = committed - released - consumed
            if open_amount <= 0:
                continue
            add_entry(
                session,
                entry_type="release",
                amount_usd=open_amount,
                source_event_id=f"cancel:{case.id}",
                reverses_entry_id=last_id,
                **common,
            )
            written += 1
        elif action == "settle":
            committed, last_id = _net_for_line(session, int(line.id), {"commit", "commit_adjust"})
            released, _ = _net_for_line(session, int(line.id), {"release"})
            consumed, _ = _net_for_line(session, int(line.id), {"consume"})
            result = float(counted_support(line, "ttl_result_usd", claims_back=claims_back) or 0)
            already = consumed
            consume_delta = result - already
            if consume_delta > 0:
                add_entry(
                    session,
                    entry_type="consume",
                    amount_usd=consume_delta,
                    source_event_id=f"settle:{case.id}",
                    **common,
                )
                written += 1
            open_amount = committed - released - max(result, already)
            if open_amount > 0:
                add_entry(
                    session,
                    entry_type="release",
                    amount_usd=open_amount,
                    source_event_id=f"settle-release:{case.id}",
                    reverses_entry_id=last_id,
                    **common,
                )
                written += 1
    return written


def reverse_line_amounts(session: Session, line: CporCaseLine, *, actor: str | None, restore: bool = False) -> int:
    """A voided line leaves the draw; a restored line comes back. The ledger only gains rows.

    Void writes the opposite of what the line still has per row kind. Restore undoes what void wrote.
    """
    event_id = f"void:{line.id}"
    stmt = select(
        BudgetLedgerEntry.entry_type,
        BudgetLedgerEntry.source_tag,
        BudgetLedgerEntry.product_line,
        BudgetLedgerEntry.landed_quarter,
        BudgetLedgerEntry.customer_id,
        BudgetLedgerEntry.tenant_id,
        func.sum(BudgetLedgerEntry.amount_usd),
        func.max(BudgetLedgerEntry.id),
    ).where(
        BudgetLedgerEntry.case_line_id == int(line.id), BudgetLedgerEntry.entry_type.in_(sorted(DRAW_ENTRY_TYPES))
    )
    if restore:
        stmt = stmt.where(BudgetLedgerEntry.source_event_id == event_id)
    written = 0
    for kind, tag, product_line, quarter, customer_id, tenant_id, amount, last_id in session.execute(
        stmt.group_by(
            BudgetLedgerEntry.entry_type,
            BudgetLedgerEntry.source_tag,
            BudgetLedgerEntry.product_line,
            BudgetLedgerEntry.landed_quarter,
            BudgetLedgerEntry.customer_id,
            BudgetLedgerEntry.tenant_id,
        )
    ).all():
        if not amount:
            continue
        add_entry(
            session,
            entry_type=kind,
            source_tag=tag,
            tenant_id=tenant_id,
            product_line=product_line,
            landed_quarter=quarter,
            customer_id=customer_id,
            product_id=line.product_id,
            amount_usd=-float(amount),
            case_id=line.case_id,
            case_line_id=line.id,
            actor=actor,
            source_event_id=event_id,
            reverses_entry_id=last_id,
        )
        written += 1
    return written


def load_historical_settled(session: Session, *, actor: str = "historical_import") -> dict[str, int]:
    """Consume rows for settled cases. Skips a line that already has one."""
    existing = set(
        session.execute(
            select(BudgetLedgerEntry.case_line_id).where(
                BudgetLedgerEntry.entry_type == "consume",
                BudgetLedgerEntry.source_tag == "historical_import",
                BudgetLedgerEntry.case_line_id.is_not(None),
            )
        ).scalars().all()
    )
    rows = session.execute(
        select(CporCase, CporCaseLine)
        .join(CporCaseLine, CporCaseLine.case_id == CporCase.id)
        .where(CporCase.status == "settled")
    ).all()
    written = 0
    skipped_present = 0
    skipped_no_result = 0
    claims_back_of = claims_back_by_tenant()
    for case, line in rows:
        if int(line.id) in existing:
            skipped_present += 1
            continue
        result = counted_support(line, "ttl_result_usd", claims_back=claims_back_of(case.tenant_id))
        if result is None:
            skipped_no_result += 1
            continue
        add_entry(
            session,
            entry_type="consume",
            tenant_id=getattr(case, "tenant_id", None) or "default",
            product_line=_product_line(session, line.product_id),
            customer_id=line_customer_id(line, case),
            product_id=line.product_id,
            landed_quarter=line.pod_quarter or "",
            amount_usd=float(result),
            case_id=case.id,
            case_line_id=line.id,
            actor=actor,
            source_event_id=f"historical:{case.id}:{line.id}",
            source_tag="historical_import",
            fx_rate=float(case.roe_snapshot) if getattr(case, "roe_snapshot", None) is not None else None,
        )
        written += 1
    return {
        "written": written,
        "skipped_present": skipped_present,
        "skipped_no_result": skipped_no_result,
    }


def _reserve_parts(session: Session, item: Any) -> tuple[float | None, float | None]:
    """Campaign and non-campaign reserve of one line-up item, by the budget position's own rule.

    ``(None, None)`` when an input is missing: the customer's or distributor's terms, the SRP, or the
    product's reserve, VAT, exchange rate or promotion share in the item's quarter. The caller then
    writes no reserve entry.
    """
    from app.services.commercial_planner.quarter_values import quarter_of
    from app.services.lineup.reservation_terms import load_reservation_inputs, reserve_item

    customer_id, product_id = int(item.customer_id), int(item.product_id)
    economics, _reason = reserve_item(
        load_reservation_inputs(session, [(customer_id, product_id)]),
        customer_id=customer_id,
        product_id=product_id,
        units=float(item.planned_volume_units or 0),
        quarter=quarter_of(item.period_label, getattr(item, "period_start", None)),
    )
    if economics is None:
        return None, None
    reservation = economics["reservation"]
    return reservation["campaign_support"], reservation["non_campaign"]


def _reserve_net(session: Session, lineup_item_id: int, tag: str) -> tuple[float, int | None]:
    stmt = select(BudgetLedgerEntry.id, BudgetLedgerEntry.amount_usd).where(
        BudgetLedgerEntry.lineup_item_id == int(lineup_item_id),
        BudgetLedgerEntry.entry_type == "reserve",
    )
    if tag == "non_campaign":
        stmt = stmt.where(BudgetLedgerEntry.source_tag == "non_campaign")
    else:
        stmt = stmt.where(
            or_(BudgetLedgerEntry.source_tag.is_(None), BudgetLedgerEntry.source_tag == "campaign")
        )
    rows = session.execute(stmt).all()
    net = sum(float(amount or 0) for _row_id, amount in rows)
    last_id = int(rows[-1][0]) if rows else None
    return net, last_id


def _sync_reserve_part(session: Session, common: dict[str, Any], lineup_item_id: int, tag: str, amount: float | None) -> int:
    net, last_id = _reserve_net(session, lineup_item_id, tag)
    if amount is None or amount == 0:
        return 0
    if abs(net - amount) < 0.0001:
        return 0
    written = 0
    if net:
        add_entry(
            session,
            entry_type="reserve",
            amount_usd=-net,
            reverses_entry_id=last_id,
            source_tag=tag,
            source_event_id=f"lineup-reverse:{lineup_item_id}:{tag}",
            **common,
        )
        written += 1
    add_entry(
        session,
        entry_type="reserve",
        amount_usd=amount,
        source_tag=tag,
        source_event_id=f"lineup-approve:{lineup_item_id}:{tag}",
        **common,
    )
    return written + 1


def apply_lineup_approval(session: Session, item: Any, old_status: str | None, new_status: str, *, actor: str | None) -> int:
    """Write campaign and non-campaign reserves. Reverse both when approval is taken away."""
    product_line = _product_line(session, item.product_id)
    quarter = item.period_label or ""
    if not quarter and getattr(item, "period_start", None) is not None:
        start = item.period_start
        quarter = f"{start.year}Q{(start.month - 1) // 3 + 1}"
    common = {
        "product_line": product_line,
        "customer_id": item.customer_id,
        "product_id": item.product_id,
        "landed_quarter": quarter,
        "lineup_item_id": item.id,
        "actor": actor,
    }
    if new_status == "approved" and (old_status or "") != "approved":
        campaign, non_campaign = _reserve_parts(session, item)
        if campaign is None and non_campaign is None:
            return 0
        written = _sync_reserve_part(session, common, int(item.id), "campaign", campaign)
        written += _sync_reserve_part(session, common, int(item.id), "non_campaign", non_campaign)
        return written
    if (old_status or "") == "approved" and new_status != "approved":
        written = 0
        for tag in ("campaign", "non_campaign"):
            net, last_id = _reserve_net(session, int(item.id), tag)
            if not net:
                continue
            add_entry(
                session,
                entry_type="reserve",
                amount_usd=-net,
                reverses_entry_id=last_id,
                source_tag=tag,
                source_event_id=f"lineup-unapprove:{item.id}:{tag}",
                **common,
            )
            written += 1
        return written
    return 0


#: Payment statuses that put a paid row in the ledger.
LEDGER_PAID_STATUSES = frozenset({"paid", "closed"})


def sync_paid_evidence(session: Session, evidence_ids: Iterable[int], *, actor: str | None) -> int:
    """Make the ledger say what these payments say now: one standing paid row per paid payment of a
    case, none for the others. Returns how many payments were written. Nothing is written twice.

    The ledger is append-only. When a payment moved to another case, or its amount changed, the
    standing row is reversed by a row with the opposite amount, and a new row is added.
    A local amount stays local unless the currency is USD.
    """
    from app.models.cpor_payment import CporPaymentEvidence as Paid

    ids = sorted({int(i) for i in evidence_ids})
    changed = 0
    for i in range(0, len(ids), 5000):
        part = ids[i : i + 5000]
        payments = session.execute(
            select(
                Paid.id, Paid.tenant_id, Paid.payment_status, Paid.case_id, Paid.customer_id, Paid.amount,
                Paid.currency_code, CporCase.customer_id.label("case_customer_id"),
            )
            .outerjoin(CporCase, CporCase.id == Paid.case_id)
            .where(Paid.id.in_(part))
        ).all()
        # Read for every product line: a paid row has none, and a row that is not seen would be added again.
        rows = _select_across_product_lines(
            session,
            select(
                BudgetLedgerEntry.id, BudgetLedgerEntry.payment_evidence_id, BudgetLedgerEntry.reverses_entry_id,
                BudgetLedgerEntry.case_id, BudgetLedgerEntry.customer_id, BudgetLedgerEntry.amount_usd,
                BudgetLedgerEntry.amount_local, BudgetLedgerEntry.tenant_id,
            ).where(BudgetLedgerEntry.entry_type == "paid", BudgetLedgerEntry.payment_evidence_id.in_(part)),
        )
        if rows is None:
            return changed
        reversed_ids = {int(r.reverses_entry_id) for r in rows if r.reverses_entry_id is not None}
        standing: dict[int, list[Any]] = {}
        for r in rows:
            if r.reverses_entry_id is None and int(r.id) not in reversed_ids:
                standing.setdefault(int(r.payment_evidence_id), []).append(r)
        new: list[BudgetLedgerEntry] = []
        for p in payments:
            wanted = None
            if (p.payment_status or "").lower() in LEDGER_PAID_STATUSES and p.case_id is not None:
                amount = _money(p.amount or 0)
                usd = (p.currency_code or "").upper() == "USD"
                wanted = (
                    int(p.case_id), p.customer_id or p.case_customer_id,
                    amount if usd else None, None if usd else amount,
                )
            now = standing.get(int(p.id), [])
            if len(now) == (wanted is not None) and all(
                (r.case_id, r.customer_id, r.amount_usd, r.amount_local) == wanted for r in now
            ):
                continue
            changed += 1
            common = {
                "entry_type": "paid", "product_line": "", "landed_quarter": "", "payment_evidence_id": int(p.id),
                "source_event_id": f"payment:{p.id}", "actor": actor,
            }
            for r in now:
                new.append(BudgetLedgerEntry(
                    **common, tenant_id=r.tenant_id, case_id=r.case_id, customer_id=r.customer_id,
                    amount_usd=None if r.amount_usd is None else -r.amount_usd,
                    amount_local=None if r.amount_local is None else -r.amount_local,
                    reverses_entry_id=int(r.id),
                ))
            if wanted is not None:
                case_id, customer_id, usd_amount, local = wanted
                new.append(BudgetLedgerEntry(
                    **common, tenant_id=p.tenant_id or "default", case_id=case_id, customer_id=customer_id,
                    amount_usd=usd_amount, amount_local=local,
                ))
        session.add_all(new)
        session.flush()
    return changed


def record_paid_evidence(session: Session, evidence: Any, *, actor: str | None) -> bool:
    """One standing paid row for this payment. False when the ledger already says it."""
    return sync_paid_evidence(session, [int(evidence.id)], actor=actor) > 0


def case_ledger_from_rows(rows: list[tuple[str, float | None]]) -> dict[str, float | int]:
    """Sum one case. Paid local amounts stay out of the USD total."""
    committed = 0.0
    consumed = 0.0
    paid = 0.0
    paid_rows = 0
    for entry_type, amount in rows:
        if entry_type in {"commit", "commit_adjust"} and amount is not None:
            committed += float(amount)
        elif entry_type == "consume" and amount is not None:
            consumed += float(amount)
        elif entry_type == "paid":
            paid_rows += 1
            if amount is not None:
                paid += float(amount)
    return {
        "committed_usd": round(committed, 4),
        "consumed_usd": round(consumed, 4),
        "paid_usd": round(paid, 4),
        "paid_row_count": paid_rows,
    }


def case_ledger_amounts(session: Session, case_id: int) -> dict[str, float | int] | None:
    """Ledger commit, consume, and paid for one case. None if the table is missing. Does not write."""
    stmt = apply_account_predicate(
        select(
            BudgetLedgerEntry.entry_type, BudgetLedgerEntry.amount_usd, BudgetLedgerEntry.id,
            BudgetLedgerEntry.reverses_entry_id,
        ).where(BudgetLedgerEntry.case_id == int(case_id)),
        BudgetLedgerEntry.customer_id,
    )
    nested = session.begin_nested()
    try:
        rows = list(session.execute(stmt).all())
        nested.commit()
    except ProgrammingError:
        nested.rollback()
        return None
    taken_back = {int(r.reverses_entry_id) for r in rows if r.entry_type == "paid" and r.reverses_entry_id is not None}
    return case_ledger_from_rows(
        [
            (str(r.entry_type), None if r.amount_usd is None else float(r.amount_usd))
            for r in rows
            # A payment that moved away: its row and the row that took it back cancel out.
            if r.entry_type != "paid" or (r.reverses_entry_id is None and int(r.id) not in taken_back)
        ]
    )


def describe_payment_link_coverage(counts: dict[str, int]) -> str:
    """Name the link gap. Counts are not dollars, and this does not write paid rows."""
    paid_rows = int(counts["paid_rows"])
    paid_linked = int(counts["paid_linked"])
    evidence_rows = int(counts["evidence_rows"])
    linked_rows = int(counts["linked_rows"])
    ledger_paid_rows = int(counts["ledger_paid_rows"])
    return (
        f"Payment link coverage: {paid_linked} of {paid_rows} paid evidence rows are linked to a case. "
        f"{linked_rows} of {evidence_rows} evidence rows are linked. "
        f"The Paid column has {ledger_paid_rows} ledger rows. Historical payments were not loaded."
    )


def payment_link_coverage(session: Session) -> dict[str, Any] | None:
    """How many paid evidence rows point at a case, and how many paid rows the ledger holds.

    Does not insert. None if the evidence table is missing.
    """
    from app.models.cpor_payment import CporPaymentEvidence
    from app.services.cpor.payment_recon import PAID_STATUSES

    paid_status = func.lower(CporPaymentEvidence.payment_status).in_(sorted(PAID_STATUSES))
    evidence_stmt = select(
        func.count(),
        func.count().filter(CporPaymentEvidence.case_id.is_not(None)),
        func.count().filter(paid_status),
        func.count().filter(and_(paid_status, CporPaymentEvidence.case_id.is_not(None))),
    ).select_from(CporPaymentEvidence)
    # A row that was taken back and the row that did it are no payment.
    ledger_stmt = select(func.count() - 2 * func.count(BudgetLedgerEntry.reverses_entry_id)).where(
        BudgetLedgerEntry.entry_type == "paid"
    )
    nested = session.begin_nested()
    try:
        evidence_rows, linked_rows, paid_rows, paid_linked = session.execute(evidence_stmt).one()
        ledger_paid_rows = session.scalar(ledger_stmt) or 0
        nested.commit()
    except ProgrammingError:
        nested.rollback()
        return None
    counts = {
        "evidence_rows": int(evidence_rows or 0),
        "linked_rows": int(linked_rows or 0),
        "paid_rows": int(paid_rows or 0),
        "paid_linked": int(paid_linked or 0),
        "ledger_paid_rows": int(ledger_paid_rows or 0),
    }
    return {**counts, "sentence": describe_payment_link_coverage(counts)}

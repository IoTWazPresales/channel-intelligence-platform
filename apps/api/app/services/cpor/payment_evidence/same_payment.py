"""Which rows of a payment file are payments that CIP has already.

A payment is known by its case, application number and deduction number. A file without those numbers
goes by case and credit note, and a row without a credit note by its case and amount. An application
number without a deduction number says less: it can be any payment of that application. The row number
of the file says nothing: the next file has other rows.

A stored payment keeps its own ``source_key``, so its links and its budget row stay. A row that is
the same payment takes that key. When the numbers are the same but the amount is not, or when it is
not sure, the row waits for a person (``flags_json.payment_check``) and nothing is changed.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.cpor_payment import CporPaymentEvidence, ImportCporPaymentStagingLine
from app.models.ingestion import ImportJob
from app.services.commercial_tenant_profile import tenant_currency_code
from app.services.cpor.historical_import.ignored_names import PAYMENT_CHECK, ignored_entities
from app.services.cpor.payment_evidence.profile_defaults import PAYMENT_COLUMN_MAP, normalize_header
from app.services.imports.dsi_steward_candidate_ops import StewardOpError

_Line, _Paid = ImportCporPaymentStagingLine, CporPaymentEvidence

SAME_NUMBERS, OTHER_AMOUNT, NOT_SURE = "same_numbers", "other_amount", "not_sure"
KEEP, SEPARATE, USE = "keep", "separate", "use"
CHANGED = "This payment changed since the file was validated. Validate the file again, then choose."


def _number(value: Any) -> str:
    """1, 1.0 and " 1.0 " are the same number."""
    text = str(value if value is not None else "").strip().casefold()
    return re.sub(r"^(\d+)\.0+$", r"\1", text)


def _code(value: Any) -> str:
    return str(value or "").strip().casefold()


def payment_key(
    *, case_code: str, application_no: Any, deduction_no: Any, credit_note_id: str | None, content: Sequence[Any]
) -> str:
    """The key of a payment that is new in CIP."""
    if app := _number(application_no):
        return f"pay:{case_code}:app:{app.upper()}:{_number(deduction_no)}"[:500]
    if cn := (credit_note_id or "").strip():
        return f"pay:{case_code}:{cn}"[:500]
    return f"pay:{case_code}:other:{_digest(content)}"


def _digest(values: Iterable[Any]) -> str:
    return hashlib.sha256("|".join("" if v is None else str(v) for v in values).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Payment:
    """A row of the file or a stored payment, as far as it says which payment it is."""

    ref: Any  # the index of the row, or the id of the stored payment
    key: str
    case: str
    numbers: tuple[str, str] | None
    credit_note: str
    amount: Decimal
    currency: str
    print: str = ""
    row: Any = None

    def comparable(self, other: Payment) -> bool:
        """False when both have the numbers: those were compared first, so they are two payments."""
        if self.numbers is None or other.numbers is None:
            return True
        # Equal numbers were settled first, so here at most one of the two deduction numbers is missing.
        return self.numbers[0] == other.numbers[0] and not (self.numbers[1] and other.numbers[1])

    def equals(self, other: Payment) -> bool:
        return self.amount == other.amount and (self.currency == other.currency or not self.amount)


@dataclass
class Check:
    group: str
    why: str
    rows: list[Payment]
    stored: list[Payment]


def _amount(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.0001"))


def _print(row: Mapping[str, Any]) -> str:
    """What a row says about its payment, comments and case dates left out."""
    return _digest([_amount(row.get("amount")), *(
        row.get(k) for k in (
            "credit_note_id", "currency_code", "payment_status", "payment_date", "customer_token",
            "distributor_token", "description",
        )
    )])


def says_the_same(row: Mapping[str, Any]) -> str | None:
    """Two rows of a file with one key are one payment when this is equal. None: only the whole row says so."""
    flags = row.get("flags_json") or {}
    return _print(row) if _number(flags.get("application_no")) and _number(flags.get("deduction_no")) else None


def _told_apart(payments: list[Payment]) -> list[Payment]:
    """Rows of one case that say the same each get a print of their own, so none hides another."""
    seen: Counter[tuple[str, Any, str]] = Counter()
    out = []
    for p in payments:
        seen[p.case, p.numbers, p.print] += 1
        n = seen[p.case, p.numbers, p.print]
        out.append(p if n == 1 else replace(p, print=f"{p.print}.{n}"))
    return out


def _payment(ref: Any, row: Mapping[str, Any], own_currency: str) -> Payment:
    flags = row.get("flags_json") or {}
    app = _number(flags.get("application_no"))
    return Payment(
        ref=ref, key=str(row["source_key"]), case=_code(row.get("external_case_code")),
        numbers=(app, _number(flags.get("deduction_no"))) if app else None,
        credit_note=str(row.get("credit_note_id") or "").strip(), amount=_amount(row.get("amount")),
        currency=str(row.get("currency_code") or "").strip().upper() or own_currency,
        print=_print(row), row=row,
    )


def _pairs(
    rows: list[Payment], stored: list[Payment], fits: Callable[[Payment, Payment], bool]
) -> tuple[list[tuple[Payment, Payment]], list[Payment], list[Payment]]:
    """Each row with a stored payment of its own that fits. First one with the same key or credit note."""
    pairs, rows, stored = [], sorted(rows, key=lambda p: (p.print, p.key)), list(stored)
    closest = (
        lambda r, t: r.key == t.key,
        lambda r, t: bool(r.credit_note) and r.credit_note == t.credit_note,
        lambda r, t: bool(r.numbers and t.numbers),
        lambda r, t: True,
    )
    for near in closest:
        for r in list(rows):
            t = next((t for t in stored if near(r, t) and fits(r, t)), None)
            if t is not None:
                pairs.append((r, t))
                rows.remove(r)
                stored.remove(t)
    return pairs, rows, stored


def match(rows: Sequence[Payment], stored: Sequence[Payment]) -> tuple[dict[Any, Payment], list[Check]]:
    """Row ref -> the stored payment it is, and what a person has to look at. Any other row is new."""
    same: dict[Any, Payment] = {}
    checks: list[Check] = []
    open_rows, free = {p.ref: p for p in rows}, {p.ref: p for p in stored}

    def settle(pairs: Iterable[tuple[Payment, Payment]]) -> None:
        for r, t in pairs:
            same[r.ref] = t
            open_rows.pop(r.ref, None)
            free.pop(t.ref, None)

    def ask(group: str, why: str, of: list[Payment], against: list[Payment]) -> None:
        checks.append(Check(group[:480], why, sorted(of, key=lambda p: p.print), against))
        for p in of:
            open_rows.pop(p.ref, None)
        for t in against:
            free.pop(t.ref, None)

    def grouped(payments: Iterable[Payment], by: Callable[[Payment], Any]) -> dict[Any, list[Payment]]:
        out: dict[Any, list[Payment]] = defaultdict(list)
        for p in payments:
            if (key := by(p)) is not None:
                out[key].append(p)
        return out

    # 1. The same case, application number and deduction number.
    def numbers(p: Payment) -> Any:
        return (p.case, *p.numbers) if p.numbers else None

    known = grouped(stored, numbers)
    for key, of in grouped(rows, numbers).items():
        there = known.get(key, [])
        pairs, left, _ = _pairs(of, there, Payment.equals)
        if not left:
            settle(pairs)
        elif len(of) == 1 and not there:
            continue
        elif len(of) == 1 and len(there) == 1 and not there[0].amount:
            settle([(of[0], there[0])])  # it had no amount yet
        else:
            ask(min(p.key for p in of), SAME_NUMBERS if len(of) > 1 else OTHER_AMOUNT, of, there)
        for t in there:
            free.pop(t.ref, None)

    # 2. The same case and credit note, where the file or the stored payment has no numbers.
    def note(p: Payment) -> Any:
        return (p.case, p.credit_note) if p.credit_note else None

    known = grouped(free.values(), note)
    for key, of in grouped(list(open_rows.values()), note).items():
        there = [t for t in known.get(key, []) if any(r.comparable(t) for r in of)]
        pairs, left, rest = _pairs(of, there, lambda r, t: r.comparable(t) and r.equals(t))
        settle(pairs)
        left = [r for r in left if any(r.comparable(t) for t in rest)]
        if len(left) == 1 and len(rest) == 1 and not rest[0].amount:
            settle([(left[0], rest[0])])
        elif left and rest:
            ask(f"pay:{left[0].row['external_case_code']}:{key[1]}", OTHER_AMOUNT, left, rest)

    # 3. The same case, where one of the two does not say which payment it is.
    def unclear(r: Payment, t: Payment) -> bool:
        return r.comparable(t) and not (r.credit_note and t.credit_note)

    known = grouped(free.values(), lambda p: p.case)
    for case, of in grouped(list(open_rows.values()), lambda p: p.case).items():
        there = known.get(case, [])
        pairs, left, rest = _pairs(of, there, lambda r, t: unclear(r, t) and r.equals(t))
        settle(pairs)
        left = [r for r in left if r.amount and any(unclear(r, t) for t in rest)]
        rest = [t for t in rest if any(unclear(r, t) for r in left)]
        if len(left) == 1 and len(rest) == 1 and not rest[0].amount:
            settle([(left[0], rest[0])])
            continue
        # A stored payment of 0 counts for nothing, so it is not in doubt.
        rest = [t for t in rest if t.amount]
        left = [r for r in left if any(unclear(r, t) for t in rest)]
        if left and rest:
            ask(f"pay:{left[0].row['external_case_code']}:?", NOT_SURE, left, rest)
    return same, checks


# --------------------------------------------------------------------------- reading what CIP has


def _raw_number(raw: Any, name: str) -> Any:
    if not isinstance(raw, Mapping):
        return None
    by_header = {normalize_header(k): v for k, v in raw.items()}
    return next((v for h in PAYMENT_COLUMN_MAP[name] if (v := by_header.get(normalize_header(h))) is not None), None)


@dataclass(frozen=True)
class StoredPayment:
    source_key: str
    external_case_code: str
    case_id: int | None
    said: dict[str, Any]


def stored_payments(
    db: Session, tenant_id: str, codes: Iterable[str], own_currency: str
) -> tuple[list[Payment], dict[int, StoredPayment]]:
    """The payments in CIP of these case codes."""
    flags = _Paid.evidence_json.op("->")("flags")
    wanted = sorted({_code(c) for c in codes if _code(c)})
    payments: list[Payment] = []
    more: dict[int, StoredPayment] = {}
    for i in range(0, len(wanted), 5000):
        for p in db.execute(
            select(
                _Paid.id, _Paid.source_key, _Paid.external_case_code, _Paid.credit_note_id, _Paid.amount,
                _Paid.currency_code, _Paid.payment_status, _Paid.case_id, flags.label("flags"), _Paid.raw_source_row,
            )
            .where(_Paid.tenant_id == tenant_id, func.lower(func.trim(_Paid.external_case_code)).in_(wanted[i : i + 5000]))
            .order_by(_Paid.id)
        ):
            said = p.flags if isinstance(p.flags, Mapping) else {}
            # A payment that was loaded before these numbers were read has them in its row of the file.
            read = {n: said.get(n) or _raw_number(p.raw_source_row, n) for n in ("application_no", "deduction_no")}
            payments.append(_payment(int(p.id), {
                "source_key": p.source_key, "external_case_code": p.external_case_code, "amount": p.amount,
                "credit_note_id": p.credit_note_id, "currency_code": p.currency_code, "flags_json": read,
            }, own_currency))
            more[int(p.id)] = StoredPayment(p.source_key, p.external_case_code, p.case_id, {
                "id": int(p.id), "amount": None if p.amount is None else float(p.amount),
                "currency_code": p.currency_code, "credit_note_id": p.credit_note_id, "payment_status": p.payment_status,
            })
    return payments, more


# --------------------------------------------------------------------------- what a person said


def check_of(flags: Any) -> dict[str, Any] | None:
    return (flags or {}).get(PAYMENT_CHECK) if isinstance(flags, Mapping) else None


def left_out_by_check(row: Any) -> str | None:
    """``to_check``: the row waits for a person. ``not_used``: a person said it is not the payment."""
    if not row.skip_apply or PAYMENT_CHECK not in ((row.flags_json or {}).get("flags") or []):
        return None
    return "not_used" if (check_of(row.flags_json) or {}).get("decision") else "to_check"


def _keys(check: Check, decision: Mapping[str, Any]) -> dict[Any, str | None]:
    """Per row of a decided check: the key it loads under, or None when it does not load."""
    out: dict[Any, str | None] = {}
    rows, stored = list(check.rows), list(check.stored)
    if decision["choice"] == USE:
        chosen = next(r for r in rows if r.print == decision["print"])
        target = next((t for t in stored if t.ref == decision.get("stored_id")), None) or (
            stored[0] if len(stored) == 1 else None
        )
        out[chosen.ref] = target.key if target else check.group
        rows.remove(chosen)
        if target:
            stored.remove(target)
    pairs, left, _ = _pairs(rows, stored, Payment.equals)
    out.update({r.ref: t.key for r, t in pairs})
    out.update({r.ref: f"{check.group}~{r.print}" if decision["choice"] == SEPARATE else None for r in left})
    return out


def _amounts(payments: Iterable[Payment]) -> Counter[tuple[Decimal, str]]:
    return Counter((p.amount, p.currency) for p in payments)


def _still_answers(check: Check, before: Mapping[str, Any], decision: Mapping[str, Any]) -> bool:
    """CIP has what it had when the person answered, or what their answer made of it."""
    own = Counter((_amount(s["amount"]), str(s["currency_code"] or "").upper()) for s in before.get("stored") or [])
    now = _amounts(check.stored)
    if now == own:
        return True
    if decision["choice"] != USE:
        return False
    chosen = next(r for r in check.rows if r.print == decision["print"])
    was = next((s for s in before.get("stored") or [] if s["id"] == decision.get("stored_id")), None)
    if was is not None:
        own -= Counter({(_amount(was["amount"]), str(was["currency_code"] or "").upper()): 1})
    return now == own + _amounts([chosen])


def _earlier_decisions(db: Session, job: ImportJob, checks: Sequence[Check]) -> dict[str, dict[str, Any]]:
    """Group -> what a person said when a file had exactly these rows for it."""
    codes = {str(r.row["external_case_code"]) for c in checks for r in c.rows}
    by_group = {c.group: c for c in checks}
    found: dict[tuple[str, int], dict[str, dict[str, Any]]] = defaultdict(dict)
    for job_id, flags in db.execute(
        select(_Line.import_job_id, _Line.flags_json)
        .join(ImportJob, ImportJob.id == _Line.import_job_id)
        .where(
            ImportJob.tenant_id == job.tenant_id, _Line.external_case_code.in_(codes),
            _Line.flags_json.has_key(PAYMENT_CHECK),
        )
    ):
        check = check_of(flags) or {}
        if check.get("group") in by_group:
            found[check["group"], int(job_id)][check["print"]] = check
    out: dict[str, dict[str, Any]] = {}
    for (group, _), said in sorted(found.items(), key=lambda i: i[0][1]):
        check = by_group[group]
        before = next(iter(said.values()))
        decision = before.get("decision")
        if decision and set(said) == {r.print for r in check.rows} and _still_answers(check, before, decision):
            out[group] = decision
    return out


def _mark(
    flags: Mapping[str, Any] | None, check: Check, row: Payment, more: Mapping[int, StoredPayment],
    decision: Mapping[str, Any] | None, *, loads: bool,
) -> dict[str, Any]:
    out = dict(flags or {})
    others = [f for f in out.get("flags") or [] if f != PAYMENT_CHECK]
    out["flags"] = others if loads else [*others, PAYMENT_CHECK]
    if not out["flags"]:
        del out["flags"]
    out[PAYMENT_CHECK] = {
        "group": check.group, "why": check.why, "print": row.print,
        "stored": [more[t.ref].said for t in check.stored], "decision": dict(decision) if decision else None,
    }
    return out


def recognise(db: Session, job: ImportJob, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Give every row of a file the key of the payment it is. Rows in doubt are left out until a
    person decides; what they said about the same rows before still holds."""
    own = tenant_currency_code(job.tenant_id) or "?"
    stored, more = stored_payments(db, job.tenant_id, (r["external_case_code"] for r in rows), own)
    same, checks = match(_told_apart([_payment(i, r, own) for i, r in enumerate(rows)]), stored)
    decided = _earlier_decisions(db, job, checks) if checks else {}
    taken = {t.key for t in stored}
    by_key = {t.key: t.ref for t in stored}

    def is_stored(row: dict[str, Any], key: str) -> None:
        row["source_key"] = key
        known = more.get(by_key.get(key, -1))
        if known and known.case_id is not None and known.external_case_code == row["external_case_code"]:
            row["linked_case_id"] = known.case_id

    settled = set(same)
    for i, t in same.items():
        is_stored(rows[i], t.key)
    for check in checks:
        decision = decided.get(check.group)
        keys = _keys(check, decision) if decision else {}
        for r in check.rows:
            row, key = rows[r.ref], keys.get(r.ref)
            row["flags_json"] = _mark(row.get("flags_json"), check, r, more, decision, loads=key is not None)
            row["skip_apply"] = key is None
            is_stored(row, key or f"{check.group}~{r.print}")
            settled.add(r.ref)
            taken.add(row["source_key"])
    for i, row in enumerate(rows):
        if i in settled:
            continue
        base, n = str(row["source_key"]), 1
        while row["source_key"] in taken:
            n += 1
            row["source_key"] = f"{base}#{n}"
        taken.add(row["source_key"])
    return {"known": len(same), "to_check": sum(1 for c in checks if c.group not in decided)}


# --------------------------------------------------------------------------- staged rows


def _staged(line: Any, own_currency: str) -> Payment:
    names = (
        "source_key", "external_case_code", "credit_note_id", "amount", "currency_code", "payment_status",
        "payment_date", "customer_token", "distributor_token", "description", "flags_json",
    )
    return _payment(int(line.id), {n: getattr(line, n) for n in names}, own_currency)


def _take_keys(db: Session, keys: Mapping[Any, str]) -> None:
    """Staged row -> its new key. A row of another import under that key gives way, as in a validate."""
    ids = [int(line.id) for line in keys]
    for line in keys:
        line.source_key = f"moving:{line.id}"
    db.flush()
    db.execute(
        delete(_Line)
        .where(_Line.source_key.in_(list(keys.values())), _Line.id.not_in(ids))
        .execution_options(synchronize_session=False)
    )
    for line, key in keys.items():
        line.source_key = key
    db.flush()


def recognise_before_apply(db: Session, job: ImportJob, staged: Sequence[Any]) -> None:
    """Another import can have loaded payments since this file was validated. Looks once more at the
    rows that would make a new payment."""
    known = set()
    keys = [ln.source_key for ln in staged]
    for i in range(0, len(keys), 5000):
        known |= set(db.scalars(select(_Paid.source_key).where(_Paid.source_key.in_(keys[i : i + 5000]))))
    new = [
        ln for ln in staged
        if not ln.skip_apply and ln.source_key not in known
        and ((check_of(ln.flags_json) or {}).get("decision") or {}).get("choice") != SEPARATE
    ]
    if not new:
        return
    own = tenant_currency_code(job.tenant_id) or "?"
    stored, more = stored_payments(db, job.tenant_id, (ln.external_case_code for ln in new), own)
    in_file = set(keys)
    same, checks = match(_told_apart([_staged(ln, own) for ln in new]), [t for t in stored if t.key not in in_file])
    by_id = {int(ln.id): ln for ln in new}
    moves = {by_id[i]: t.key for i, t in same.items()}
    for check in checks:
        for r in check.rows:
            line = by_id[r.ref]
            line.flags_json = _mark(line.flags_json, check, r, more, None, loads=False)
            line.skip_apply = True
            moves[line] = f"{check.group}~{r.print}"
    if moves:
        _take_keys(db, moves)


# --------------------------------------------------------------------------- the list, and the answer


def _money(amount: Any, currency: Any) -> str:
    return f"{str(currency or '').strip().upper()} {float(amount or 0):,.2f}".strip()


def _options(rows: Sequence[Any], stored: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """What a person can say about these rows, in the order shown."""
    out = []
    for ln in rows:
        said = f"{_money(ln.amount, ln.currency_code)} (row {ln.source_row_number})"
        if not stored:
            out.append({"value": f"{USE}:{ln.id}:0", "label": f"The payment is {said}"})
        for s in stored:
            if _amount(s["amount"]) != _amount(ln.amount) or _code(s["currency_code"]) != _code(ln.currency_code):
                was = _money(s["amount"], s["currency_code"])
                out.append({"value": f"{USE}:{ln.id}:{s['id']}", "label": f"Change {was} in CIP to {said}"})
    if stored:
        out.append({"value": KEEP, "label": "Keep what is in CIP"})
    several = len(rows) > 1
    out.append({
        "value": SEPARATE,
        "label": ("They are separate payments" if several else "It is a separate payment") + (
            ": count beside what is in CIP" if stored else ": count them all"),
    })
    return out


def open_checks(staged: Iterable[Any]) -> list[dict[str, Any]]:
    """The rows of a job that a person has to look at, or did, per payment."""
    groups: dict[str, list[Any]] = defaultdict(list)
    for ln in staged:
        if check := check_of(ln.flags_json):
            groups[check["group"]].append(ln)
    out = []
    for group, rows in groups.items():
        rows = sorted(rows, key=lambda ln: ln.source_row_number)
        check = check_of(rows[0].flags_json) or {}
        flags, decision = rows[0].flags_json, check.get("decision")
        options = _options(rows, check["stored"])
        said = None
        if decision:
            value = decision["choice"]
            if value == USE:
                line = next((ln for ln in rows if check_of(ln.flags_json)["print"] == decision["print"]), rows[0])
                value = f"{USE}:{line.id}:{decision.get('stored_id') or 0}"
            said = {"choice": value, "by": decision.get("by"), "at": decision.get("at")}
        out.append({
            "group": group,
            "why": check["why"],
            "external_case_code": rows[0].external_case_code,
            "application_no": flags.get("application_no"),
            "deduction_no": flags.get("deduction_no"),
            "rows": [
                {
                    "line_id": int(ln.id), "row_number": ln.source_row_number,
                    "amount": None if ln.amount is None else float(ln.amount), "currency_code": ln.currency_code,
                    "credit_note_id": ln.credit_note_id, "payment_status": ln.payment_status,
                    "customer": ln.customer_token, "loads": not ln.skip_apply,
                }
                for ln in rows
            ],
            "stored": check["stored"],
            "options": options,
            "decided": said,
        })
    return sorted(out, key=lambda c: (c["decided"] is not None, c["external_case_code"], c["group"]))


def decide(db: Session, job: ImportJob, answers: Mapping[str, str], *, actor: str | None) -> int:
    """Record what a person said per group. All of it or nothing. The caller commits."""
    own = tenant_currency_code(job.tenant_id) or "?"
    lines: dict[str, list[Any]] = defaultdict(list)
    for ln in db.scalars(
        select(_Line)
        .where(_Line.import_job_id == job.id, _Line.flags_json.has_key(PAYMENT_CHECK))
        .order_by(_Line.id).with_for_update().execution_options(populate_existing=True)
    ):
        lines[(check_of(ln.flags_json) or {})["group"]].append(ln)
    codes = {ln.external_case_code for g in answers for ln in lines.get(g, [])}
    stored, more = stored_payments(db, job.tenant_id, codes, own)
    of = {t.ref: t for t in stored}
    taken = {t.key for t in stored}
    moves: dict[Any, str] = {}
    at = datetime.now(UTC).isoformat(timespec="seconds")
    for group, answer in answers.items():
        rows = lines.get(group)
        if not rows:
            raise StewardOpError("This payment is not in the list any more. Look at it again.", status_code=409)
        shown = check_of(rows[0].flags_json) or {}
        if answer not in {o["value"] for o in _options(rows, shown["stored"])}:
            raise StewardOpError("This choice is not possible for these rows. Look at them again.", status_code=409)
        if any(s["id"] not in of or _amount(s["amount"]) != of[s["id"]].amount for s in shown["stored"]):
            raise StewardOpError(CHANGED, status_code=409)
        payments = {
            int(ln.id): replace(_staged(ln, own), print=(check_of(ln.flags_json) or {})["print"]) for ln in rows
        }
        check = Check(group, shown["why"], list(payments.values()), [of[s["id"]] for s in shown["stored"]])
        if answer != SEPARATE and any(f"{group}~{p.print}" in taken for p in check.rows):
            raise StewardOpError("These rows are loaded as separate payments already.", status_code=409)
        choice, _, rest = answer.partition(":")
        decision: dict[str, Any] = {"choice": choice, "by": actor, "at": at}
        if choice == USE:
            line_id, _, stored_id = rest.partition(":")
            decision |= {"print": payments[int(line_id)].print, "stored_id": int(stored_id) or None}
        keys = _keys(check, decision)
        for ln in rows:
            key = keys[int(ln.id)]
            flags = _mark(ln.flags_json, check, payments[int(ln.id)], more, decision, loads=key is not None)
            ln.flags_json = flags
            ln.skip_apply = key is None or bool(ignored_entities(flags))
            moves[ln] = key or f"{group}~{payments[int(ln.id)].print}"
            known = next((more[t.ref] for t in check.stored if t.key == key), None)
            if known and known.case_id is not None and known.external_case_code == ln.external_case_code:
                ln.linked_case_id, ln.create_shell_case = known.case_id, False
    _take_keys(db, moves)
    return len(answers)

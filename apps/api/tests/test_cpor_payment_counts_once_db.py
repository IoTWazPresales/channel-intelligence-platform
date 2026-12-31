"""A payment never counts twice: it is known by case, application and deduction number, not by its row.

cip_test only, and every test rolls back.
"""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

import pytest
from app.api.v1.endpoints import cpor_payment_evidence as api
from app.models.cpor_payment import CporPaymentEvidence as Paid
from app.models.cpor_payment import ImportCporPaymentStagingLine as Staged
from app.models.ingestion import ImportJob
from app.services.cpor.payment_evidence import pipeline
from openpyxl import Workbook
from sqlalchemy import func, select
from tests.test_cpor_payment_matching_db import (  # noqa: F401
    _bulk,
    _case,
    _code,
    _job,
    _ledger,
    _load,
    _paid,
    _refused,
    _summary,
    env,
)

HEADERS = [
    "Case ID", "Application No", "Deduction No", "CN No", "Case Status", "Subject", "Target Audience Name",
    "CN Amount", "Currency", "Payment Status",
]


def _row(e, code, app, ded=1, *, cn=None, amount=100, status="Closed", customer=None, currency="USD"):
    app = f"CZA{e.tag}{app}" if app else None
    return [code, app, ded if app else None, cn and f"{cn}{e.tag}", "Closed", "s", customer or e.a.name, amount,
            currency, status]


def _read(e, rows, *, headers=HEADERS, job=None):
    """Validate a file with these rows, in a new import."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Detail"
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    out = BytesIO()
    book.save(out)
    job = job or _job(e)
    meta = pipeline.process_cpor_payment_evidence_import(e.db, e.db.get(ImportJob, job.id), out.getvalue())
    assert not meta.get("blocking_errors"), meta
    e.db.commit()
    e.db.expire_all()
    return job


def _import(e, rows, **how):
    job = _read(e, rows, **how)
    return SimpleNamespace(job=job, **_load(e, job))


def _said(e, *codes):
    return sorted((p.external_case_code, float(p.amount or 0), p.credit_note_id, p.payment_status) for p in _paid(e, *codes))


def _checks(e, job):
    return _summary(e, job).get("payment_checks") or []


def _decide(e, job, *choices, revision=None):
    e.db.commit()
    shown = _summary(e, job)
    body = api.PaymentChecksBody(
        revision=revision or shown["revision"], decisions=[{"group": g, "choice": c} for g, c in choices]
    )
    out = api.decide_payment_checks(job.id, body, e.user)
    e.db.expire_all()
    return out


def _option(check, start):
    return next(o["value"] for o in check["options"] if o["value"].startswith(start))


def _first(e):
    one, two = _code(e, 1), _code(e, 2)
    return [
        _row(e, one, "01"), _row(e, one, "02", amount=60), _row(e, one, "02", 2, amount=60),
        _row(e, two, "03", cn="CN", amount=30), _row(e, two, None, amount=0),
    ]


def test_the_same_file_in_another_row_order_changes_nothing(env):  # noqa: F811
    rows = _first(env)
    assert _import(env, rows).outcomes == {"created": 5, "updated": 0, "unchanged": 0}
    ids = {p.id for p in _paid(env, _code(env, 1), _code(env, 2))}
    for again in (rows, rows[::-1], [rows[2], rows[0], rows[4], rows[1], rows[3]]):
        assert _import(env, again).outcomes == {"created": 0, "updated": 0, "unchanged": 5}
    assert {p.id for p in _paid(env, _code(env, 1), _code(env, 2))} == ids


def test_a_newer_file_with_extra_rows_adds_only_those(env):  # noqa: F811
    rows = _first(env)
    _import(env, rows)
    extra = [_row(env, _code(env, 3), "09", amount=7), *rows[:2], _row(env, _code(env, 1), "08", amount=9), *rows[2:]]
    assert _import(env, extra).outcomes == {"created": 2, "updated": 0, "unchanged": 5}
    assert sum(float(p.amount) for p in _paid(env, _code(env, 1))) == 100 + 60 + 60 + 9


def test_payments_stored_by_row_number_are_recognised_and_keep_link_and_budget_row(env):  # noqa: F811
    """As the 1,186 payments on cip: loaded before the numbers were read, known by their row only."""
    code = _code(env, 1)
    case = _case(env, code)
    _import(env, [_row(env, code, "01"), _row(env, code, "02", amount=60)])
    for n, p in enumerate(_paid(env, code), 2):
        old = f"pay:{code}:row:Detail:{n}"
        staged = env.db.scalar(select(Staged).where(Staged.source_key == p.source_key))
        p.source_key = staged.source_key = old
        for row in (p, staged):
            name = "evidence_json" if row is p else "flags_json"
            value = dict(getattr(row, name) or {})
            for holder in (value, value.get("flags") or {}):
                holder.pop("application_no", None)
                holder.pop("deduction_no", None)
            setattr(row, name, value)
        env.db.flush()
    before, ledger = {p.id: p.source_key for p in _paid(env, code)}, _ledger(env, *_paid(env, code))
    assert ledger and all(row[0] == case.id for row in ledger)
    _import(env, [_row(env, code, "05", amount=5), _row(env, code, "02", amount=60), _row(env, code, "01")])
    after = _paid(env, code)
    assert {p.id: p.source_key for p in after if p.id in before} == before and len(after) == 3
    assert all(p.case_id == case.id for p in after)
    assert _ledger(env, *(p for p in after if p.id in before)) == ledger


def test_a_link_a_person_made_stays_also_when_another_case_fits_the_code(env):  # noqa: F811
    code = _code(env, 1)
    _import(env, [_row(env, code, "01")])
    other = _case(env, _code(env, 7))
    [paid] = _paid(env, code)
    paid.case_id = other.id
    env.db.execute(Staged.__table__.delete().where(Staged.external_case_code == code))
    _case(env, code)
    env.db.flush()
    _import(env, [_row(env, _code(env, 5), "05"), _row(env, code, "01")])
    assert [p.case_id for p in _paid(env, code)] == [other.id]


@pytest.mark.parametrize("before", [0, None, 100])
def test_a_payment_that_gets_its_credit_note_later_is_the_same_payment(env, before):  # noqa: F811
    code = _code(env, 1)
    _import(env, [_row(env, code, "01", amount=before, status="To be applied")])
    [first] = _paid(env, code)
    out = _import(env, [_row(env, code, "02", amount=4), _row(env, code, "01", cn="CN", amount=100)])
    assert out.outcomes == {"created": 1, "updated": 1, "unchanged": 0}
    same = env.db.get(Paid, first.id)
    assert (float(same.amount), same.credit_note_id, same.payment_status) == (100, f"CN{env.tag}", "closed")


def test_one_credit_note_for_two_applications_is_two_payments(env):  # noqa: F811
    code = _code(env, 1)
    rows = [_row(env, code, "01", cn="CN"), _row(env, code, "02", cn="CN")]
    assert _import(env, rows).outcomes["created"] == 2
    assert _import(env, rows[::-1]).outcomes == {"created": 0, "updated": 0, "unchanged": 2}


def test_a_number_written_as_1_and_as_1_0_is_the_same(env):  # noqa: F811
    code = _code(env, 1)
    _import(env, [_row(env, code, "01", 1)])
    for ded in (1.0, "1", " 1.0 "):
        assert _import(env, [_row(env, code, "01", ded)]).outcomes["created"] == 0


# --------------------------------------------------------------------------- to a person


def test_two_rows_with_the_same_numbers_and_other_amounts_wait_for_a_person(env):  # noqa: F811
    code = _code(env, 1)
    rows = [_row(env, code, "01"), _row(env, code, "01", amount=40), _row(env, code, "02", amount=5)]
    out = _import(env, rows)
    assert _said(env, code) == [(code, 5.0, None, "closed")]
    assert out.file_account["to_check"]["rows"] == 2 and out.file_account["file"]["amounts"] == {"USD": 145.0}
    [check] = _checks(env, out.job)
    assert check["external_case_code"] == code and sorted(r["amount"] for r in check["rows"]) == [40, 100]
    assert check["stored"] == [] and check["decided"] is None
    # One of the two is the payment.
    line = next(r["line_id"] for r in check["rows"] if r["amount"] == 40)
    _decide(env, out.job, (check["group"], f"use:{line}:0"))
    done = _load(env, out.job)
    assert _said(env, code) == [(code, 5.0, None, "closed"), (code, 40.0, None, "closed")]
    assert done["file_account"]["not_used"]["rows"] == 1
    # The same file again: the decision is known, in any row order, and nothing changes.
    again = _import(env, rows[::-1])
    assert again.outcomes == {"created": 0, "updated": 0, "unchanged": 2}
    assert _checks(env, again.job)[0]["decided"]["by"] == "Steward One"


def test_two_rows_can_be_two_payments_when_a_person_says_so(env):  # noqa: F811
    code = _code(env, 1)
    rows = [_row(env, code, "01"), _row(env, code, "01", amount=40)]
    job = _read(env, rows)
    [check] = _checks(env, job)
    _decide(env, job, (check["group"], "separate"))
    assert _load(env, job)["outcomes"]["created"] == 2
    again = _import(env, rows[::-1])
    assert again.outcomes == {"created": 0, "updated": 0, "unchanged": 2} and _checks(env, again.job) == []


def test_another_amount_for_a_payment_in_cip_waits_and_changes_nothing_until_then(env):  # noqa: F811
    code = _code(env, 1)
    _import(env, [_row(env, code, "01", cn="CN")])
    [paid] = _paid(env, code)
    newer = [_row(env, code, "01", cn="CN", amount=70)]
    job = _import(env, newer).job
    [check] = _checks(env, job)
    assert [s["amount"] for s in check["stored"]] == [100] and [r["amount"] for r in check["rows"]] == [70]
    assert _said(env, code) == [(code, 100.0, f"CN{env.tag}", "closed")]
    _decide(env, job, (check["group"], "keep"))
    _load(env, job)
    assert _said(env, code)[0][1] == 100
    # Said again by the same file: nobody has to answer twice.
    second = _import(env, newer)
    assert _checks(env, second.job)[0]["decided"]["choice"] == "keep" and _said(env, code)[0][1] == 100
    _decide(env, second.job, (check["group"], _option(_checks(env, second.job)[0], "use:")))
    _load(env, second.job)
    assert [(p.id, float(p.amount)) for p in _paid(env, code)] == [(paid.id, 70.0)]


def test_a_third_file_with_a_new_amount_asks_again(env):  # noqa: F811
    code = _code(env, 1)
    _import(env, [_row(env, code, "01")])
    job = _read(env, [_row(env, code, "01", amount=70)])
    _decide(env, job, (_checks(env, job)[0]["group"], "keep"))
    third = _read(env, [_row(env, code, "01", amount=80)])
    assert _checks(env, third)[0]["decided"] is None


def test_an_ignored_name_and_a_check_do_not_undo_each_other(env):  # noqa: F811
    code, leave = _code(env, 1), "Leave Out " + env.tag
    job = _read(env, [_row(env, code, "01", customer=leave), _row(env, code, "01", amount=40, customer=leave),
                      _row(env, code, "02", amount=5, customer=leave)])
    _bulk(env, "ignore", "customer", [leave], job=job)
    _bulk(env, "restore", "customer", [leave], job=job)
    out = _load(env, job)
    assert _said(env, code) == [(code, 5.0, None, "closed")] and out["file_account"]["to_check"]["rows"] == 2


def test_an_old_list_and_a_strange_choice_are_refused(env):  # noqa: F811
    code = _code(env, 1)
    job = _read(env, [_row(env, code, "01"), _row(env, code, "01", amount=40)])
    [check] = _checks(env, job)
    assert _refused(lambda: _decide(env, job, (check["group"], "keep"), revision="old"))["error"] == "list_changed"
    _refused(lambda: _decide(env, job, (check["group"], "keep")))  # nothing is stored to keep
    _refused(lambda: _decide(env, job, ("pay:other", "separate")))
    assert _checks(env, job)[0]["decided"] is None


def test_a_decision_for_a_payment_that_changed_since_is_refused(env):  # noqa: F811
    code = _code(env, 1)
    _import(env, [_row(env, code, "01")])
    job = _read(env, [_row(env, code, "01", amount=70)])
    [check] = _checks(env, job)
    _paid(env, code)[0].amount = 55
    _refused(lambda: _decide(env, job, (check["group"], _option(check, "use:"))))


# --------------------------------------------------------------------------- files without these numbers

SMALL = ["Case ID", "CN No", "Subject", "Target Audience Name", "Amount", "Currency", "Payment Status"]


def test_a_file_without_numbers_counts_once_in_any_row_order(env):  # noqa: F811
    code = _code(env, 1)

    def row(cn, amount, subject="s", status="Closed"):
        return [code, cn and f"{cn}{env.tag}", subject, env.a.name, amount, "USD", status]

    rows = [row("CN1", 100), row("CN1", 40), row(None, 7, "a"), row(None, 8, "b", "To be applied")]
    _import(env, rows, headers=SMALL)
    total = sum(float(p.amount) for p in _paid(env, code))
    assert total == 155
    out = _import(env, [row(None, 1, "new"), *rows[::-1]], headers=SMALL)
    assert out.outcomes == {"created": 1, "updated": 0, "unchanged": 4}
    # The one that waited gets its credit note: the same payment.
    rows[3] = row("CN9", 8, "b")
    out = _import(env, [row(None, 1, "new"), *rows], headers=SMALL)
    assert out.outcomes == {"created": 0, "updated": 1, "unchanged": 4}


def test_a_payment_loaded_without_numbers_is_the_same_in_the_file_with_numbers(env):  # noqa: F811
    code = _code(env, 1)
    _import(env, [[code, "CN1" + env.tag, "s", env.a.name, 100, "USD", "Closed"]], headers=SMALL)
    out = _import(env, [_row(env, code, "04", amount=3), _row(env, code, "01", cn="CN1")])
    assert out.outcomes["created"] == 1 and len(_paid(env, code)) == 2


def test_two_imports_read_before_either_is_applied_give_one_payment(env):  # noqa: F811
    code = _code(env, 1)
    first = _read(env, [[code, None, "s", env.a.name, 100, "USD", "To be applied"]], headers=SMALL)
    second = _read(env, [[code, "CN1" + env.tag, "s", env.a.name, 100, "USD", "Closed"]], headers=SMALL)
    _load(env, first)
    out = _load(env, second)
    assert out["outcomes"]["created"] == 0 and _said(env, code) == [(code, 100.0, "CN1" + env.tag, "closed")]


def test_no_other_payment_is_touched(env):  # noqa: F811
    others = select(func.count()).select_from(Paid)
    before = env.db.scalar(others)
    _import(env, _first(env))
    assert env.db.scalar(others) == before + 5


def test_a_deduction_number_that_comes_later_is_the_same_payment(env):  # noqa: F811
    one = _code(env, 1)
    _import(env, [_row(env, one, "01", None)])
    ids = [p.id for p in _paid(env, one)]
    assert _import(env, [_row(env, one, "01", 1, cn="CN")]).outcomes == {"created": 0, "updated": 1, "unchanged": 0}
    assert [p.id for p in _paid(env, one)] == ids
    assert _said(env, one) == [(one, 100.0, f"CN{env.tag}", "closed")]
    # And a file where the number is missing again.
    assert _import(env, [_row(env, one, "01", None, cn="CN")]).outcomes["created"] == 0


def test_a_missing_deduction_number_with_another_amount_waits_for_a_person(env):  # noqa: F811
    one = _code(env, 1)
    _import(env, [_row(env, one, "01", None)])
    again = _import(env, [_row(env, one, "01", 1, amount=60), _row(env, one, "01", 2, amount=40), _row(env, one, "02", amount=5)])
    assert again.outcomes["created"] == 1  # application 02
    assert [len(c["rows"]) for c in _checks(env, again.job)] == [2]
    assert _said(env, one) == [(one, 5.0, None, "closed"), (one, 100.0, None, "closed")]


def test_rows_that_differ_only_in_a_comment_are_one_payment_and_counted_as_repeated(env):  # noqa: F811
    one = _code(env, 1)
    headers = [*HEADERS, "Latest Comment"]
    rows = [[*_row(env, one, "01"), "first"], [*_row(env, one, "01"), "second"], [*_row(env, one, "02", amount=5), None]]
    got = _import(env, rows, headers=headers)
    assert got.outcomes["created"] == 2 and _checks(env, got.job) == []
    assert _said(env, one) == [(one, 5.0, None, "closed"), (one, 100.0, None, "closed")]
    assert _summary(env, got.job)["file_account"]["repeated"]["rows"] == 1


def test_equal_rows_without_numbers_that_wait_for_a_person_are_all_shown(env):  # noqa: F811
    """Nothing says they are one payment, so none may disappear behind another."""
    one = _code(env, 1)
    headers = [*HEADERS, "Latest Comment"]
    _import(env, [_row(env, one, "01", cn="CN", amount=30)])
    rows = [[*_row(env, one, None, cn="CN"), "first"], [*_row(env, one, None, cn="CN"), "second"]]
    got = _import(env, rows, headers=headers)
    (check,) = _checks(env, got.job)
    assert [r["amount"] for r in check["rows"]] == [100.0, 100.0]
    _decide(env, got.job, (check["group"], "separate"))
    assert _load(env, got.job)["outcomes"]["created"] == 2
    assert sum(amount for _c, amount, *_r in _said(env, one)) == 230.0

#!/usr/bin/env python3
"""Mark listing readings whose price was never the product's price as failed (BACKLOG-342).

The old reader took the first digits after an "R" anywhere in the page source: picture addresses, tokens,
other products. The rule: read the saved page again with the current reader. When that finds another price,
or none, the stored one was misread. Only readings from the old text fallback are looked at.

A reading without its own page was stored as "unchanged": it follows the saved page before it with the same
listing and price. A price under the reader's own lower limit is misread as well. Anything that cannot be
checked is left alone and counted.

Nothing is deleted. The price moves to ``parse_flags.misread_price`` and --undo puts it back.

  python scripts/ops/mark_misread_listing_prices.py --db cip_test --site amazon                     shows only
  python scripts/ops/mark_misread_listing_prices.py --db cip_test --site amazon --expect 9 --apply  writes
  python scripts/ops/mark_misread_listing_prices.py --db cip_test --site amazon --undo --expect 9 --apply

Stops when the count is not --expect, or while an import or an apply runs. ``cip`` needs --allow-cip.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(API_ROOT))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.sync_url import sqlalchemy_sync_engine_url  # noqa: E402
from app.services.listing_capture.observation import (  # noqa: E402
    LOWEST_PRICE,
    decompress_snapshot,
    parse_snapshot_text,
)
from scripts.ops.prove_job_delete_restore_clone import swap_db  # noqa: E402

# How the old reader says it guessed from the page text. Structured prices are never looked at.
TEXT_METHODS = ("html_zar", "html_regex")
_OF_SITE = "o.listing_id in (select id from customer_listing where marketplace = :site)"


def read_again(page: tuple[int, bytes]) -> tuple[int, float | None]:
    return page[0], parse_snapshot_text(decompress_snapshot(page[1]), marketplace="").price


@dataclass
class Found:
    misread: dict[int, str] = field(default_factory=dict)  # reading id -> why
    kept: list[int] = field(default_factory=list)  # the page shows this price
    unknown: list[int] = field(default_factory=list)
    prices: dict[int, float] = field(default_factory=dict)
    page_price: dict[int, float | None] = field(default_factory=dict)


def find(session: Session, site: str, workers: int = 4) -> Found:
    rows = session.execute(
        text(
            f"""select o.id, o.listing_id, o.extracted_price, o.raw_snapshot,
                       o.parse_flags->>'snapshot_skipped' as skipped
                from listing_observation o
                where {_OF_SITE} and o.parse_status = 'ok' and o.extracted_price is not null
                  and o.parse_flags->>'method' = any(:methods)
                order by o.listing_id, o.fetched_at, o.id"""
        ),
        {"site": site, "methods": list(TEXT_METHODS)},
    ).all()
    pages = [(r.id, bytes(r.raw_snapshot)) for r in rows if r.raw_snapshot is not None]
    if len(pages) > 50:
        with ProcessPoolExecutor(workers) as pool:
            again = dict(pool.map(read_again, pages, chunksize=20))
    else:
        again = dict(map(read_again, pages))

    out = Found(page_price=again)
    verdict: dict[tuple[int, float], bool] = {}  # (listing, price) -> misread, from the last saved page
    for r in rows:
        price = float(r.extracted_price)
        out.prices[r.id] = price
        key = (r.listing_id, price)
        if r.id in again:
            now = again[r.id]
            verdict[key] = now is None or abs(now - price) > 0.005
            why = "the saved page has no price" if now is None else f"the saved page says {now:g}"
        elif r.skipped == "unchanged" and key in verdict:
            why = "the same as a misread saved page"
        elif price < LOWEST_PRICE:
            out.misread[r.id] = f"below {LOWEST_PRICE}"
            continue
        else:
            out.unknown.append(r.id)
            continue
        if verdict[key]:
            out.misread[r.id] = why
        else:
            out.kept.append(r.id)
    return out


def mark(session: Session, found: Found, *, actor: str) -> int:
    return session.execute(
        text(
            """update listing_observation o
               set parse_status = 'parse_failed', extracted_price = null,
                   parse_flags = coalesce(o.parse_flags, '{}'::jsonb) || jsonb_build_object('misread_price',
                     jsonb_build_object('price', o.extracted_price::text, 'why', m.why, 'by', cast(:actor as text), 'at', now()))
               from unnest(cast(:ids as int[]), cast(:why as text[])) as m(id, why)
               where o.id = m.id and o.parse_status = 'ok'"""
        ),
        {"ids": list(found.misread), "why": list(found.misread.values()), "actor": actor},
    ).rowcount


def undo(session: Session, site: str) -> int:
    return session.execute(
        text(
            f"""update listing_observation o
                set parse_status = 'ok', extracted_price = (o.parse_flags->'misread_price'->>'price')::numeric,
                    parse_flags = o.parse_flags - 'misread_price'
                where {_OF_SITE} and o.parse_status = 'parse_failed' and o.parse_flags->'misread_price' is not null"""
        ),
        {"site": site},
    ).rowcount


def show(session: Session, site: str, found: Found) -> None:
    ids = list(found.misread)
    why = Counter(w if w.startswith(("below", "the same", "the saved page has")) else "the saved page says another price"
                  for w in found.misread.values())
    print(f"{site}: {len(ids)} misread, {len(found.kept)} right, {len(found.unknown)} cannot be checked")
    for reason, n in why.most_common():
        print(f"  {n:>6}  {reason}")
    own = [i for i, p in found.page_price.items() if p is not None]
    print(f"  saved pages that show the product's own price: {len(own)}, stored the same: "
          f"{sum(1 for i in own if abs(found.page_price[i] - found.prices[i]) <= 0.005)}")
    if ids:
        marked = [found.prices[i] for i in ids]
        print(f"  prices marked: {min(marked):g} to {max(marked):g}")
        for i in sorted(own, key=lambda i: found.prices[i])[:: max(1, len(own) // 8)]:
            print(f"    reading {i}: stored {found.prices[i]:g}, page {found.page_price[i]:g}")
    others = session.execute(
        text(
            """select l.marketplace, count(*), min(o.extracted_price), max(o.extracted_price)
               from listing_observation o join customer_listing l on l.id = o.listing_id
               where o.parse_status = 'ok' and o.extracted_price is not null and not (o.id = any(cast(:ids as int[])))
               group by 1 order by 1"""
        ),
        {"ids": ids},
    ).all()
    print("  prices kept, per site: " + ("; ".join(f"{s} {n} ({lo:g} to {hi:g})" for s, n, lo, hi in others) or "none"))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--db", default="cip_test")
    p.add_argument("--site", required=True)
    p.add_argument("--expect", type=int)
    p.add_argument("--actor", default="ops:mark_misread_listing_prices")
    p.add_argument("--undo", action="store_true")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--allow-cip", action="store_true")
    a = p.parse_args()
    if a.apply and a.expect is None:
        raise SystemExit("STOP: --apply needs --expect, the count from the preview")
    if a.db == "cip" and a.apply and not a.allow_cip:
        raise SystemExit("STOP: writing on cip needs --allow-cip")
    engine = create_engine(sqlalchemy_sync_engine_url(swap_db(get_settings().database_url_sync, a.db)))
    with Session(engine) as session:
        name = session.scalar(text("select current_database()"))
        print("current_database():", name)
        if name != a.db:
            raise SystemExit("STOP: not the database that was asked for")
        if a.apply:
            running = session.execute(text("select id from import_job where status in ('running', 'queued')")).all()
            if running:
                raise SystemExit(f"STOP: an import is running: {[r.id for r in running]}")
        if a.undo:
            done = undo(session, a.site)
        else:
            found = find(session, a.site)
            show(session, a.site, found)
            done = mark(session, found, actor=a.actor) if a.apply else len(found.misread)
        if a.expect is not None and done != a.expect:
            session.rollback()
            raise SystemExit(f"STOP: {done} readings, {a.expect} expected. Nothing written.")
        if a.apply:
            session.commit()
            print(f"{done} readings {'restored' if a.undo else 'marked'}.")
        else:
            session.rollback()
            print(f"{done} readings would be {'restored' if a.undo else 'marked'}. Nothing written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Every approved name CIP holds for a customer, ranked for name search and checked for matching.

One list serves the name search, the Preview match and the Apply match, so they cannot disagree.

Held names, best first:

1. approved global aliases, then the names of customers merged into this one,
2. dealer-group names (the trading-as part first, then the full name),
3. source-scoped aliases (a distributor or report token),
4. names the customer-name normaliser reads as one already listed ("Acme Corp" beside "Acme"),
5. what is left of a report label ("Q3 Acme RFP") once its label words are removed.

A **label word** is learned from the tenant's own data, never listed in code: it appears in the
aliases of two or more customers whose own names do not contain it, and is (almost) never part of a
customer name. "Q3" and "RFP" qualify; "Corp" does not, because customers are named with it.

A name identifies a site only by exact equality of its keys, for review only (``scoring``). A key
that another customer also holds identifies neither of them, and a key under four characters is too
short to identify anyone; both stay searchable.

``rank_names`` and ``label_words`` are pure. ``load_held_names`` reads the database, never writes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dimensions import DimCustomer
from app.models.import_distributor_si import CustomerSourceTokenAlias
from app.services.imports.dsi_customer_name_normalization import split_trading_as_raw_parts
from app.services.listing_capture.web_discovery.scoring import customer_keys, written_keys

MIN_MATCH_KEY = 4
_MIN_LABEL_CUSTOMERS = 2
# A label word may appear in at most one customer name per this many customers that use it as a label.
_LABEL_TO_NAME_RATIO = 10
_MERGE_CHAIN_DEPTH = 5
_MAX_MERGED = 50
_WORD = re.compile(r"[a-z0-9]+")
_EDGE_PUNCTUATION = " \t-–—_/|:;,.=&+"


@dataclass(frozen=True)
class AliasRow:
    customer_id: int
    raw_token: str
    dealer_group: str | None = None
    # No source and no distributor: a name for the customer everywhere.
    is_global: bool = False


@dataclass
class HeldNames:
    """``search``: other names than the stored one, best first. ``match``: key -> the name it came
    from, for keys that may identify a site (review only). ``guess``: names a domain may be built
    from (not label remainders, and no key shared with another customer)."""

    search: list[str] = field(default_factory=list)
    match: dict[str, str] = field(default_factory=dict)
    guess: list[str] = field(default_factory=list)


def _words(value: str) -> list[str]:
    return _WORD.findall(value.lower())


def _tidy(value: str | None) -> str:
    return " ".join((value or "").split())


def _token_text(row: AliasRow) -> str | None:
    """The alias text, or None when it only repeats the dealer group (``dealer_group=<name>``)."""
    token = _tidy(row.raw_token)
    if row.dealer_group and token.casefold().endswith("=" + _tidy(row.dealer_group).casefold()):
        return None
    return token or None


def label_words(aliases: Iterable[AliasRow], names: dict[int, str]) -> frozenset[str]:
    """Words the tenant's reports put around customer names, learned from the data."""
    named: dict[str, int] = defaultdict(int)
    own = {cid: set(_words(name)) for cid, name in names.items()}
    for words in own.values():
        for word in words:
            named[word] += 1
    around: dict[str, set[int]] = defaultdict(set)
    for row in aliases:
        for word in _words(_token_text(row) or ""):
            if word not in own.get(row.customer_id, ()):
                around[word].add(row.customer_id)
    return frozenset(
        word
        for word, customers in around.items()
        if len(customers) >= _MIN_LABEL_CUSTOMERS
        and named.get(word, 0) * _LABEL_TO_NAME_RATIO <= len(customers)
    )


def _without_labels(value: str, labels: frozenset[str]) -> str:
    kept = re.sub(
        r"[A-Za-z0-9]+", lambda m: " " if m.group(0).lower() in labels else m.group(0), value
    )
    return _tidy(kept).strip(_EDGE_PUNCTUATION)


def rank_names(
    stored: str,
    aliases: Iterable[AliasRow],
    merged: Iterable[str],
    labels: frozenset[str],
) -> tuple[list[str], set[str]]:
    """The other names, best first and unique, and which of them are label remainders."""
    rows = list(aliases)
    tiers: list[str] = [t for row in rows if row.is_global and (t := _token_text(row))]
    tiers += [_tidy(name) for name in merged]
    groups = [_tidy(row.dealer_group) for row in rows if row.dealer_group]
    tiers += [parts[1] for group in groups if (parts := split_trading_as_raw_parts(group))]
    tiers += groups
    scoped = [t for row in rows if not row.is_global and (t := _token_text(row))]
    tiers += scoped

    seen_text = {_tidy(stored).casefold()}
    seen_keys = set(customer_keys(stored)[:1])
    fresh: list[str] = []
    repeats: list[str] = []
    remainders: list[str] = []
    for value in tiers:
        text = value.strip()
        if set(_words(text)) & labels:
            text = _without_labels(text, labels)
            if text:
                remainders.append(text)
            continue
        if not _words(text) or text.casefold() in seen_text:
            continue
        seen_text.add(text.casefold())
        key = (customer_keys(text) or [""])[0]
        if key in seen_keys:
            repeats.append(text)
            continue
        seen_keys.add(key)
        fresh.append(text)
    left: list[str] = []
    for text in remainders:
        key = (customer_keys(text) or [""])[0]
        if key and key not in seen_keys and text.casefold() not in seen_text:
            seen_keys.add(key)
            seen_text.add(text.casefold())
            left.append(text)
    ordered = fresh + repeats
    # An abbreviation of three characters or fewer finds and identifies nothing by itself.
    short = [t for t in ordered + left if len("".join(_words(t))) < MIN_MATCH_KEY]
    return (
        [t for t in ordered if t not in short] + [t for t in left if t not in short] + short,
        set(left),
    )


def match_keys(names: Iterable[str]) -> dict[str, str]:
    """The keys held names can identify a site by, each with the first name it came from."""
    out: dict[str, str] = {}
    for name in names:
        for key in [*written_keys(name), *customer_keys(name)]:
            if len(key) >= MIN_MATCH_KEY:
                out.setdefault(key, name)
    return out


def unshared(keys: dict[str, str], others: Iterable[str]) -> dict[str, str]:
    """The keys that no other customer also holds."""
    heads = {key[:MIN_MATCH_KEY] for key in keys}
    taken: set[str] = set()
    for other in others:
        compact = "".join(_words(other.replace("&", " and ")))
        # Cheap filter first: the full key comparison runs only where it could match.
        if any(head in compact for head in heads):
            taken |= keys.keys() & match_keys([other]).keys()
    return {key: name for key, name in keys.items() if key not in taken}


# --------------------------------------------------------------------------- database reads


def merged_customers(session: Session, tenant_id: str, customer_id: int) -> list[tuple[int, str]]:
    """Customers merged into ``customer_id``, following merge chains (oldest id first)."""
    found: list[tuple[int, str]] = []
    seen = {int(customer_id)}
    frontier = {int(customer_id)}
    for _ in range(_MERGE_CHAIN_DEPTH):
        rows = session.execute(
            select(DimCustomer.id, DimCustomer.name)
            .where(
                DimCustomer.tenant_id == tenant_id,
                DimCustomer.merged_into_customer_id.in_(sorted(frontier)),
            )
            .order_by(DimCustomer.id)
            .limit(_MAX_MERGED)
        ).all()
        frontier = {int(row.id) for row in rows} - seen
        seen |= frontier
        found += [(int(row.id), str(row.name)) for row in rows if row.name and int(row.id) in frontier]
        if not frontier or len(found) >= _MAX_MERGED:
            break
    return found[:_MAX_MERGED]


def load_held_names(session: Session, customer: DimCustomer) -> HeldNames:
    """Every approved name held for ``customer``, whatever its source or distributor."""
    tenant_id, customer_id = str(customer.tenant_id), int(customer.id)
    stored = str(customer.name or "")
    merged = merged_customers(session, tenant_id, customer_id)
    family = {customer_id, *(cid for cid, _name in merged)}
    rows = [
        AliasRow(
            customer_id=int(row.customer_id),
            raw_token=str(row.raw_token or ""),
            dealer_group=row.dealer_group_token or None,
            is_global=row.source_definition_id is None and row.distributor_id is None,
        )
        for row in session.execute(
            select(
                CustomerSourceTokenAlias.customer_id,
                CustomerSourceTokenAlias.raw_token,
                CustomerSourceTokenAlias.dealer_group_token,
                CustomerSourceTokenAlias.source_definition_id,
                CustomerSourceTokenAlias.distributor_id,
            )
            .where(
                CustomerSourceTokenAlias.tenant_id == tenant_id,
                CustomerSourceTokenAlias.status == "approved",
            )
            .order_by(CustomerSourceTokenAlias.id)
        ).all()
    ]
    names = {
        int(row.id): str(row.name or "")
        for row in session.execute(
            select(DimCustomer.id, DimCustomer.name).where(DimCustomer.tenant_id == tenant_id)
        ).all()
    }
    search, remainders = rank_names(
        stored,
        [row for row in rows if row.customer_id in family],
        [name for _cid, name in merged],
        label_words(rows, names),
    )
    others = [name for cid, name in names.items() if cid not in family]
    for row in rows:
        if row.customer_id not in family:
            others += [text for text in (_token_text(row), row.dealer_group) if text]
    match = unshared(match_keys([stored, *search]), others)
    return HeldNames(
        search=search,
        match=match,
        guess=[
            name
            for name in search
            if name not in remainders and (keys := match_keys([name])) and keys.keys() <= match.keys()
        ],
    )

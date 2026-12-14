"""CIP's product matcher (the product resolution standard).

``resolve_product_by_identifiers`` is the single matcher (Warren 2026-12-07 and 2026-12-10, D-068).
Customer sell-through uses it for both its identifier columns and its older single column. DSI,
shipments, the cost file, CPOR and line-ups keep their own resolvers for now and are compared with
this one in shadow only.

1. Input: every identifier on the row by slot, the row date and the row's customer (through the
   customer article alias lookup the caller passes).
2. Exact keys on both sides (``product_identifier_keys``). A key that misses may peel one final
   "-"/"_" segment (accepted only for exactly one product on a full-code field) or yield model codes
   embedded in longer text. Nothing fuzzy; more than one product is ambiguous.
3. A barcode that names exactly one product decides. Other identifiers are evidence; any that
   disagree are flagged ``identifier_disagrees_with_barcode`` and never block.
4. A barcode that names several products (running change): the other identifiers pick among them.
5. A barcode that names nothing is flagged ``barcode_missing_in_catalogue``; the other identifiers
   must agree on one product, which resolves only when it has no barcode in the catalogue. A
   different catalogue barcode makes it a ready suggestion for the steward, never a resolution.
   A GS1 restricted-circulation number (EAN-13 020-029, 040-049, 200-299; UPC-A 2 and 4: a
   retailer's in-store code) is no barcode: it abstains (``abstained``), sets off no step 5 and
   is never looked up or stored as an alias (Warren 2026-12-11, D-068 addendum).
6. Several products left: lifecycle eligibility as of the row date (DSI's rules), else a shortlist.
   Lifecycle never rejects a single match: it resolves and is flagged. Shipment history is not
   used here: DSI's tie-break is scoped by distributor, not by the row's customer.
7. Steward-approved ProductAlias binds the non-barcode identifiers; the customer's dated article
   aliases come in through ``customer_code_alias``. A barcode match beats both.
8. Every outcome carries per-identifier evidence (``to_json``).

All lookups are in memory: the exact-key maps are derived once per loaded index (the index and its
cache are unchanged).

``resolve_product_id_single_match`` is the older single-token tier walk that line-ups, the CST
article alias import and the catalogue gap resolver still use. It is unchanged.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    _product_eligible_for_dsi_auto,
    _product_token_key,
)
from app.services.imports.product_identifier_keys import (
    embedded_model_keys,
    exact_key,
    is_restricted_circulation_barcode,
    peeled_key,
)


def resolve_product_id_single_match(idx: ProductResolutionIndex, token: str) -> int | None:
    """Resolve a raw product token to dim_product.id when exactly one PM row matches a tier."""
    key = _product_token_key(token)
    if not key:
        return None
    if key in idx.sku_to_id:
        return int(idx.sku_to_id[key])
    part_ids = idx.part_number_to_ids.get(key)
    if part_ids and len(part_ids) == 1:
        return int(part_ids[0])
    ean_ids = idx.ean_to_ids.get(key)
    if ean_ids and len(ean_ids) == 1:
        return int(ean_ids[0])
    upc_ids = idx.upc_to_ids.get(key)
    if upc_ids and len(upc_ids) == 1:
        return int(upc_ids[0])
    sm_ids = idx.sales_model_name_to_ids.get(key)
    if sm_ids and len(sm_ids) == 1:
        return int(sm_ids[0])
    return None


# --------------------------------------------------------------------------- identifier slots

#: Slot order of a row's identifiers (Warren 2026-10-19). The customer's own product code is last:
#: it resolves through the customer's aliases, not through Product Master.
SLOT_PART_NUMBER = "part_number"
SLOT_BARCODE = "barcode"
SLOT_SALES_MODEL = "sales_model"
SLOT_ANY = "any_identifier"  # older layouts: one column that may hold any identifier
SLOT_CUSTOMER_CODE = "customer_code"
SLOT_ORDER: tuple[str, ...] = (
    SLOT_PART_NUMBER,
    SLOT_BARCODE,
    SLOT_SALES_MODEL,
    SLOT_ANY,
    SLOT_CUSTOMER_CODE,
)

#: Product Master fields that hold a whole product code. Peeled and embedded keys match only these.
FULL_CODE_FIELDS: tuple[str, ...] = ("sku", "part_number", "sales_model_name")
_BARCODE_FIELDS: tuple[str, ...] = ("ean", "upc")
#: Family names a sales model column may also carry: exact key only, never peeled or embedded.
_FAMILY_FIELDS: dict[str, tuple[str, ...]] = {SLOT_SALES_MODEL: ("model_name", "marketing_name")}

STATUS_UNIQUE = "unique"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_NO_MATCH = "no_match"
#: A restricted-circulation number in the barcode slot: counts as no barcode (D-068 addendum).
STATUS_ABSTAINED = "abstained"

RESULT_RESOLVED = "resolved"
RESULT_SUGGESTED = "suggested"
RESULT_CONFLICT = "conflict"
RESULT_AMBIGUOUS = "ambiguous"
RESULT_UNMATCHED = "unmatched"

TIER_CONFLICT = "identifier_conflict"
TIER_BARCODE_OVERRIDE = "barcode_override"
TIER_BARCODE_DIFFERS = "barcode_differs"
TIER_AGREEMENT = "identifier_agreement"
TIER_LIFECYCLE = "lifecycle_narrowed"

MATCH_EXACT = "exact"
MATCH_PEELED = "peeled"
MATCH_EMBEDDED = "embedded"
MATCH_STEWARD_ALIAS = "steward_alias"
MATCH_CUSTOMER_ALIAS = "customer_alias"
MATCH_RESTRICTED_CIRCULATION = "restricted_circulation"

FLAG_DISAGREES_WITH_BARCODE = "identifier_disagrees_with_barcode"
FLAG_BARCODE_MISSING = "barcode_missing_in_catalogue"
FLAG_OUTSIDE_LIFECYCLE = "outside_lifecycle_dates"
FLAG_NARROWED_BY_LIFECYCLE = "narrowed_by_lifecycle"

SUGGEST_CATALOGUE_BARCODE_DIFFERS = "catalogue_barcode_differs"
SUGGEST_SHORTLIST = "shortlist"

#: Step 6's shipment tie-break is not applied to sell-through (recorded on every narrowing).
SHIPMENT_TIEBREAK_SKIPPED = "skipped_not_customer_scoped"

_BARCODE_TIERS = frozenset({"ean", "upc", "ean_upc"})


@dataclass(frozen=True)
class IdentifierOutcome:
    """What one identifier on a row matched."""

    slot: str
    token: str
    status: str
    tier: str | None = None
    product_ids: tuple[int, ...] = ()
    match: str | None = None
    key: str | None = None
    peeled_ending: str | None = None

    @property
    def is_barcode(self) -> bool:
        """The row's barcode column, or an older single column holding a catalogue barcode."""
        return self.slot == SLOT_BARCODE or self.tier in _BARCODE_TIERS

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slot": self.slot,
            "token": self.token,
            "status": self.status,
            "tier": self.tier,
            "product_ids": list(self.product_ids),
        }
        if self.match:
            out["match"] = self.match
        if self.key:
            out["key"] = self.key
        if self.peeled_ending:
            out["peeled_ending"] = self.peeled_ending
        return out


@dataclass(frozen=True)
class ProductIdentifierMatch:
    """The decision and the evidence used for it."""

    result: str
    product_id: int | None
    tier: str | None
    outcomes: tuple[IdentifierOutcome, ...] = field(default_factory=tuple)
    overridden_slots: tuple[IdentifierOutcome, ...] = field(default_factory=tuple)
    flags: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    suggested_product_ids: tuple[int, ...] = field(default_factory=tuple)
    suggestion_reason: str | None = None
    narrowing: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "result": self.result,
            "product_id": self.product_id,
            "tier": self.tier,
            "outcomes": [o.to_json() for o in self.outcomes],
        }
        if self.overridden_slots:
            result["override"] = SLOT_BARCODE
            result["overridden_slots"] = [o.to_json() for o in self.overridden_slots]
        if self.flags:
            result["flags"] = [dict(f) for f in self.flags]
        if self.suggested_product_ids:
            result["suggested_product_ids"] = list(self.suggested_product_ids)
            result["suggestion_reason"] = self.suggestion_reason
        if self.narrowing:
            result["narrowing"] = dict(self.narrowing)
        return result


# --------------------------------------------------------------------------- exact-key maps


@dataclass(frozen=True)
class _ExactMaps:
    """Exact keys of every Product Master field, derived from one loaded index."""

    by_field: dict[str, dict[str, tuple[int, ...]]]
    #: product id -> its catalogue barcodes (EAN and UPC keys as the index holds them)
    barcodes_by_product: dict[int, tuple[str, ...]]


_MAPS: dict[int, tuple[weakref.ref, _ExactMaps]] = {}


def _exact_maps(idx: ProductResolutionIndex) -> _ExactMaps:
    """Additional maps for this index, built on first use and kept while the index lives.

    Read only by this matcher. The index's own maps (``_product_token_key`` keys) are not changed.
    """
    held = _MAPS.get(id(idx))
    if held is not None and held[0]() is idx:
        return held[1]
    # SKUs from the product rows: ``sku_to_id`` keeps one id per key, so two SKUs that differ only
    # in case would collapse there and look unique here.
    skus: dict[str, list[int]] = {k: [int(v)] for k, v in idx.sku_to_id.items()}
    for pid, row in idx.products_by_id.items():
        if getattr(row, "sku", None):
            skus.setdefault(str(row.sku), []).append(int(pid))
    sources: dict[str, Mapping[str, Iterable[int]]] = {
        "sku": skus,
        "part_number": idx.part_number_to_ids,
        "sales_model_name": idx.sales_model_name_to_ids,
        "model_name": idx.model_name_to_ids,
        "marketing_name": idx.marketing_name_to_ids,
        "ean": idx.ean_to_ids,
        "upc": idx.upc_to_ids,
    }
    by_field: dict[str, dict[str, tuple[int, ...]]] = {}
    for name, source in sources.items():
        buckets: dict[str, set[int]] = {}
        for key, ids in source.items():
            normal = exact_key(key)
            if normal:
                buckets.setdefault(normal, set()).update(int(i) for i in ids)
        by_field[name] = {k: tuple(sorted(v)) for k, v in buckets.items()}
    barcodes: dict[int, set[str]] = {}
    for name in _BARCODE_FIELDS:
        for key, ids in sources[name].items():
            for pid in ids:
                barcodes.setdefault(int(pid), set()).add(str(key))
    maps = _ExactMaps(by_field, {pid: tuple(sorted(keys)) for pid, keys in barcodes.items()})
    key = id(idx)
    _MAPS[key] = (weakref.ref(idx), maps)
    weakref.finalize(idx, _MAPS.pop, key, None)
    return maps


def _found(
    maps: _ExactMaps, fields: tuple[str, ...], key: str
) -> tuple[tuple[int, ...], list[str]]:
    """Products holding ``key`` on any of ``fields``, and the fields holding it (in order)."""
    ids: set[int] = set()
    names: list[str] = []
    for name in fields:
        hit = maps.by_field[name].get(key)
        if hit:
            ids.update(hit)
            names.append(name)
    return tuple(sorted(ids)), names


def _outcome(
    slot: str,
    token: str,
    key: str,
    ids: tuple[int, ...],
    names: list[str],
    match: str,
    ending: str | None = None,
) -> IdentifierOutcome:
    if not ids:
        return IdentifierOutcome(slot, token, STATUS_NO_MATCH, key=key or None)
    tier = "ean_upc" if set(names) == set(_BARCODE_FIELDS) else names[0]
    status = STATUS_UNIQUE if len(ids) == 1 else STATUS_AMBIGUOUS
    return IdentifierOutcome(slot, token, status, tier, ids, match, key, ending)


def _match_barcode(maps: _ExactMaps, slot: str, token: str) -> IdentifierOutcome:
    key = exact_key(token)
    ids, names = _found(maps, _BARCODE_FIELDS, key)
    return _outcome(slot, token, key, ids, names, MATCH_EXACT)


def _match_code(
    idx: ProductResolutionIndex,
    maps: _ExactMaps,
    slot: str,
    token: str,
    customer_memory: Callable[[str], int | None] | None = None,
    *,
    use_steward_alias: bool = True,
) -> IdentifierOutcome:
    """A part number, sales model or older single-column value.

    A steward-approved ProductAlias binds the token unless the row's customer holds its own alias
    for it: the customer's memory is unchanged and is applied by the caller.
    """
    if slot == SLOT_ANY:
        as_barcode = _match_barcode(maps, slot, token)
        if as_barcode.product_ids:
            return as_barcode
    raw = _product_token_key(token)
    steward = idx.steward_alias_by_key.get(raw) if use_steward_alias else None
    if steward is not None and customer_memory is not None and customer_memory(token) is not None:
        steward = None
    if steward is not None:
        return IdentifierOutcome(
            slot,
            token,
            STATUS_UNIQUE,
            MATCH_STEWARD_ALIAS,
            (int(steward),),
            MATCH_STEWARD_ALIAS,
            raw,
        )

    # Every field this slot may name, together: an exact hit is unique only when one product holds
    # the key across all of them (full codes, and for a sales model the model and marketing names).
    key = exact_key(token)
    ids, names = _found(maps, FULL_CODE_FIELDS + _FAMILY_FIELDS.get(slot, ()), key)
    if ids:
        return _outcome(slot, token, key, ids, names, MATCH_EXACT)

    peeled = peeled_key(token)
    if peeled is not None:
        base, ending = peeled
        ids, names = _found(maps, FULL_CODE_FIELDS, base)
        if len(ids) == 1:
            return _outcome(slot, token, base, ids, names, MATCH_PEELED, ending)

    embedded: set[int] = set()
    embedded_names: list[str] = []
    embedded_keys: list[str] = []
    for code in embedded_model_keys(token):
        if code == key:
            continue
        ids, names = _found(maps, FULL_CODE_FIELDS, code)
        if ids:
            embedded.update(ids)
            embedded_names.extend(n for n in names if n not in embedded_names)
            embedded_keys.append(code)
    if embedded:
        return _outcome(
            slot,
            token,
            ",".join(embedded_keys),
            tuple(sorted(embedded)),
            embedded_names,
            MATCH_EMBEDDED,
        )
    return IdentifierOutcome(slot, token, STATUS_NO_MATCH, key=key or None)


def _ordered_identifiers(
    identifiers: Mapping[str, str | None] | Iterable[tuple[str, str | None]],
) -> list[tuple[str, str]]:
    """Non-blank ``(slot, token)`` pairs in slot order; a slot may carry several tokens."""
    pairs = identifiers.items() if isinstance(identifiers, Mapping) else identifiers
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    for slot, token in pairs:
        if token is None or slot not in SLOT_ORDER:
            continue
        text = str(token).strip()
        norm = _product_token_key(text)
        if not norm or (slot, norm) in seen:
            continue
        seen.add((slot, norm))
        out.append((slot, text))
    out.sort(key=lambda pair: SLOT_ORDER.index(pair[0]))
    return out


# --------------------------------------------------------------------------- the decision


@dataclass(frozen=True)
class _Choice:
    kind: str  # one | several | conflict | none
    product_id: int | None = None
    tier: str | None = None
    product_ids: tuple[int, ...] = ()


def _deciding_barcodes(outcomes: Iterable[IdentifierOutcome]) -> list[IdentifierOutcome]:
    """The row's barcodes that take part: a restricted-circulation number abstains."""
    return [o for o in outcomes if o.is_barcode and o.status != STATUS_ABSTAINED]


def _agreement(others: list[IdentifierOutcome], among: set[int] | None = None) -> _Choice:
    """What the non-barcode identifiers agree on, optionally only among the barcode's products."""
    unique = [
        o
        for o in others
        if o.status == STATUS_UNIQUE and (among is None or o.product_ids[0] in among)
    ]
    winners = {o.product_ids[0] for o in unique}
    if len(winners) > 1:
        return _Choice("conflict")
    sets = [set(o.product_ids) for o in others if o.status == STATUS_AMBIGUOUS]
    if among is not None:
        sets = [s & among for s in sets if s & among]
    if winners:
        winner = next(iter(winners))
        if any(winner not in s for s in sets):
            return _Choice("conflict")
        return _Choice("one", winner, unique[0].tier)
    if sets:
        common = set.intersection(*sets)
        if among is not None:
            common &= among
        if not common:
            return _Choice("conflict")
        if len(common) == 1:
            return _Choice("one", next(iter(common)), TIER_AGREEMENT)
        return _Choice("several", product_ids=tuple(sorted(common)))
    if among is not None:
        return _Choice("several", product_ids=tuple(sorted(among)))
    return _Choice("none")


def _eligible(idx: ProductResolutionIndex, pid: int, as_of: date | None) -> bool:
    row = idx.products_by_id.get(int(pid))
    return row is None or _product_eligible_for_dsi_auto(row, as_of)


def _narrow(
    idx: ProductResolutionIndex, ids: tuple[int, ...], as_of: date | None
) -> tuple[int | None, tuple[int, ...], dict[str, Any]]:
    """Step 6: lifecycle eligibility as of the row date; ``(winner, shortlist, evidence)``."""
    eligible = tuple(pid for pid in ids if _eligible(idx, pid, as_of))
    evidence = {
        "candidates": list(ids),
        "as_of": as_of.isoformat() if as_of else None,
        "lifecycle_eligible": list(eligible),
        "shipment": SHIPMENT_TIEBREAK_SKIPPED,
    }
    if len(eligible) == 1:
        return eligible[0], eligible, evidence
    return None, eligible or ids, evidence


def _disagreement_flags(
    others: list[IdentifierOutcome], winner_ids: set[int]
) -> list[IdentifierOutcome]:
    return [o for o in others if o.product_ids and not (set(o.product_ids) & winner_ids)]


def _flag_disagree(outcome: IdentifierOutcome, barcode: str | None) -> dict[str, Any]:
    return {
        "code": FLAG_DISAGREES_WITH_BARCODE,
        "slot": outcome.slot,
        "token": outcome.token,
        "product_ids": list(outcome.product_ids),
        "barcode": barcode,
    }


def _missing_barcode_flag(token: str) -> dict[str, Any]:
    """The row's barcode names no product: a catalogue gap for the Product Master worklist."""
    return {"code": FLAG_BARCODE_MISSING, "barcode": token, "product_id": None}


def resolve_product_by_identifiers(
    idx: ProductResolutionIndex,
    identifiers: Mapping[str, str | None] | Iterable[tuple[str, str | None]],
    *,
    customer_code_alias: Callable[[str], int | None] | None = None,
    as_of: date | None = None,
    use_steward_alias: bool = True,
) -> ProductIdentifierMatch:
    """Decide a row's product from every identifier it carries (module docstring, steps 1 to 8).

    ``identifiers`` maps slot to token, or is a sequence of ``(slot, token)`` pairs when a slot has
    several values. ``customer_code_alias`` resolves the customer's own code through that customer's
    dated aliases (in memory). ``as_of`` is the row date used for lifecycle eligibility.
    Historical imports can ignore undated global aliases while sharing the cached catalogue.
    """
    maps = _exact_maps(idx)
    outcomes: list[IdentifierOutcome] = []
    for slot, token in _ordered_identifiers(identifiers):
        if slot == SLOT_CUSTOMER_CODE:
            pid = customer_code_alias(token) if customer_code_alias is not None else None
            if pid is None:
                outcomes.append(IdentifierOutcome(slot, token, STATUS_NO_MATCH))
            else:
                outcomes.append(
                    IdentifierOutcome(
                        slot,
                        token,
                        STATUS_UNIQUE,
                        "customer_alias",
                        (int(pid),),
                        MATCH_CUSTOMER_ALIAS,
                    )
                )
        elif slot == SLOT_BARCODE and is_restricted_circulation_barcode(token):
            outcomes.append(
                IdentifierOutcome(
                    slot,
                    token,
                    STATUS_ABSTAINED,
                    match=MATCH_RESTRICTED_CIRCULATION,
                    key=exact_key(token) or None,
                )
            )
        elif slot == SLOT_BARCODE:
            outcomes.append(_match_barcode(maps, slot, token))
        else:
            outcomes.append(
                _match_code(
                    idx, maps, slot, token, customer_code_alias, use_steward_alias=use_steward_alias
                )
            )
    all_outcomes = tuple(outcomes)
    barcodes = _deciding_barcodes(all_outcomes)
    others = [o for o in all_outcomes if not o.is_barcode]
    shown_barcode = next((o.token for o in barcodes), None)

    def finish(
        winner: int,
        tier: str | None,
        *,
        flags: list[dict[str, Any]],
        narrowing: dict | None = None,
        overridden: list[IdentifierOutcome] | None = None,
    ) -> ProductIdentifierMatch:
        if narrowing is None and not _eligible(idx, winner, as_of):
            flags.append(
                {
                    "code": FLAG_OUTSIDE_LIFECYCLE,
                    "product_id": winner,
                    "as_of": as_of.isoformat() if as_of else None,
                }
            )
        return ProductIdentifierMatch(
            RESULT_RESOLVED,
            winner,
            tier,
            all_outcomes,
            tuple(overridden or ()),
            tuple(flags),
            narrowing=narrowing,
        )

    def conflict(flags: list[dict[str, Any]] | None = None) -> ProductIdentifierMatch:
        return ProductIdentifierMatch(
            RESULT_CONFLICT, None, TIER_CONFLICT, all_outcomes, flags=tuple(flags or ())
        )

    def shortlist(
        ids: tuple[int, ...], narrowing: dict, flags: list[dict[str, Any]]
    ) -> ProductIdentifierMatch:
        return ProductIdentifierMatch(
            RESULT_AMBIGUOUS,
            None,
            None,
            all_outcomes,
            flags=tuple(flags),
            suggested_product_ids=ids,
            suggestion_reason=SUGGEST_SHORTLIST,
            narrowing=narrowing,
        )

    # Step 3: a barcode that names one product decides.
    barcode_winners = {o.product_ids[0] for o in barcodes if o.status == STATUS_UNIQUE}
    if len(barcode_winners) > 1:
        return conflict()
    if barcode_winners:
        winner = next(iter(barcode_winners))
        tier = next(o.tier for o in barcodes if o.status == STATUS_UNIQUE)
        overridden = _disagreement_flags(others, {winner})
        part = next(
            (o for o in others if o.slot == SLOT_PART_NUMBER and o.product_ids == (winner,)), None
        )
        if overridden:
            tier = TIER_BARCODE_OVERRIDE
        elif part is not None:
            tier = part.tier
        return finish(
            winner,
            tier,
            flags=[_flag_disagree(o, shown_barcode) for o in overridden],
            overridden=overridden,
        )

    # Step 4: running change, the other identifiers pick among the barcode's products.
    ambiguous_barcodes = [set(o.product_ids) for o in barcodes if o.status == STATUS_AMBIGUOUS]
    if ambiguous_barcodes:
        among = set.intersection(*ambiguous_barcodes)
        if not among:
            return conflict()
        overridden = _disagreement_flags(others, among)
        flags = [_flag_disagree(o, shown_barcode) for o in overridden]
        choice = _agreement(others, among)
        if choice.kind == "conflict":
            return conflict(flags)
        if choice.kind == "one":
            return finish(int(choice.product_id), choice.tier, flags=flags, overridden=overridden)
        winner, ids, narrowing = _narrow(idx, choice.product_ids, as_of)
        if winner is not None:
            flags.append({"code": FLAG_NARROWED_BY_LIFECYCLE, "product_id": winner})
            return finish(
                winner, TIER_LIFECYCLE, flags=flags, narrowing=narrowing, overridden=overridden
            )
        return shortlist(ids, narrowing, flags)

    # Step 5: the barcode names nothing (or the row has none): the others must agree on one product.
    missing = next(
        (o for o in barcodes if o.slot == SLOT_BARCODE and o.status == STATUS_NO_MATCH), None
    )
    flags: list[dict[str, Any]] = []
    choice = _agreement(others)
    narrowing = None
    if choice.kind == "conflict":
        if missing is not None:
            flags.append(_missing_barcode_flag(missing.token))
        return conflict(flags)
    winner = choice.product_id if choice.kind == "one" else None
    tier = choice.tier
    if choice.kind == "several":
        winner, ids, narrowing = _narrow(idx, choice.product_ids, as_of)
        if winner is None or missing is not None:
            # Step 5 auto-loads only when the identifiers agree on exactly one product: with the
            # row's barcode missing from the catalogue, lifecycle orders the steward's shortlist.
            if missing is not None:
                flags.append(_missing_barcode_flag(missing.token))
            ordered = ids + tuple(p for p in choice.product_ids if p not in ids)
            return shortlist(ordered if winner is not None else ids, narrowing, flags)
        flags.append({"code": FLAG_NARROWED_BY_LIFECYCLE, "product_id": winner})
        tier = TIER_LIFECYCLE
    if winner is None:
        if missing is not None:
            flags.append(_missing_barcode_flag(missing.token))
        return ProductIdentifierMatch(
            RESULT_UNMATCHED, None, None, all_outcomes, flags=tuple(flags)
        )
    if missing is not None:
        catalogue = list(_exact_maps(idx).barcodes_by_product.get(int(winner), ()))
        flags.append(
            {
                "code": FLAG_BARCODE_MISSING,
                "barcode": missing.token,
                "product_id": int(winner),
                "catalogue_barcodes": catalogue,
            }
        )
        if catalogue:
            return ProductIdentifierMatch(
                RESULT_SUGGESTED,
                None,
                TIER_BARCODE_DIFFERS,
                all_outcomes,
                flags=tuple(flags),
                suggested_product_ids=(int(winner),),
                suggestion_reason=SUGGEST_CATALOGUE_BARCODE_DIFFERS,
                narrowing=narrowing,
            )
    return finish(int(winner), tier, flags=flags, narrowing=narrowing)


def apply_customer_memory(
    idx: ProductResolutionIndex,
    match: ProductIdentifierMatch,
    tokens: Iterable[str],
    customer_alias: Callable[[str], int | None],
    *,
    as_of: date | None = None,
    independent: Iterable[str] = (),
) -> tuple[int | None, dict[str, Any]]:
    """Step 7: the row customer's confirmed, dated alias after the catalogue (memory unchanged).

    Applies to a row the catalogue leaves open, only narrowed among twins by lifecycle, or bound by
    a tenant-wide steward alias (the customer's memory is the more specific). It never overrides a
    barcode: a unique barcode decides, a barcode missing from the catalogue leaves the row to
    step 5, and a barcode on several products limits memory to those products. When the row's
    tokens carry aliases for different products, memory does not choose. Returns the final
    ``(product_id, check)``; the check describes the product actually chosen.

    ``independent``: tokens the row supplied in their own non-barcode column (an article, a
    customer code). They consult memory even when their value repeats the barcode's.
    """
    check = match.to_json()
    barcodes = _deciding_barcodes(match.outcomes)
    # A barcode is never its own tie-breaker: a token read only as the row's barcode does not
    # consult memory. Every token with an alias is kept as evidence; products deduplicate only to
    # decide.
    barcode_keys = {exact_key(o.token) for o in barcodes}
    own_column = [t for t in independent if t]
    found: list[tuple[str, int]] = []
    for token in dict.fromkeys([*(t for t in tokens if t and t not in own_column), *own_column]):
        # Eligibility follows the occurrence: an independent column is always looked up as
        # written; any other token that is the barcode's is not.
        if token not in own_column and exact_key(token) in barcode_keys:
            continue
        if is_restricted_circulation_barcode(token):
            # An in-store code is never an alias (D-068 addendum): nothing to look up.
            continue
        pid = customer_alias(token)
        if pid is not None:
            found.append((token, int(pid)))
    if not found:
        return match.product_id, check

    def evidence(pairs: list[tuple[str, int]]) -> list[dict[str, Any]]:
        return [{"token": t, "product_id": p} for t, p in pairs]

    unique_barcode = next((o for o in barcodes if o.status == STATUS_UNIQUE), None)
    if unique_barcode is not None:
        # The barcode decides; a customer alias naming another product is a disagreement with the
        # barcode (Product Master worklist), never applied.
        other = [(t, p) for t, p in found if p != match.product_id]
        if other and match.product_id is not None:
            check["customer_alias_disagrees_with_barcode"] = evidence(other)
            flags = list(check.get("flags") or ())
            # The matcher may already have flagged this same identifier (a customer-code slot read
            # through memory): one flag per barcode, identifier as supplied, and named products.
            # Different identifiers with the same key (AB-12 and AB12) keep their own flags.
            def same(value: Any) -> str:
                return str(value or "").strip().lower()

            seen = {
                (f.get("barcode"), same(f.get("token")), tuple(sorted(f.get("product_ids") or ())))
                for f in flags
                if f.get("code") == FLAG_DISAGREES_WITH_BARCODE
            }
            for t, p in other:
                if (unique_barcode.token, same(t), (p,)) in seen:
                    continue
                seen.add((unique_barcode.token, same(t), (p,)))
                flags.append(
                    {
                        "code": FLAG_DISAGREES_WITH_BARCODE,
                        "slot": SLOT_CUSTOMER_CODE,
                        "token": t,
                        "product_ids": [p],
                        "barcode": unique_barcode.token,
                    }
                )
            check["flags"] = flags
        return match.product_id, check
    open_row = match.product_id is None and match.result not in (RESULT_CONFLICT, RESULT_SUGGESTED)
    if not (open_row or match.tier in (TIER_LIFECYCLE, MATCH_STEWARD_ALIAS)):
        return match.product_id, check
    if any(o.slot == SLOT_BARCODE and not o.product_ids for o in barcodes):
        return match.product_id, check
    within = {int(p) for o in barcodes for p in o.product_ids}
    if within:
        # A running-change barcode: memory chooses only among the products the barcode and the
        # row's other identifiers left (the candidates narrowing started from).
        candidates = (match.narrowing or {}).get("candidates")
        if candidates:
            within &= {int(p) for p in candidates}
        elif match.suggested_product_ids:
            within &= {int(p) for p in match.suggested_product_ids}
        outside = [(t, p) for t, p in found if p not in within]
        if outside:
            check["customer_alias_outside_barcode"] = evidence(outside)
        found = [(t, p) for t, p in found if p in within]
        if not found:
            return match.product_id, check
    if len({p for _t, p in found}) > 1:
        check["customer_alias_disagrees"] = evidence(found)
        return match.product_id, check
    token, pid = found[0]

    flags = [
        f
        for f in check.get("flags") or ()
        if f.get("code") not in (FLAG_NARROWED_BY_LIFECYCLE, FLAG_OUTSIDE_LIFECYCLE)
    ]
    if not _eligible(idx, pid, as_of):
        flags.append(
            {
                "code": FLAG_OUTSIDE_LIFECYCLE,
                "product_id": pid,
                "as_of": as_of.isoformat() if as_of else None,
            }
        )
    check.update(result=RESULT_RESOLVED, product_id=pid, tier=MATCH_CUSTOMER_ALIAS)
    check.pop("suggested_product_ids", None)
    check.pop("suggestion_reason", None)
    catalogue_narrowing = check.pop("narrowing", None)
    if flags:
        check["flags"] = flags
    else:
        check.pop("flags", None)
    # ``steward_alias``: the key the steward screens already read for customer memory.
    check["steward_alias"] = {
        "token": token,
        "tokens": [t for t, _p in found],  # every identifier whose alias agreed
        "product_id": pid,
        "catalogue_product_id": match.product_id,
        "catalogue_tier": match.tier,
        "catalogue_narrowing": catalogue_narrowing,
    }
    return pid, check

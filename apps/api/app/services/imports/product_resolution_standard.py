"""CIP's product matcher (the product resolution standard).

``resolve_product_by_identifiers`` is the single matcher (Warren 2026-12-07, 2026-12-10 and
2026-12-29, D-068). ``tests/test_one_product_matcher.py`` lists who calls it.

1. Input: every identifier on the row by slot, the row date and the row's customer (through the
   customer article alias lookup the caller passes).
2. Exact keys on both sides (``product_identifier_keys``). A key that misses may peel one final
   "-"/"_" segment (accepted only for exactly one product on a full-code field) or yield whole
   catalogue codes written inside longer text. A name of several words may drop its ending the same
   way, last of all and only when no code follows the "-". Nothing fuzzy; more than one product is ambiguous.
3. A barcode that names exactly one product decides. Other identifiers are evidence; any that
   disagree are flagged ``identifier_disagrees_with_barcode`` and never block.
4. A barcode that names several products (running change): the other identifiers pick among them.
5. A barcode that names nothing is flagged ``barcode_missing_in_catalogue``; the other identifiers
   must agree on one product, which resolves only when it has no barcode in the catalogue. A
   different catalogue barcode makes it a ready suggestion for the steward, never a resolution.
   A GS1 restricted-circulation number (EAN-13 020-029, 040-049, 200-299; UPC-A 2 and 4: a
   retailer's in-store code) is no barcode: it abstains (``abstained``), sets off no step 5 and
   is never looked up or stored as an alias (Warren 2026-12-11, D-068 addendum).
   When no barcode decides and the part number names exactly one product while the model name
   points to another, the part number wins and the row is flagged ``part_number_over_model`` with
   both products. A link a person saved on the model name does not change that; a link saved on
   the part number itself does, because it is what the part number names (Warren 2026-12-29).
6. Several products left: first the caller's ``tie_break`` when it passes one (a row that names a
   distributor: what that distributor received), then lifecycle eligibility as of the row date,
   else a shortlist (Warren 2026-12-29). Only the tie-break may settle a code whose ending had to be
   dropped to find several products. Lifecycle never rejects a single match: it resolves and is
   flagged. This module knows no distributor: the tie-break is the caller's.
7. Steward-approved ProductAlias binds the non-barcode identifiers; the customer's dated article
   aliases come in through ``customer_code_alias``. A barcode match beats both.
8. Every outcome carries per-identifier evidence and the step that decided (``to_json``,
   ``decided_by``).

All lookups are in memory: the exact-key maps are derived once per loaded index (the index and its
cache are unchanged).

Every importer decides here: see ``tests/test_one_product_matcher.py``.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from app.services.imports.distributor_sales_inventory import (
    ProductResolutionIndex,
    _product_eligible_for_dsi_auto,
    _product_token_key,
)
from app.services.imports.product_identifier_keys import (
    embedded_codes,
    exact_key,
    is_restricted_circulation_barcode,
    peeled_code,
    peeled_key,
    peeled_name,
)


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
TIER_TIE_BREAK = "tie_break"

#: What decided the row (``decided_by``). A tie-break records its own step name instead.
DECIDED_BARCODE = "barcode"
DECIDED_PART_NUMBER = "part_number_over_model"
DECIDED_IDENTIFIERS = "identifiers"
DECIDED_SAVED_LINK = "saved_link"
DECIDED_CUSTOMER_LINK = "customer_link"
DECIDED_DATES = "catalogue_dates"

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
FLAG_PART_NUMBER_OVER_MODEL = "part_number_over_model"

SUGGEST_CATALOGUE_BARCODE_DIFFERS = "catalogue_barcode_differs"
SUGGEST_SHORTLIST = "shortlist"

#: Recorded on every narrowing whose caller passed no tie-break (its rows name no distributor), and
#: when the tie-break passed could not choose.
SHIPMENT_TIEBREAK_SKIPPED = "skipped_not_customer_scoped"
TIEBREAK_UNDECIDED = "undecided"

_BARCODE_TIERS = frozenset({"ean", "upc", "ean_upc"})
_PART_NUMBER_FIELDS = ("sku", "part_number")
#: What kind of code an identifier is: decided by its column, or in a mixed column by the
#: catalogue field that holds it.
KIND_PART_NUMBER = "part_number"
KIND_MODEL = "model"


@dataclass(frozen=True)
class TieBreak:
    """A tie-break's answer: one of the products it was given, and the step that chose it."""

    product_id: int
    step: str
    evidence: dict[str, Any] | None = None


#: ``(product ids left, the row's codes that name them) -> TieBreak | None``. A code whose ending
#: was dropped is passed without it.
TieBreaker = Callable[[tuple[int, ...], tuple[str, ...]], "TieBreak | None"]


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
    kind: str | None = None
    #: The codes as written that name the products, when not the whole token (ending dropped, inside text).
    codes: tuple[str, ...] = ()
    #: The products of each code in a text whose codes share none: only another code of the row can choose.
    apart: tuple[tuple[int, ...], ...] = ()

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
    decided_by: str | None = None

    def to_json(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "result": self.result,
            "product_id": self.product_id,
            "tier": self.tier,
            "outcomes": [o.to_json() for o in self.outcomes],
        }
        if self.decided_by:
            result["decided_by"] = self.decided_by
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
    #: Decisions already made on this index, for rows that bring no lookup of their own.
    decided: dict[tuple, ProductIdentifierMatch] = field(default_factory=dict)
    #: What the codes of such rows name; the same codes come back with other dates.
    named: dict[tuple, tuple[IdentifierOutcome, ...]] = field(default_factory=dict)


#: A file repeats the same codes many times; past this many decisions the store starts again.
_MOST_DECISIONS_KEPT = 50_000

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
        held_ids: dict[str, tuple[int, ...]] = {}
        for key, ids in source.items():
            normal = exact_key(key)
            if normal:
                before = held_ids.get(normal)
                held_ids[normal] = tuple(ids) if before is None else (*before, *ids)
        by_field[name] = {k: v if len(v) == 1 else tuple(sorted(set(v))) for k, v in held_ids.items()}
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
    kind: str | None = None,
    codes: tuple[str, ...] = (),
) -> IdentifierOutcome:
    if not ids:
        return IdentifierOutcome(slot, token, STATUS_NO_MATCH, key=key or None)
    tier = "ean_upc" if set(names) == set(_BARCODE_FIELDS) else names[0]
    status = STATUS_UNIQUE if len(ids) == 1 else STATUS_AMBIGUOUS
    return IdentifierOutcome(slot, token, status, tier, ids, match, key, ending, kind, codes)


def _kind(maps: _ExactMaps, slot: str, key: str, tier: str | None = None) -> str | None:
    """Part number or model name: the column says it, or the catalogue field that holds the code."""
    if slot == SLOT_PART_NUMBER:
        return KIND_PART_NUMBER
    if slot == SLOT_SALES_MODEL:
        return KIND_MODEL
    if slot != SLOT_ANY:
        return None
    if tier is None or tier == MATCH_STEWARD_ALIAS:
        tier = next((f for f in FULL_CODE_FIELDS + _FAMILY_FIELDS[SLOT_SALES_MODEL] if key in maps.by_field[f]), None)
    if tier is None:
        return None
    return KIND_PART_NUMBER if tier in _PART_NUMBER_FIELDS else KIND_MODEL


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
            kind=_kind(maps, slot, exact_key(token)),
        )
    # After the saved link: what a person chose for this very text stays, also when it is a barcode.
    if slot == SLOT_ANY:
        as_barcode = _match_barcode(maps, slot, token)
        if as_barcode.product_ids:
            return as_barcode

    # Every field this slot may name, together: an exact hit is unique only when one product holds
    # the key across all of them (full codes, and for a sales model the model and marketing names).
    key = exact_key(token)
    ids, names = _found(maps, FULL_CODE_FIELDS + _FAMILY_FIELDS.get(slot, ()), key)
    if ids:
        return _outcome(slot, token, key, ids, names, MATCH_EXACT, kind=_kind(maps, slot, key, names[0]))

    peeled = peeled_key(token)
    if peeled is not None:
        base, ending = peeled
        ids, names = _found(maps, FULL_CODE_FIELDS, base)
        if len(ids) == 1:
            return _outcome(
                slot, token, base, ids, names, MATCH_PEELED, ending,
                _kind(maps, slot, base, names[0]), (str(peeled_code(token)),),
            )

    embedded: list[tuple[int, ...]] = []
    embedded_names: list[str] = []
    inside = embedded_codes(token, lambda code: len(_found(maps, FULL_CODE_FIELDS, code)[0]))
    for code, _written, _ending in inside:
        ids, names = _found(maps, FULL_CODE_FIELDS, code)
        embedded.append(ids)
        embedded_names.extend(n for n in names if n not in embedded_names)
    if embedded:
        # Each code of the text counts: the products they all name, or, when they share none, all of
        # them with the codes kept apart.
        shared = set.intersection(*map(set, embedded))
        found = _outcome(
            slot,
            token,
            ",".join(code for code, _written, _ending in inside),
            tuple(sorted(shared or set().union(*embedded))),
            embedded_names,
            MATCH_EMBEDDED,
            # Only when no word names the product as it stands.
            next((e for _code, _written, e in inside), None) if all(e for _c, _w, e in inside) else None,
            kind=KIND_PART_NUMBER if slot == SLOT_PART_NUMBER else KIND_MODEL,
            codes=tuple(written for _code, written, _ending in inside),
        )
        return found if shared else replace(found, apart=tuple(embedded))
    name = peeled_name(token, lambda code: len(_found(maps, FULL_CODE_FIELDS, code)[0]))
    if name is not None:
        base, written, ending = name
        ids, names = _found(maps, FULL_CODE_FIELDS, base)
        if len(ids) == 1:
            return _outcome(
                slot, token, base, ids, names, MATCH_PEELED, ending, _kind(maps, slot, base, names[0]), (written,)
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


def _part_number_winner(
    others: list[IdentifierOutcome], among: set[int] | None = None
) -> tuple[IdentifierOutcome, list[IdentifierOutcome]] | None:
    """The part number that decides over the model names pointing elsewhere, and those names.

    None unless the row's part numbers name exactly one product and every identifier that
    disagrees is a model name: a customer's own article link, or a second part number that names
    another product, still leaves the row to the steward.
    """
    if among is not None:
        others = [o for o in others if set(o.product_ids) & among]
    parts = [o for o in others if o.kind == KIND_PART_NUMBER and o.status == STATUS_UNIQUE]
    if len({o.product_ids[0] for o in parts}) != 1:
        return None
    winner = parts[0].product_ids[0]
    against = [o for o in others if o.product_ids and winner not in o.product_ids]
    if not against or any(o.kind != KIND_MODEL for o in against):
        return None
    return parts[0], against


def _part_number_flag(part: IdentifierOutcome, model: IdentifierOutcome) -> dict[str, Any]:
    return {
        "code": FLAG_PART_NUMBER_OVER_MODEL,
        "product_id": part.product_ids[0],
        "part_number": part.token,
        "slot": model.slot,
        "token": model.token,
        "product_ids": list(model.product_ids),
    }


def _codes(outcomes: Iterable[IdentifierOutcome], ids: Iterable[int]) -> tuple[str, ...]:
    """The row's codes that name any of ``ids``, as written, without a dropped ending."""
    wanted = set(ids)
    out: list[str] = []
    for o in outcomes:
        if not set(o.product_ids) & wanted:
            continue
        out.extend(o.codes or (o.token,))
    return tuple(dict.fromkeys(out))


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
        for o in others:
            # Two codes of different products in one text: no date or receipt chooses between them.
            left = [common & set(ids) for ids in o.apart if common & set(ids)]
            if left and not set.intersection(*left):
                return _Choice("conflict")
        return _Choice("several", product_ids=tuple(sorted(common)))
    if among is not None:
        return _Choice("several", product_ids=tuple(sorted(among)))
    return _Choice("none")


def _eligible(idx: ProductResolutionIndex, pid: int, as_of: date | None) -> bool:
    row = idx.products_by_id.get(int(pid))
    return row is None or _product_eligible_for_dsi_auto(row, as_of)


def _narrow(
    idx: ProductResolutionIndex,
    ids: tuple[int, ...],
    as_of: date | None,
    codes: tuple[str, ...] = (),
    tie_break: TieBreaker | None = None,
) -> tuple[int | None, tuple[int, ...], dict[str, Any], str | None]:
    """Step 6: the caller's tie-break, then lifecycle eligibility as of the row date;
    ``(winner, shortlist, evidence, what decided)``."""
    eligible = tuple(pid for pid in ids if _eligible(idx, pid, as_of))
    evidence = {
        "candidates": list(ids),
        "as_of": as_of.isoformat() if as_of else None,
        "lifecycle_eligible": list(eligible),
        "shipment": SHIPMENT_TIEBREAK_SKIPPED,
    }
    pick = _ask_tie_break(tie_break, ids, codes, evidence)
    if pick is not None:
        return pick.product_id, (pick.product_id,), evidence, pick.step
    if len(eligible) == 1:
        return eligible[0], eligible, evidence, DECIDED_DATES
    return None, eligible or ids, evidence, None


def _ask_tie_break(
    tie_break: TieBreaker | None, ids: tuple[int, ...], codes: tuple[str, ...], evidence: dict[str, Any]
) -> TieBreak | None:
    """The tie-break's pick among ``ids``; what it did goes into the narrowing evidence."""
    if tie_break is None:
        return None
    pick = tie_break(ids, codes)
    if pick is None or pick.product_id not in ids:
        evidence["shipment"] = TIEBREAK_UNDECIDED
        return None
    evidence["shipment"] = pick.step
    if pick.evidence:
        evidence["tie_break"] = dict(pick.evidence)
    return pick


def _several_without_ending(
    maps: _ExactMaps, others: list[IdentifierOutcome]
) -> tuple[tuple[int, ...], tuple[str, ...]]:
    """The products the row's codes share once each drops its last part, and those codes.

    Only for codes the catalogue does not hold; a single product would already have matched.
    """
    found: list[tuple[set[int], str]] = []
    for o in others:
        if o.status != STATUS_NO_MATCH or o.slot == SLOT_CUSTOMER_CODE:
            continue
        base = peeled_key(o.token)
        name = None if base else peeled_name(o.token, lambda code: len(_found(maps, FULL_CODE_FIELDS, code)[0]))
        ids = _found(maps, FULL_CODE_FIELDS, base[0] if base else name[0])[0] if base or name else ()
        if ids:
            found.append((set(ids), str(peeled_code(o.token)) if base else name[1]))
    if not found:
        return (), ()
    common = set.intersection(*(ids for ids, _code in found))
    return tuple(sorted(common)), tuple(code for _ids, code in found)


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
    tie_break: TieBreaker | None = None,
) -> ProductIdentifierMatch:
    """Decide a row's product from every identifier it carries (module docstring, steps 1 to 8).

    ``identifiers`` maps slot to token, or is a sequence of ``(slot, token)`` pairs when a slot has
    several values. ``customer_code_alias`` resolves the customer's own code through that customer's
    dated aliases (in memory). ``as_of`` is the row date used for lifecycle eligibility.
    Historical imports can ignore undated global aliases while sharing the cached catalogue.
    ``tie_break`` is asked when several products are left, before the catalogue dates.
    """
    pairs = tuple(identifiers.items() if isinstance(identifiers, Mapping) else identifiers)
    if customer_code_alias is not None or tie_break is not None:
        maps = _exact_maps(idx)
        named = _outcomes(idx, maps, pairs, customer_code_alias, use_steward_alias)
        return _decide(idx, maps, named, as_of=as_of, tie_break=tie_break)
    maps = _exact_maps(idx)
    decided = maps.decided
    key = (pairs, as_of, use_steward_alias)
    match = decided.get(key)
    if match is None:
        if len(decided) >= _MOST_DECISIONS_KEPT:
            decided.clear()
            maps.named.clear()
        codes = (pairs, use_steward_alias)
        named = maps.named.get(codes)
        if named is None:
            named = maps.named[codes] = _outcomes(idx, maps, pairs, None, use_steward_alias)
        match = decided[key] = _decide(idx, maps, named, as_of=as_of)
    return match


def _outcomes(
    idx: ProductResolutionIndex,
    maps: _ExactMaps,
    identifiers: Iterable[tuple[str, str | None]],
    customer_code_alias: Callable[[str], int | None] | None,
    use_steward_alias: bool,
) -> tuple[IdentifierOutcome, ...]:
    """What each code of the row names (steps 1 and 2), without its date."""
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
    return tuple(outcomes)


def _decide(
    idx: ProductResolutionIndex,
    maps: _ExactMaps,
    all_outcomes: tuple[IdentifierOutcome, ...],
    *,
    as_of: date | None = None,
    tie_break: TieBreaker | None = None,
) -> ProductIdentifierMatch:
    barcodes = _deciding_barcodes(all_outcomes)
    others = [o for o in all_outcomes if not o.is_barcode]
    shown_barcode = next((o.token for o in barcodes), None)

    def finish(
        winner: int,
        tier: str | None,
        *,
        flags: list[dict[str, Any]],
        decided_by: str,
        narrowing: dict | None = None,
        overridden: list[IdentifierOutcome] | None = None,
    ) -> ProductIdentifierMatch:
        if not _eligible(idx, winner, as_of):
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
            decided_by=decided_by,
        )

    def by_identifiers(winner: int) -> str:
        """A saved link when only links name the product, else the row's own codes."""
        hits = [o for o in others if o.status == STATUS_UNIQUE and o.product_ids == (winner,)]
        if hits and all(o.match == MATCH_STEWARD_ALIAS for o in hits):
            return DECIDED_SAVED_LINK
        if hits and all(o.match == MATCH_CUSTOMER_ALIAS for o in hits):
            return DECIDED_CUSTOMER_LINK
        return DECIDED_IDENTIFIERS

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
            decided_by=DECIDED_BARCODE,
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
            by_part = _part_number_winner(others, among)
            if by_part is None:
                return conflict(flags)
            part, against = by_part
            flags.extend(_part_number_flag(part, o) for o in against)
            return finish(
                part.product_ids[0], part.tier, flags=flags, decided_by=DECIDED_PART_NUMBER, overridden=overridden
            )
        if choice.kind == "one":
            winner = int(choice.product_id)
            return finish(
                winner, choice.tier, flags=flags, decided_by=by_identifiers(winner), overridden=overridden
            )
        winner, ids, narrowing, decided_by = _narrow(
            idx, choice.product_ids, as_of, _codes(all_outcomes, choice.product_ids), tie_break
        )
        if winner is not None:
            by_dates = decided_by == DECIDED_DATES
            if by_dates:
                flags.append({"code": FLAG_NARROWED_BY_LIFECYCLE, "product_id": winner})
            return finish(
                winner,
                TIER_LIFECYCLE if by_dates else TIER_TIE_BREAK,
                flags=flags,
                decided_by=str(decided_by),
                narrowing=narrowing,
                overridden=overridden,
            )
        return shortlist(ids, narrowing, flags)

    # Step 5: the barcode names nothing (or the row has none): the others must agree on one product.
    missing = next(
        (o for o in barcodes if o.slot == SLOT_BARCODE and o.status == STATUS_NO_MATCH), None
    )
    flags: list[dict[str, Any]] = []
    choice = _agreement(others)
    narrowing = None
    decided_by: str | None = None
    if choice.kind == "conflict":
        by_part = _part_number_winner(others)
        if by_part is None:
            if missing is not None:
                flags.append(_missing_barcode_flag(missing.token))
            return conflict(flags)
        part, against = by_part
        flags.extend(_part_number_flag(part, o) for o in against)
        choice = _Choice("one", part.product_ids[0], part.tier)
        decided_by = DECIDED_PART_NUMBER
    winner = choice.product_id if choice.kind == "one" else None
    tier = choice.tier
    if choice.kind == "none" and tie_break is not None and missing is None:
        # An ending may be dropped to find several products, but only the tie-break may then choose.
        dropped, codes = _several_without_ending(maps, others)
        if dropped:
            narrowing = {"candidates": list(dropped), "as_of": as_of.isoformat() if as_of else None,
                         "without_ending": list(codes)}
            pick = _ask_tie_break(tie_break, dropped, codes, narrowing)
            if pick is None:
                return shortlist(dropped, narrowing, flags)
            return finish(
                pick.product_id, TIER_TIE_BREAK, flags=flags, decided_by=pick.step, narrowing=narrowing
            )
    if choice.kind == "several":
        winner, ids, narrowing, decided_by = _narrow(
            idx, choice.product_ids, as_of, _codes(others, choice.product_ids), tie_break
        )
        if winner is None or missing is not None:
            # Step 5 auto-loads only when the identifiers agree on exactly one product: with the
            # row's barcode missing from the catalogue, lifecycle orders the steward's shortlist.
            if missing is not None:
                flags.append(_missing_barcode_flag(missing.token))
            ordered = ids + tuple(p for p in choice.product_ids if p not in ids)
            return shortlist(ordered if winner is not None else ids, narrowing, flags)
        if decided_by == DECIDED_DATES:
            flags.append({"code": FLAG_NARROWED_BY_LIFECYCLE, "product_id": winner})
            tier = TIER_LIFECYCLE
        else:
            tier = TIER_TIE_BREAK
    if winner is None:
        if missing is not None:
            flags.append(_missing_barcode_flag(missing.token))
        return ProductIdentifierMatch(
            RESULT_UNMATCHED, None, None, all_outcomes, flags=tuple(flags)
        )
    if missing is not None:
        catalogue = list(maps.barcodes_by_product.get(int(winner), ()))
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
    return finish(
        int(winner),
        tier,
        flags=flags,
        decided_by=decided_by or by_identifiers(int(winner)),
        narrowing=narrowing,
    )


def match_note(match: ProductIdentifierMatch, idx: ProductResolutionIndex) -> str | None:
    """What a person should know about this decision, in plain words; None when there is nothing."""

    def shown(ids: Iterable[int]) -> str:
        rows = [idx.products_by_id.get(int(i)) for i in ids]
        names = [str(r.part_number or r.sku) for r in rows if r is not None]
        return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")

    said: list[str] = []
    for f in match.flags:
        code = f.get("code")
        if code == FLAG_PART_NUMBER_OVER_MODEL:
            said.append("Matched on the part number. The model name points to another product.")
            said.append(f"Part number {f['part_number']}: {shown([f['product_id']])}. Model name {f['token']}: {shown(f['product_ids'])}.")
        elif code == FLAG_DISAGREES_WITH_BARCODE:
            what = "part number" if f.get("slot") == SLOT_PART_NUMBER else "model name" if f.get("slot") == SLOT_SALES_MODEL else "code"
            said.append(f"The {what} {f['token']} points to another product than the barcode: {shown(f['product_ids'])}.")
        elif code == FLAG_BARCODE_MISSING:
            said.append(f"Barcode {f['barcode']} is not in the catalogue.")
        elif code == FLAG_OUTSIDE_LIFECYCLE:
            said.append("The product is retired or outside its catalogue dates.")
        elif code == FLAG_NARROWED_BY_LIFECYCLE:
            said.append("Several products fit. This is the only one valid on the date of the row.")
    if match.tier == TIER_TIE_BREAK:
        said.append("Several products fit. This is the one the distributor received.")
    if match.result == RESULT_AMBIGUOUS:
        said.append(f"Several products fit: {shown(match.suggested_product_ids)}.")
    elif match.result == RESULT_CONFLICT:
        said.append("The codes of this row name different products.")
    elif match.result == RESULT_SUGGESTED:
        said.append(f"{shown(match.suggested_product_ids)} fits, but has another barcode in the catalogue.")
    return " ".join(dict.fromkeys(said)) or None


def deciding_token(match: ProductIdentifierMatch) -> str | None:
    """The row's code that names the matched product; without a match, the first that names any."""
    ids = {match.product_id} if match.product_id is not None else None
    hits = [o for o in match.outcomes if (ids & set(o.product_ids) if ids else o.product_ids)]
    if match.decided_by == DECIDED_BARCODE and match.overridden_slots:
        hits = [o for o in hits if o.is_barcode]
    return hits[0].token if hits else None


def apply_customer_memory(
    idx: ProductResolutionIndex,
    match: ProductIdentifierMatch,
    tokens: Iterable[str],
    customer_alias: Callable[[str], int | None],
    *,
    as_of: date | None = None,
    independent: Iterable[str] = (),
    articles: Iterable[str] = (),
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
    ``articles``: tokens from the customer's own article column. A confirmed link on one of them is
    never read as a link on the model name, also when both columns hold the same text.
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
    if match.decided_by == DECIDED_PART_NUMBER:
        # The part number decides over the model name, and over a link saved on that model name. The
        # customer's own link on another code of the row still leaves the row to the steward.
        names = {exact_key(f.get("token")) for f in match.flags if f.get("code") == FLAG_PART_NUMBER_OVER_MODEL}
        own_articles = {exact_key(t) for t in articles if t}
        other = [
            (t, p)
            for t, p in found
            if p != match.product_id and (exact_key(t) not in names or exact_key(t) in own_articles)
        ]
        if not other:
            return match.product_id, check
        check["customer_alias_disagrees_with_part_number"] = evidence(other)
        check.update(result=RESULT_CONFLICT, product_id=None, tier=TIER_CONFLICT)
        check.pop("decided_by", None)
        return None, check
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
    check.update(
        result=RESULT_RESOLVED, product_id=pid, tier=MATCH_CUSTOMER_ALIAS, decided_by=DECIDED_CUSTOMER_LINK
    )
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

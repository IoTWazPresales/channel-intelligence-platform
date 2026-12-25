"""Match a page or a stored URL to one product, using the customer's own article codes.

``match_page_or_url`` is the one decision shared by discovery, the unlinked-listing preview, Apply
and the automatic matching run. Every comparison is exact. In order:

1. A barcode on the page decides, whatever the article code or the model says.
2. A page with a barcode this catalogue cannot place never falls back to the article code: it is
   review work when a code or a model points somewhere, and "no identity" when nothing does.
3. Without a barcode, a full model decides, and so does a confirmed article code that is valid
   today and points to exactly one product. When the two disagree, a person decides.
4. A code that is only proposed, expired, shared by several products, or both confirmed and
   proposed for different products is always review work.

An article code is compared as stored (trimmed, lower case). A code made only of digits is compared
without its leading zeros, because sites pad them. In a URL a code must be a whole path segment, a
whole query value, or a whole run between hyphens. It is never matched inside a longer code.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.customer_article_alias import CustomerArticleAlias
from app.services.imports.cst_d1 import CONFIRMED_ALIAS_STATUSES, normalize_article_token

CODE_NONE = "none"
CODE_VALID = "valid"
CODE_REVIEW = "review"

REASON_CODE_PROPOSED = "code_proposed"
REASON_CODE_EXPIRED = "code_expired"
REASON_CODE_SHARED = "code_shared"
REASON_CODE_CONFLICT = "code_conflict"
REASON_BARCODE_CONFLICT = "barcode_conflict"
REASON_MODEL_CONFLICT = "model_conflict"

HOW_ARTICLE_CODE = "article_code"

_MIN_CODE = 4
# A code inside a longer slug needs to be long and carry a digit, or ordinary words would qualify.
_MIN_SLUG_CODE = 8
_MAX_SLUG_PARTS = 40
_PAGE_SUFFIXES = (".html", ".htm", ".php", ".aspx", ".jsp")


def article_key(raw: Any) -> str:
    """The comparison key of an article code: as stored, digit-only codes without leading zeros."""
    token = normalize_article_token(None if raw is None else str(raw))
    return token.lstrip("0") if token.isascii() and token.isdigit() else token


def url_code_keys(url: str | None) -> list[str]:
    """Every whole token of ``url`` that could be an article code, as comparison keys."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return []
    raw = [unquote(item) for item in parts.path.split("/") if item]
    raw += [value for _name, value in parse_qsl(parts.query)]
    keys: dict[str, None] = {}
    for segment in raw:
        text = segment.strip().lower()
        for suffix in _PAGE_SUFFIXES:
            if text.endswith(suffix):
                text = text[: -len(suffix)]
                break
        key = article_key(text)
        if len(key) >= _MIN_CODE:
            keys.setdefault(key)
        pieces = text.split("-")
        if not 1 < len(pieces) <= _MAX_SLUG_PARTS:
            continue
        for start in range(len(pieces)):
            for end in range(start + 1, len(pieces) + 1):
                run = "-".join(pieces[start:end])
                if len(run) < _MIN_SLUG_CODE or not any(ch.isdigit() for ch in run):
                    continue
                run_key = article_key(run)
                if len(run_key) >= _MIN_CODE:
                    keys.setdefault(run_key)
    return list(keys)


@dataclass(frozen=True)
class CodeVerdict:
    """What the customer's article codes say about one page or URL."""

    state: str = CODE_NONE
    product_id: int | None = None
    reason: str | None = None
    candidates: tuple[int, ...] = ()
    codes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "product_id": self.product_id,
            "reason": self.reason,
            "candidates": list(self.candidates),
            "codes": list(self.codes),
        }


@dataclass
class ArticleCodeIndex:
    """One customer's article codes by comparison key, split by whether they may decide today."""

    customer_id: int
    valid: dict[str, set[int]] = field(default_factory=dict)
    proposed: dict[str, set[int]] = field(default_factory=dict)
    expired: dict[str, set[int]] = field(default_factory=dict)

    @classmethod
    def from_rows(
        cls, rows: Iterable[Any], customer_id: int, *, today: date | None = None
    ) -> ArticleCodeIndex:
        day = today or datetime.now(UTC).date()
        index = cls(customer_id=int(customer_id))
        for row in rows:
            key = article_key(row.article_no_normalized)
            if int(row.customer_id) != int(customer_id) or len(key) < _MIN_CODE:
                continue
            if row.status in CONFIRMED_ALIAS_STATUSES:
                current = (row.valid_from is None or row.valid_from <= day) and (
                    row.valid_to is None or day < row.valid_to
                )
                target = index.valid if current else index.expired
            elif row.status == "proposed":
                target = index.proposed
            else:
                continue
            target.setdefault(key, set()).add(int(row.product_id))
        return index

    @classmethod
    def load(
        cls, session: Session, tenant_id: str, customer_id: int, *, today: date | None = None
    ) -> ArticleCodeIndex:
        rows = session.execute(
            select(
                CustomerArticleAlias.customer_id,
                CustomerArticleAlias.article_no_normalized,
                CustomerArticleAlias.product_id,
                CustomerArticleAlias.status,
                CustomerArticleAlias.valid_from,
                CustomerArticleAlias.valid_to,
            ).where(
                CustomerArticleAlias.tenant_id == tenant_id,
                CustomerArticleAlias.customer_id == int(customer_id),
            )
        ).all()
        return cls.from_rows(rows, customer_id, today=today)

    def knows(self, key: str) -> bool:
        return key in self.valid or key in self.proposed or key in self.expired

    def codes_for(self, product_id: int) -> list[str]:
        """Codes that identify this product and nothing else today."""
        return sorted(key for key, ids in self.valid.items() if ids == {int(product_id)})

    def verdict(self, values: Iterable[Any], url: str | None = None) -> CodeVerdict:
        """Judge every known code on the page and in its URL together."""
        keys = [article_key(value) for value in values]
        if url:
            keys += url_code_keys(url)
        codes = tuple(dict.fromkeys(key for key in keys if self.knows(key)))
        if not codes:
            return CodeVerdict()
        valid = {pid for key in codes for pid in self.valid.get(key, ())}
        proposed = {pid for key in codes for pid in self.proposed.get(key, ())}
        expired = {pid for key in codes for pid in self.expired.get(key, ())}
        if len(valid) == 1:
            if proposed - valid:
                ids = tuple(sorted(valid | proposed))
                return CodeVerdict(CODE_REVIEW, None, REASON_CODE_CONFLICT, ids, codes)
            (product_id,) = valid
            return CodeVerdict(CODE_VALID, product_id, None, (product_id,), codes)
        if valid:
            return CodeVerdict(CODE_REVIEW, None, REASON_CODE_SHARED, tuple(sorted(valid)), codes)
        if proposed:
            return CodeVerdict(
                CODE_REVIEW, None, REASON_CODE_PROPOSED, tuple(sorted(proposed)), codes
            )
        return CodeVerdict(CODE_REVIEW, None, REASON_CODE_EXPIRED, tuple(sorted(expired)), codes)


def match_page_or_url(
    facts: dict[str, Any] | None,
    index: Any,
    *,
    codes: ArticleCodeIndex | None = None,
    url: str | None = None,
    expected_product_id: int | None = None,
) -> Any:
    """The shared decision. ``facts`` is None when only the stored URL is known.

    ``index`` is the tenant's ``CatalogueIndex``. Returns a ``LinkDecision``.
    """
    from copy import deepcopy

    from app.services.listing_capture.identity import _MIN_MODEL, barcode_key, model_key
    from app.services.listing_capture.web_discovery.linking import (
        AUTO_LINK,
        NONE,
        QUEUE,
        LinkDecision,
    )

    facts = deepcopy(facts or {})
    evidence: dict[str, Any] = {
        "facts": facts,
        "expected_product_id": expected_product_id,
        "matched_keys": {},
    }
    if expected_product_id is not None and expected_product_id not in index.products:
        return LinkDecision(NONE, reason="product_not_found", evidence=evidence)

    code = codes.verdict(facts.get("stock_codes") or [], url) if codes else CodeVerdict()
    if code.state != CODE_NONE:
        evidence["article_code"] = code.to_dict()

    def known(ids: Iterable[int]) -> list[int]:
        return sorted({pid for pid in ids if pid in index.products})

    def review(ids: Iterable[int], reason: str) -> Any:
        return LinkDecision(QUEUE, candidates=known(ids), reason=reason, evidence=evidence)

    def linked(product_id: int, how: str) -> Any:
        if product_id not in index.products:
            return LinkDecision(QUEUE, reason="no_identity_on_page", evidence=evidence)
        if expected_product_id is not None and product_id != expected_product_id:
            return review([product_id], "identity_mismatch")
        return LinkDecision(AUTO_LINK, product_id=product_id, how=how, evidence=evidence)

    page_barcodes = [key for key in map(barcode_key, facts.get("barcodes") or []) if key]
    by_barcode = {
        key: sorted(index.barcodes[key]) for key in page_barcodes if index.barcodes.get(key)
    }
    if by_barcode:
        evidence["matched_keys"] = by_barcode
        ids = known(pid for found in by_barcode.values() for pid in found)
        return linked(ids[0], "gtin") if len(ids) == 1 else review(ids, "ambiguous_identity")

    claims = [
        key for key in map(model_key, facts.get("models") or []) if len(key) >= _MIN_MODEL
    ]
    by_model = {key: sorted(index.models[key]) for key in claims if index.models.get(key)}
    model_ids = known(pid for found in by_model.values() for pid in found)
    if by_model:
        evidence["matched_keys"] = by_model

    if page_barcodes:
        # The page names a barcode that is not in the catalogue.
        if len(model_ids) == 1:
            stored = [
                key
                for name in ("ean", "upc")
                if (key := barcode_key(getattr(index.products[model_ids[0]], name, None)))
            ]
            if stored:
                return review(model_ids, REASON_BARCODE_CONFLICT)
            if code.state == CODE_NONE or model_ids[0] in code.candidates:
                return linked(model_ids[0], "model")
            return review([*model_ids, *code.candidates], REASON_MODEL_CONFLICT)
        if model_ids:
            return review(model_ids, "ambiguous_identity")
        if code.state != CODE_NONE:
            return review(code.candidates, REASON_BARCODE_CONFLICT)
        return LinkDecision(QUEUE, reason="no_identity_on_page", evidence=evidence)

    if code.state == CODE_VALID:
        product_id = int(code.product_id or 0)
        if model_ids == [product_id]:
            return linked(product_id, "model")
        if product_id in model_ids:
            return linked(product_id, HOW_ARTICLE_CODE)
        # A site that prints its own article code in the model field has not named another model.
        own = {model_key(article_key(value)) for value in code.codes}
        if model_ids or any(
            claim not in own and model_key(article_key(claim)) not in own for claim in claims
        ):
            return review([product_id, *model_ids], REASON_MODEL_CONFLICT)
        return linked(product_id, HOW_ARTICLE_CODE)

    if len(model_ids) == 1:
        # An old code says nothing about today, so it does not contradict the model.
        if (
            code.state == CODE_NONE
            or code.reason == REASON_CODE_EXPIRED
            or model_ids[0] in code.candidates
        ):
            return linked(model_ids[0], "model")
        return review([*model_ids, *code.candidates], REASON_MODEL_CONFLICT)
    if model_ids:
        return review(model_ids, "ambiguous_identity")
    if code.state == CODE_REVIEW:
        return review(code.candidates, str(code.reason))
    return LinkDecision(QUEUE, reason="no_identity_on_page", evidence=evidence)


def code_confirms_product(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int | None,
    product: Any,
    facts: dict[str, Any],
    url: str | None = None,
) -> bool:
    """True when this page has no barcode or conflicting model and the customer's code names ``product``."""
    if customer_id is None or not isinstance(session, Session):
        return False
    from app.services.listing_capture.web_discovery.linking import AUTO_LINK, CatalogueIndex

    codes = ArticleCodeIndex.load(session, str(tenant_id), int(customer_id))
    decision = match_page_or_url(
        facts,
        CatalogueIndex.from_products([product], str(tenant_id)),
        codes=codes,
        url=url,
        expected_product_id=int(product.id),
    )
    return decision.outcome == AUTO_LINK and decision.how == HOW_ARTICLE_CODE


def page_identity(
    session: Session,
    *,
    tenant_id: str,
    customer_id: int | None,
    product: Any,
    facts: dict[str, Any],
    url: str | None = None,
) -> str | None:
    """``barcode``, ``model`` or ``article_code`` when the page is this product, else None."""
    from app.services.listing_capture.identity import corroboration

    how = corroboration(facts, product)
    if how is not None:
        return how
    if code_confirms_product(
        session,
        tenant_id=tenant_id,
        customer_id=customer_id,
        product=product,
        facts=facts,
        url=url,
    ):
        return HOW_ARTICLE_CODE
    return None

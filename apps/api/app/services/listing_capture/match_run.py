"""The automatic matching run: one customer on one site, in short steps, until it is done.

``Matcher`` does the work and knows nothing about queues or schedules (those are in
``match_schedule``). A run has three stages:

1. **listings**: stored listings with no product. The page decides; when it cannot be read, only an
   article code in the stored URL can.
2. **pages** (only on a site confirmed for the customer): product pages found by an earlier run or
   listed in the sitemap, the likely ones first (``page_rank``). Every page is checked against all
   of the customer's stocked products at once.
3. **search** (confirmed site with a site search): the existing discovery, a few products per step.

An exact match is linked and registered. An unclear one goes to the existing review queue. What was
read is kept per URL for a few days, so the daily run opens only new pages. Every request goes
through the polite getter: robots rules, site spacing and pauses apply unchanged.

The writes go through a ``Sink``. The dry run uses the same ``Matcher`` with ``DrySink``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.cst_listing_seed import CstListingSeed
from app.models.dimensions import DimCustomer, DimProduct
from app.models.listing_capture import CustomerListing
from app.models.listing_link import LINK_CONFIRMED, ListingLink
from app.models.listing_site import ListingSite
from app.services.listing_capture import discovery
from app.services.listing_capture.identity import page_facts_from_html
from app.services.listing_capture.match_apply import (
    ALREADY,
    IN_REVIEW,
    LINKED,
    OTHER_PAGE,
    REJECTED,
    REVIEW,
    Written,
    link_blocker,
    link_match,
    review_listing,
    review_page,
)
from app.services.listing_capture.site_fetch import site_spacing_seconds
from app.services.listing_capture.site_pause import paused_until
from app.services.listing_capture.web_discovery.linking import (
    AUTO_LINK,
    QUEUE,
    CatalogueIndex,
    LinkDecision,
    _previously_decided,
    feed_seed_decision,
    read_page_decision,
    unread_page_decision,
)
from app.services.listing_capture.web_discovery.matching import (
    HOW_ARTICLE_CODE,
    REASON_CODE_CONFLICT,
    ArticleCodeIndex,
)
from app.services.listing_capture.web_discovery.page_facts import page_facts_from_html as read_facts
from app.services.listing_capture.web_discovery.page_rank import rank_pages
from app.services.listing_capture.web_discovery.pages import robots_sitemaps
from app.services.listing_capture.web_discovery.scoring import normalize_host
from app.services.listing_capture.web_discovery.search_parsers import detect_block
from app.services.listing_capture.web_discovery.sitemaps import sitemap_page_urls

STAGE_LISTINGS = "listings"
STAGE_PAGES = "pages"
STAGE_SEARCH = "search"
STAGE_DONE = "done"

MORE = "more"
WAITING = "waiting"
DONE = "done"

REASON_OTHER_PAGE = "other_page_confirmed"
REASON_UNREADABLE = "page_unreadable"

# Pages opened per run. The rest is picked up by the next run, and the count is reported.
MAX_PAGES = 400
MAX_SITEMAPS = 25
REUSE_DAYS = 6
MAX_KEPT_PAGES = 1500
SEARCH_PRODUCTS_PER_STEP = 2
MAX_WAITS = 3
MAX_IDLE_STEPS = 4
STEP_SECONDS = 40.0
MAX_STEP_SECONDS = 240.0
_GONE = {404, 410}
_SEARCH_END = {
    discovery.REASON_NO_SEARCH,
    discovery.REASON_ROBOTS,
    discovery.REASON_BOT_CHECK,
    discovery.REASON_SCRIPT_PAGE,
    discovery.REASON_NO_CATALOGUE,
    discovery.REASON_NO_FETCH,
    discovery.REASON_NO_SITE_KEY,
}


class Sink(Protocol):
    def link(self, **kwargs: Any) -> Written: ...
    def listing_review(self, **kwargs: Any) -> str: ...
    def page_review(self, **kwargs: Any) -> str: ...
    def save(self) -> None: ...


@dataclass
class DbSink:
    """Writes, one committed item at a time, so a stopped step keeps what it finished."""

    session: Session

    def link(self, **kwargs: Any) -> Written:
        return link_match(self.session, **kwargs)

    def listing_review(self, **kwargs: Any) -> str:
        return review_listing(self.session, **kwargs)

    def page_review(self, **kwargs: Any) -> str:
        return review_page(self.session, **kwargs)

    def save(self) -> None:
        self.session.commit()


@dataclass
class DrySink:
    """Records what would be written. Runs the same checks and writes nothing."""

    session: Session
    links: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)

    def link(self, *, site: Any, customer: Any, url: str, decision: LinkDecision, run_id: str,
             listing: Any = None) -> Written:
        blocked = link_blocker(
            self.session, site=site, customer_id=int(customer.id),
            product_id=int(decision.product_id or 0), url=url, listing=listing,
        )
        if blocked is not None:
            return Written(blocked)
        self.links.append({"url": url, "product_id": decision.product_id, "how": decision.how,
                           "listing_id": getattr(listing, "id", None),
                           "evidence": decision.evidence})
        return Written(LINKED)

    def listing_review(self, *, site: Any, listing: Any, decision: LinkDecision,
                       candidates: list[dict[str, Any]]) -> str:
        if _previously_decided(self.session, listing, int(site.id)):
            return REJECTED
        self.reviews.append({"url": listing.url, "reason": decision.reason,
                             "candidates": candidates, "listing_id": int(listing.id)})
        return REVIEW

    def page_review(self, *, site: Any, customer: Any, url: str, product_id: int,
                    decision: LinkDecision, candidates: list[dict[str, Any]]) -> str:
        self.reviews.append({"url": url, "reason": decision.reason, "candidates": candidates,
                             "product_id": product_id})
        return REVIEW

    def save(self) -> None:
        return None


class _Paused(Exception):
    pass


class _OutOfTime(Exception):
    pass


def new_state() -> dict[str, Any]:
    return {
        "stage": STAGE_LISTINGS,
        "after_listing_id": 0,
        "pages": None,
        "page_at": 0,
        "brands": [],
        "ranked_brands": [],
        "linked": {},
        "counts": {},
        "activations": [],
        "waits": 0,
    }


SearchStep = Callable[[Session, dict[str, Any], int], dict[str, Any]]


@dataclass
class Matcher:
    session: Session
    state: dict[str, Any]
    facts: dict[str, Any]  # url -> what was read there, kept between runs
    tenant_id: str
    customer: DimCustomer
    site: ListingSite
    index: CatalogueIndex
    getter: Any
    sink: Sink
    run_id: str
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    search: SearchStep | None = None
    on_page: Callable[[dict[str, Any]], None] | None = None

    def __post_init__(self) -> None:
        self.site_key = str(self.site.site_key)
        self.customer_id = int(self.customer.id)
        self.spacing = site_spacing_seconds(self.site.rate_limit_seconds)
        self.codes = ArticleCodeIndex.load(self.session, self.tenant_id, self.customer_id)
        self.domain = discovery._confirmed_domain(  # noqa: SLF001
            self.session,
            tenant_id=self.tenant_id,
            customer_id=self.customer_id,
            site_key=self.site_key,
        )
        ids = discovery._catalogue_product_ids(  # noqa: SLF001
            self.session, tenant_id=self.tenant_id, customer_id=self.customer_id
        )
        self.stocked = {pid for pid in ids if pid in self.index.products}

    # ------------------------------------------------------------------ one step

    def step(self) -> str:
        """Work until the getter's time budget is used. Returns more, waiting or done."""
        before = self._position()
        result = self._step()
        # A step that got nowhere gets a longer one next time, and gives up after a few.
        self.state["idle"] = (
            int(self.state.get("idle") or 0) + 1
            if result == MORE and self._position() == before
            else 0
        )
        if self.state["idle"] >= MAX_IDLE_STEPS:
            self.state.update(stage=STAGE_DONE, reason="site_too_slow")
            return DONE
        return result

    def _position(self) -> tuple[Any, ...]:
        pages = self.state["pages"]
        return (
            self.state["stage"], self.state["after_listing_id"], self.state["page_at"],
            None if pages is None else len(pages), self.state.get("search_after"),
            self.state["counts"].get("opened"),
        )

    def _step(self) -> str:
        try:
            if self.state["stage"] == STAGE_LISTINGS:
                self._listings()
                self.state["stage"] = STAGE_PAGES
            if self.state["stage"] == STAGE_PAGES:
                if self.domain:
                    self._pages()
                self.state["stage"] = STAGE_SEARCH
            if self.state["stage"] == STAGE_SEARCH:
                if not self._search():
                    return MORE
                self.state["stage"] = STAGE_DONE
        except _OutOfTime:
            return MORE
        except _Paused:
            until = paused_until(self.getter.policy.store, self.site_key, now=self.now())
            self.state["resume_at"] = (until or self.now() + timedelta(hours=1)).isoformat()
            self.state["waits"] = int(self.state.get("waits") or 0) + 1
            if self.state["waits"] <= MAX_WAITS:
                return WAITING
            self.state["reason"] = "site_paused"
            self.state["stage"] = STAGE_DONE
        return DONE

    def _count(self, name: str, by: int = 1) -> None:
        counts = self.state["counts"]
        counts[name] = int(counts.get(name) or 0) + by

    # ------------------------------------------------------------------ reading

    def _read(self, url: str) -> dict[str, Any]:
        """What is on ``url``: kept facts, or one polite request."""
        kept = self.facts.get(url)
        if kept is not None and not kept.get("unread"):
            read_at = datetime.fromisoformat(kept["read_at"])
            if self.now() - read_at < timedelta(days=REUSE_DAYS):
                return kept
        fetched = self.getter.get(url, gate_key=self.site_key, spacing=self.spacing)
        if fetched.refused == "site_paused":
            raise _Paused
        if fetched.refused == "time_limit":
            raise _OutOfTime
        body = fetched.body or ""
        page: dict[str, Any] = {
            "read_at": self.now().isoformat(),
            "http_status": int(fetched.status or 0),
            "refused": fetched.refused,
            "final_url": fetched.final_url or url,
        }
        blocked = fetched.refused is None and bool(detect_block(int(fetched.status or 0), body))
        if fetched.refused or blocked or fetched.status != 200 or not body:
            page.update(unread=True, blocked=blocked)
        else:
            page["facts"] = page_facts_from_html(body)
            seen = read_facts(body, page["final_url"])
            page["title"] = (seen.name or "")[:200] or None
            page["brand"] = seen.brand
        self.facts[url] = page
        self._count("opened")
        return page

    def _decide(self, url: str, page: dict[str, Any]) -> LinkDecision:
        evidence = {
            key: page.get(key)
            for key in ("http_status", "refused", "final_url", "title", "read_at")
        }
        if page.get("unread"):
            if page["http_status"] in _GONE:
                return LinkDecision(
                    QUEUE, reason=REASON_UNREADABLE, evidence={**evidence, "page_read": False}
                )
            return unread_page_decision(self.index, self.codes, url, evidence)
        # After a redirect the code has to be in the address the page was really read from.
        return read_page_decision(
            self.index, self.codes, page["final_url"], page["facts"], evidence
        )

    # ------------------------------------------------------------------ stage 1: stored listings

    def _listings(self) -> None:
        while True:
            listing = self.session.scalars(
                select(CustomerListing)
                .where(
                    CustomerListing.customer_id == self.customer_id,
                    func.lower(func.trim(CustomerListing.marketplace)) == self.site_key,
                    CustomerListing.product_id.is_(None),
                    CustomerListing.status != "delisted",
                    CustomerListing.id > int(self.state["after_listing_id"]),
                )
                .order_by(CustomerListing.id)
                .limit(1)
            ).first()
            if listing is None:
                return
            if _previously_decided(self.session, listing, int(self.site.id)):
                self._count("rejected_before")
            else:
                self._listing(listing)
                self.sink.save()
            self.state["after_listing_id"] = int(listing.id)

    def _listing(self, listing: CustomerListing) -> None:
        url = str(listing.url)
        page = self._read(url)
        found = self._decide(url, page)
        self._learn_brand(page, found)
        decision = self._with_feed(listing, found)
        if decision.outcome == AUTO_LINK:
            pid = int(decision.product_id or 0)
            other = self.state["linked"].get(str(pid))
            if other is None or other == url:
                written = self.sink.link(
                    site=self.site, customer=self.customer, url=url, decision=decision,
                    run_id=self.run_id, listing=listing,
                )
                if written.outcome == LINKED:
                    self._linked(pid, url, written, decision)
                    return
                if written.outcome != OTHER_PAGE:
                    self._count(written.outcome)
                    return
            decision = LinkDecision(
                QUEUE, candidates=[pid], reason=REASON_OTHER_PAGE, evidence=decision.evidence
            )
        saved = self.sink.listing_review(
            site=self.site, listing=listing, decision=decision,
            candidates=self.index.candidate_labels(decision.candidates),
        )
        self._count(saved)
        self._tell(url, page, decision, saved)

    def _with_feed(self, listing: CustomerListing, decision: LinkDecision) -> LinkDecision:
        """The feed's own mapping is a hint here: it can raise a doubt, never settle one."""
        seed = feed_seed_decision(self.session, listing, self.index)
        if seed is None or seed.product_id is None:
            return decision
        evidence = {**decision.evidence, "feed_seed": seed.evidence.get("feed_seed")}
        if decision.outcome == AUTO_LINK:
            if decision.how != HOW_ARTICLE_CODE or decision.product_id == seed.product_id:
                return decision
            return LinkDecision(
                QUEUE,
                candidates=sorted({int(decision.product_id or 0), int(seed.product_id)}),
                reason=REASON_CODE_CONFLICT,
                evidence=evidence,
            )
        if decision.candidates:
            return decision
        return LinkDecision(
            decision.outcome, candidates=[int(seed.product_id)], reason=decision.reason,
            evidence=evidence,
        )

    # ------------------------------------------------------------------ stage 2: pages

    def _open_products(self) -> set[int]:
        """Stocked products that still have no listing of this customer on this site."""
        have = {
            int(pid)
            for pid in self.session.scalars(
                select(CustomerListing.product_id).where(
                    CustomerListing.customer_id == self.customer_id,
                    func.lower(func.trim(CustomerListing.marketplace)) == self.site_key,
                    CustomerListing.product_id.is_not(None),
                )
            ).all()
        }
        return self.stocked - have - {int(pid) for pid in self.state["linked"]}

    def _pages(self) -> None:
        self._register_confirmed()
        if not self._open_products():
            return
        if self.state["pages"] is None:
            self.state["pages"] = self._found_pages() + self._sitemap_pages()
            self.state["pages"] = list(dict.fromkeys(self.state["pages"]))[:MAX_PAGES]
        while True:
            while int(self.state["page_at"]) < len(self.state["pages"]):
                if not self._open_products():
                    return
                self._page(self.state["pages"][int(self.state["page_at"])])
                self.state["page_at"] = int(self.state["page_at"]) + 1
                self.sink.save()
            # A matched page printed its brand: that word may point to more of these pages.
            if set(self.state["brands"]) <= set(self.state["ranked_brands"]):
                return
            more = [url for url in self._sitemap_pages() if url not in set(self.state["pages"])]
            self.state["pages"] = (self.state["pages"] + more)[:MAX_PAGES]

    def _register_confirmed(self) -> None:
        """Pages already confirmed for a stocked product, with no listing yet: read their price."""
        rows = self.session.scalars(
            select(ListingLink)
            .where(
                ListingLink.tenant_id == self.tenant_id,
                ListingLink.site_id == int(self.site.id),
                ListingLink.status == LINK_CONFIRMED,
                ListingLink.product_id.in_(self._open_products() or {0}),
            )
            .order_by(ListingLink.id)
        ).all()
        for link_id, pid, url, evidence in [
            (int(r.id), int(r.product_id), str(r.url), dict(r.evidence or {})) for r in rows
        ]:
            how = evidence.get("how") or evidence.get("corroboration")
            how = "steward" if evidence.get("steward") else str(how or "confirmed_link")
            decision = LinkDecision(
                AUTO_LINK, product_id=pid, how=how,
                evidence={
                    "facts": evidence.get("facts") or evidence.get("page_facts") or {},
                    "confirmed_link_id": link_id,
                },
            )
            written = self.sink.link(
                site=self.site, customer=self.customer, url=url, decision=decision,
                run_id=self.run_id,
            )
            if written.outcome == LINKED:
                self._linked(pid, url, written, decision)
            self.sink.save()

    def _found_pages(self) -> list[str]:
        """Pages an earlier discovery proposed for this customer."""
        rows = self.session.scalars(
            select(CstListingSeed.raw_json)
            .where(
                CstListingSeed.customer_id == self.customer_id,
                CstListingSeed.marketplace == self.site_key,
                CstListingSeed.status == "proposed",
            )
            .order_by(CstListingSeed.id)
        ).all()
        urls = [str((raw or {}).get("url") or "").strip() for raw in rows]
        return [url for url in urls if url and self._same_site(url)]

    def _same_site(self, url: str) -> bool:
        try:
            return normalize_host(urlsplit(url).hostname or "") == normalize_host(self.domain or "")
        except ValueError:
            return False

    def _sitemap_pages(self) -> list[str]:
        origin = f"https://{self.domain}"

        def fetch(url: str) -> tuple[int, str]:
            fetched = self.getter.get(url, gate_key=self.site_key, spacing=self.spacing)
            if fetched.refused == "site_paused":
                raise _Paused
            if fetched.refused == "time_limit":
                raise _OutOfTime
            return int(fetched.status or 0), fetched.body or ""

        # The sitemap reader swallows errors raised by ``fetch``; keep the stop and raise it after.
        stopped: list[Exception] = []

        def guarded(url: str) -> tuple[int, str]:
            if stopped:
                return 0, ""
            try:
                return fetch(url)
            except (_Paused, _OutOfTime) as exc:
                stopped.append(exc)
                return 0, ""

        roots = robots_sitemaps(guarded(origin + "/robots.txt")[1])
        roots = [*dict.fromkeys([*roots, origin + "/sitemap.xml"])]
        roots.sort(key=lambda item: 0 if "product" in urlsplit(item).path.lower() else 1)
        found = sitemap_page_urls(roots, guarded, max_children=MAX_SITEMAPS)
        if stopped:
            raise stopped[0]
        urls = [url for url in found if self._same_site(url)]
        products = self.session.scalars(
            select(DimProduct).where(DimProduct.id.in_(self._open_products() or {0}))
        ).all()
        brands = list(self.state["brands"])
        ranked = rank_pages(
            urls, products=products, links=self._known_links(), brands=brands, codes=self.codes
        )
        self.state["ranked_brands"] = brands
        self.state["counts"]["sitemap_urls"] = ranked.considered
        self.state["counts"]["likely_pages"] = len(ranked.urls)
        self.state["own_words"] = ranked.own_words
        if not ranked.urls:
            self.state["reason"] = "no_likely_pages" if urls else "no_sitemap"
        return ranked.urls

    def _known_links(self) -> list[tuple[str, str]]:
        """Product pages already linked anywhere in this tenant, for the words they share."""
        rows = self.session.execute(
            select(CustomerListing.marketplace, CustomerListing.url)
            .join(DimCustomer, DimCustomer.id == CustomerListing.customer_id)
            .where(DimCustomer.tenant_id == self.tenant_id, CustomerListing.product_id.is_not(None))
        ).all()
        rows += self.session.execute(
            select(ListingSite.site_key, ListingLink.url)
            .join(ListingSite, ListingSite.id == ListingLink.site_id)
            .where(ListingLink.tenant_id == self.tenant_id, ListingLink.status == LINK_CONFIRMED)
        ).all()
        return sorted({(str(site), str(url)) for site, url in rows})

    def _page(self, asked: str) -> None:
        page = self._read(asked)
        if page.get("unread"):
            self._count("unreadable")
            self._tell(asked, page, None, "unreadable")
            return
        url = page["final_url"] if page["final_url"] != asked else asked
        if not self._same_site(url):
            self._count("other_site")
            return
        decision = self._decide(url, page)
        self._learn_brand(page, decision)
        if decision.outcome == AUTO_LINK:
            self._page_match(url, page, decision)
            return
        open_products = self._open_products()
        likely = [pid for pid in decision.candidates if pid in open_products]
        if not likely:
            self._count("no_match")
            self._tell(url, page, decision, "no_match")
            return
        if decision.outcome != QUEUE:
            return
        candidates = [
            {**row, "title": page.get("title")}
            for row in self.index.candidate_labels(decision.candidates)
        ]
        candidates.sort(key=lambda row: row["product_id"] != likely[0])
        saved = self.sink.page_review(
            site=self.site, customer=self.customer, url=url, product_id=likely[0],
            decision=decision, candidates=candidates,
        )
        self._count(saved)
        self._tell(url, page, decision, saved)

    def _page_match(self, url: str, page: dict[str, Any], decision: LinkDecision) -> None:
        pid = int(decision.product_id or 0)
        if pid not in self.stocked:
            outcome = "not_stocked"
        elif str(pid) in self.state["linked"]:
            outcome = OTHER_PAGE
        else:
            written = self.sink.link(
                site=self.site, customer=self.customer, url=url, decision=decision,
                run_id=self.run_id,
            )
            outcome = written.outcome
            if outcome == LINKED:
                self._linked(pid, url, written, decision)
                return
        self._count(outcome)
        self._tell(url, page, decision, outcome)

    def _learn_brand(self, page: dict[str, Any], decision: LinkDecision) -> None:
        brand = str(page.get("brand") or "").strip().lower()
        if decision.outcome == AUTO_LINK and brand and brand not in self.state["brands"]:
            self.state["brands"] = [*self.state["brands"], brand][:5]

    # ------------------------------------------------------------------ stage 3: site search

    def _search(self) -> bool:
        """One step of the site's own search. True when there is nothing left to search."""
        if self.search is None or not self.domain or not self._open_products():
            return True
        outcome = self.search(self.session, self.state, SEARCH_PRODUCTS_PER_STEP)
        self.session.flush()
        self._register_confirmed()
        self.sink.save()
        if outcome.get("paused"):
            raise _Paused
        self.state["search_reason"] = outcome.get("reason")
        if outcome.get("after") is None or outcome.get("reason") in _SEARCH_END:
            return True
        # No product got further twice in a row: the site is too slow to search in a step.
        stuck = outcome["after"] == self.state.get("search_after")
        self.state["search_stuck"] = int(self.state.get("search_stuck") or 0) + 1 if stuck else 0
        self.state["search_after"] = outcome["after"]
        return self.state["search_stuck"] >= 2

    # ------------------------------------------------------------------ bookkeeping

    def _linked(self, pid: int, url: str, written: Written, decision: LinkDecision) -> None:
        self.state["linked"][str(pid)] = url
        self.state["activations"].extend(written.activations)
        self._count(LINKED)
        self._tell(url, self.facts.get(url) or {}, decision, LINKED)

    def _tell(self, url: str, page: dict[str, Any], decision: LinkDecision | None,
              outcome: str) -> None:
        if self.on_page is not None:
            self.on_page({
                "url": url, "page": page, "outcome": outcome,
                "product_id": decision.product_id if decision else None,
                "how": decision.how if decision else None,
                "reason": decision.reason if decision else None,
                "candidates": list(decision.candidates) if decision else [],
            })


def step_seconds(state: dict[str, Any], spacing: float) -> float:
    """The time budget of the next step: short, longer only when the last one got nowhere."""
    idle = int(state.get("idle") or 0)
    return min(max(STEP_SECONDS, 3 * spacing) * 2**idle, max(MAX_STEP_SECONDS, 3 * spacing))


def trim_facts(facts: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """Keep recent readable pages only, newest first, within the size limit."""
    oldest = now - timedelta(days=REUSE_DAYS)
    kept = [
        (page["read_at"], url, page)
        for url, page in facts.items()
        if not page.get("unread") and datetime.fromisoformat(page["read_at"]) > oldest
    ]
    kept.sort(key=lambda item: item[0], reverse=True)
    return {url: page for _at, url, page in kept[:MAX_KEPT_PAGES]}


def make_getter(*, budget_seconds: float, site_key: str, last_request_at: float | None) -> Any:
    """The polite getter for one step. Spacing carries over from the previous step."""
    from app.services.listing_capture.site_fetch import FetchPolicy
    from app.services.listing_capture.web_discovery.cache import HttpCache, RobotsCache
    from app.services.listing_capture.web_discovery.polite import PoliteGetter

    policy = FetchPolicy(time_limit_seconds=budget_seconds)
    if last_request_at is not None:
        ago = max(time.time() - float(last_request_at), 0.0)
        policy.last_request_at[site_key] = time.monotonic() - ago
    return PoliteGetter(policy, HttpCache(), RobotsCache())


def last_request_time(getter: Any, site_key: str) -> float | None:
    at = getter.policy.last_request_at.get(site_key)
    return None if at is None else time.time() - (time.monotonic() - at)


def search_step(tenant_id: str, customer_id: int, site_key: str, policy: Any) -> SearchStep:
    """The existing product search for this one pair, resumed from the run's own cursor."""
    from app.services.listing_capture.observation import default_http_hop
    from app.services.listing_capture.site_pause import MemorySitePauseStore

    def run(session: Session, state: dict[str, Any], limit: int) -> dict[str, Any]:
        store = MemorySitePauseStore()
        site_id = session.scalar(
            select(ListingSite.id).where(
                ListingSite.tenant_id == tenant_id, ListingSite.site_key == site_key
            )
        )
        cursor = f"discovery:{tenant_id}:{customer_id}:{site_id}"
        store.set(
            cursor, {"after_product_id": int(state.get("search_after") or 0)}, ttl_seconds=3600
        )
        report = discovery.discover_reporting_customers(
            session,
            tenant_id=tenant_id,
            http_get=default_http_hop,
            product_limit=limit,
            run_store=store,
            fetch_policy=policy,
            only_customer_id=customer_id,
            only_site_key=site_key,
        )
        rows = [row for entry in report["customers"] for row in entry.get("sites") or []]
        if not rows:
            return {"after": None, "reason": None}
        row = rows[0]
        stopped = (row.get("fetch") or {}).get("stopped")
        reason = row.get("reason")
        paused = stopped == "site_paused" or reason == discovery.REASON_PAUSED
        after = row.get("next_after_product_id")
        if after is None and stopped == "time_limit":
            after = int(state.get("search_after") or 0)
        return {"after": after, "reason": reason, "paused": paused}

    return run


__all__ = [
    "ALREADY",
    "DONE",
    "IN_REVIEW",
    "MORE",
    "WAITING",
    "DbSink",
    "DrySink",
    "Matcher",
    "last_request_time",
    "make_getter",
    "new_state",
    "search_step",
    "trim_facts",
]

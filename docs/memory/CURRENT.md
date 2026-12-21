# CURRENT state

**Last updated:** 2026-12-21 (Monitored Listings Unit 1 independent PASS and local commit).
**Branch:** `feat/cpor-import-centre-20261211`. Confirm HEAD with `git rev-parse`. Latest reviewed implementation unit: `83baa85b` (local commit, not pushed or deployed). The last verified live pin was `877d6d79` on the morning six-site run, API pid 32012, worker wrapper pid 39332, web pid 39440. Sol did not restart or deploy services.
**Database:** read-only preflight returned `current_database=cip`, transaction read-only on, alembic `20261218_0071`. Unit 1 tests used isolated `cip_test` and Redis logical DB 15; no live business writes or retailer requests by Sol. No hand-set reader or restore script.
**Dev topology:** Windows local. Web `:3000`, API `:8001`, Postgres `:5432` database `cip`, Redis `:6379`. Supervisor running. No Docker.

## Six-site live run (21 Dec, API and worker on `877d6d79`)

Discover & link `/listing-capture?tab=discovery` after the Amazon rerun. Each pair kept its own stored reason. Other pairs were not overwritten.

| Site | State | Adapter | Discover row | Evidence |
|---|---|---|---|---|
| Takealot | (a) | `rest_buybox_json` | Configured / None | Listings 52 and 53. Live pages R 1,599 and R 19,999, both In stock, buy box names no seller. Observations match: 52 at 08:45:14 SAST price 1599 `in_stock` seller null; 53 at 00:27:49 SAST price 19999 `in_stock` seller null. |
| Incredible Connection | (a) | `html_page` | Configured / None. Search more product pages | Listings 219 and 220, confirmed from feed proposals. Live pages R 2,299 and sale R 12,999, Add to Cart, first-party Incredible. Observations match: 219 at 08:42:37 SAST price 2299 seller Incredible Connection; 220 at 06:23:55 SAST price 12999 seller Incredible Connection. |
| Game | (b) | empty | This site asks for a human check. CIP will not complete a human check. Set up the reader again after the site serves product pages. | Pair `57:game-co-za` finished 2026-12-21T05:03:55Z, reason `bot_check`. Product HTTP is a script shell; search and the browser hit the human check. CIP did not complete it. |
| Makro | (b) | empty | robots.txt blocks this path. robots.txt blocks the path CIP needs. CIP will not fetch it. | Pair `15:makro-co-za` finished 2026-12-21T06:26:07Z, reason `robots_blocked`. Product pages can be read when served; later product GETs 307 onto robots-disallowed `/blocked`. CIP did not follow `/blocked`. 0 listings. |
| Computer Mania | (b) | empty | Site blocks automated checks. Wait until the pause ends, then set up the reader again. | One retry after the earlier pause. Task finished 2026-12-21T06:28:55Z on HTTP 429. Pause until 2026-12-21T07:28:55Z. Pair `18:computermania-co-za` reason `site_paused`. CIP did not fetch the site again. |
| Amazon | (b) | empty | Listings are not linked to products. Link each listing to a product, then set up the reader again. | 51 listing URLs, 0 linked. Pair `299:amazon` finished 2026-12-21T06:42:35Z, reason `no_listing_with_product_and_url`. Discovery still reports `no_search_url`; the stored next action is the linking step. |

## What is working

- Confirm or Set up reader runs one `(customer, site)` and stores the reason and next action on that pair.
- Takealot setup learned `rest_buybox_json` and a details pattern. Incredible setup set `html_page`. Both two-listing price checks match the live pages.
- Game, Makro, Computer Mania, and Amazon show a specific unread reason and a next action on Discover & link.
- Robots-blocked search falls through to sitemaps. A product redirect onto a robots-disallowed path stores `robots_blocked`. Existing unlinked listings stay the setup reason when discovery finds no search page.

## Monitored Listings Unit 1 — reviewed and committed in isolation

- Astra `009-rereview`: PASS against the exact 30-file manifest at baseline `3c372615` plus reviewed working changes. Commit `83baa85b` includes only Unit 1; pre-existing proposal endpoint, registry proposal hunks and `test_proposal_auth.py` remain uncommitted for Unit 2. Review exchange in ignored `docs/.tmp/listings-closeout-20261221/`.
- A pair owns a setup attempt and exact planned/accepted polling chunks. Worker outcomes are recorded after commit; retries preserve the intended IDs, prior observations and exceptions. Distinct Apply cycles can admit newly eligible stock. Publication failure cannot mask a confirmed refusal. Health follows stored outcomes. Confirmation works with scheduling disabled.
- Evidence: 157 focused, 40 adjacent and 45 additional offline API tests passed (Astra independently reran all 242). Isolated PostgreSQL 5 passed; Redis two-client reservation/claim/recovery proof passed and keys removed. Full web 345 files / 2,238 tests passed, tsc and source-only flat ESLint passed (47 existing warnings); raw workspace lint scans generated ignored `.tmp` files. Isolated Next/Playwright mocked-API recovery journey passed; real broker delivery and live deployment remain unproved.
- EIF session enforcement confirmed and startup remote closure verification returned `SESSION_CLOSURE_OK` before implementation. Final closure remains separate from Astra review.

## Read-only retailer coverage (21 Dec evening)

Counts from stored local `cip` records, no new retailer requests. Historically observed counts refer to usable HTTP 200 price observations; eligibility also requires a linked product and configured reader. Historical observations do not prove the current storefront.

| Site | Registered URLs | Linked / unlinked | Eligible | Historically observed among eligible | Latest usable eligible observation (SAST) |
|---|---:|---:|---:|---:|---|
| Takealot | 79 | 57 / 22 | 57 | 37 | 21 Dec 20:32:52 |
| Incredible Connection | 2 | 2 / 0 | 2 | 2 | 21 Dec 20:30:03 |
| Evetech | 88 | 70 / 18 | 70 | 69 | 21 Dec 20:32:57 |
| Amazon | 51 | 0 / 51 | Reader missing | 0 | — |
| Game / Makro / Computer Mania | 0 each | 0 / 0 | Reader missing | 0 | — |

Amazon has zero open review items and 51 confirmed, product-less feed seeds. A read-only dry measurement through existing exact GTIN/model and feed-seed rules found all 51 retained successful historical snapshots lacked usable identity. Fresh permitted evidence and the scoped matching workflow are still required before deciding the remaining manual work. Historical Amazon observations are not linked-product coverage. Discovery schedule, debounce and confirmation-wait settings are unset (BACKLOG-279 remains open).

## In progress / not proven

- Opus VERIFY is unavailable until 23 Dec 15:00 SAST (weekly limit). Units after `d132d50f`, and pair-setup `09ca4312` which last returned PASS WITH FINDINGS, are VERIFY-debt (BACKLOG-336). Promotion to `main` stays gated.
- Incredible pair record still holds stale `links_need_confirm` text. Discover uses configured health and shows Configured / None.
- Takealot listing 53 was not re-fetched after 00:27:49 SAST. The live page still shows R 19,999 and In stock.

## Next

1. Monitored Listings Unit 2: proposal authorization, exact identity revalidation, canonical registration and pair-scoped continuation after approved links. Preserve activation decision A.
2. Unit 3: safe reader transport and pair-scoped unlinked matching, then integrated discovery, activation, monitoring and subsequent-cycle proof. Amazon requires scoped matching against permitted evidence and in-context review.
3. After 23 Dec 15:00 SAST, run Opus VERIFY on the VERIFY-debt units in BACKLOG-336.
4. Consolidate live verification approvals after implementation; respect recorded retailer restrictions and BACKLOG-279 schedule authorization.

## Blockers requiring Warren

- No migration is pending.
- Do not promote to `main` until VERIFY-debt is cleared and Warren says promote.
- Game human check and Makro `/blocked` stay unread. CIP will not complete a bot check or fetch a robots-disallowed path.
- Live business writes, retailer requests, schedule activation, migration, service restart/deployment and main promotion require separate authority. Amazon's recorded linking stage requires engineering completion before a commercial feed or manual-link decision.

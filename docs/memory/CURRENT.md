# CURRENT state

**Last updated:** 2026-12-20 (confirm-path autoconfigure for Computer Mania and Game; Takealot stopped).
**Branch:** `feat/cpor-import-centre-20261211` (live checkout). Confirm HEAD with `git rev-parse`. Latest committed units: robots hops `341cb42a`, confirm one site `102e20cd`, details JSON learner `1de8fa9b`. Those units and docs pin `c25e30b7` are pushed. Discover UX `d1154a83` is pushed. API pid 21552 and worker wrapper pid 2688 were restarted through the supervisor and loaded `c25e30b7`. Worker log pin `sha=c25e30b7`. `/health/ready` 200. Web pid 49552. Web build `JXHE0mFzKwWNDXxWjG2VL`.
**Database:** `current_database=cip`, alembic `20261218_0071`. Confirm-path autoconfigure wrote `cip` after `current_database()` was printed. `adapter_key` was not hand-set. `restore_listing_site_readers.py` was not run.
**Deploy note:** web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f` was deployed on 18 Dec. Units at or before that pin are on the running app. Later builds replaced that id. The API and worker now run `c25e30b7`. The web build was not rebuilt for the 20 Dec reader units.

## Confirm-path live run (20 Dec, API and worker on `c25e30b7`)

- Computer Mania, customer 18, candidate 5, site `computermania-co-za`. Confirm path queued task `bdc51084-e6e3-4d86-908b-8c66b7570271`. Elapsed 13.688 s. Adapter after: empty. Patterns filled: none. Listings / linked: 0 / 0. The site answered HTTP 429 and was paused 1 h until 2026-12-20T20:19:31Z. Probe: `no_listing_with_product_and_url`.
- Game, customer 57, candidate 8, site `game-co-za`. Confirm path queued task `00099f78-6247-4aa0-b740-7dd7c7adc107`. Elapsed 428.797 s. Adapter after: empty. Patterns filled: none. Listings / linked: 0 / 0. Reason: `no_search_url` / No search page found. The run kept fetching `game-automotive-sitemap.xml`, `game-baby-sitemap.xml`, and `https://game.co.za/sitemap.xml`. The apex sitemap failed: unexpected non-standard XML DOCTYPE.
- Takealot: STOP. Customer 20 has no Discover confirm row. Steward `POST /sites/autoconfigure` is tenant-wide and takes no `site_key`. Confirm HTTP cannot run without a proposed candidate. No per-site steward path exists.
- No site got a reader, so the two-listing price check was not run.
- Incredible, read-only. B3 searched 25 products and left cursor 4495. Three of those searches: product 71 `https://www.incredible.co.za/catalogsearch/result/?q=4711387780091`, product 3331 `...?q=4711636051835`, product 4495 `...?q=4711636359399`. `robots.txt` HTTP 200, `Disallow: /catalogsearch/`. The search GET was not sent. No search body came back. No product page could match on the current hop path.
- Discover & link `/listing-capture?tab=discovery`: Incredible Connection `No product pages found`; Computer Mania `No product pages found`; Takealot `Page reader is not set yet`; Game `No search page found`. After the Game run, the tenant-wide last autoconfigure record no longer carries Computer Mania's 429 reason, so Discover shows the empty-listings fallback.

| Site | Listings | Linked | Adapter after | Patterns filled | Reason | Elapsed |
|---|---:|---:|---|---|---|---|
| Computer Mania | 0 | 0 | empty | none | HTTP 429. Site paused 1 h. Probe found no listing with product and URL. | 13.688 s |
| Game | 0 | 0 | empty | none | No search page found. Apex sitemap DOCTYPE parse failed. | 428.797 s |
| Takealot | 79 | 57 | empty | product pattern only | STOP. No per-site steward autoconfigure path. | not run |

## Robots hops, confirm one site, details JSON (20 Dec, committed, pushed, API and worker restarted)

- `341cb42a`. Discovery checks robots.txt on every redirect hop. A refused hop stops that request. A search, product, or details pattern whose path robots refuse is not stored. The Discover row shows `robots.txt blocks this path`. Makro's stored `https://makro.co.za/search?q={query}` surfaces as refused. Fixture test: a redirect onto a disallowed path. No bot-check bypass. Opus PASS WITH FINDINGS.
- `102e20cd`. A confirm runs discovery and the reader probe for that `(customer, site)` only, with its own budget. A bulk run gives each pair a fair share and resumes from a cursor so a later pair is not starved. Unit tests cover confirm scope, fair share, and probe rotation. Opus PASS WITH FINDINGS. Computer Mania and Game were rerun on `cip` through the confirm path after `current_database()` was printed. Neither site configured.
- `1de8fa9b`. When the raw HTML probe finds no identity, autoconfigure renders one listing, learns `details_url_pattern` from captured JSON URLs, and sets `rest_buybox_json` only after that JSON corroborates barcode or model on two listings. No Takealot host, path, or field is hardcoded. If the buy-box reader cannot read the JSON, or only the rendered page carries identity, setup stops. Polling does not render. Named unit tests 56 passed, database forbidden. Opus PASS WITH FINDINGS, then PASS WITH FINDINGS, then PASS. Takealot has no per-site steward autoconfigure path, so that live run stopped.
- Measure only, listing 52: rendered HTML contains EAN `4711387767535` and model `MB169CK`. Product JSON `https://api.takealot.com/rest/v-1-19-0/product-details/PLID98174082?platform=desktop` generalises to `{page_id}` and `rest_buybox.parse` reads it. `adapter_key` was not hand-set. `restore_listing_site_readers.py` was not run.

## Discover and competitor UX (20 Dec, deployed)

- `d1154a83`. Discover & link leads with one row per reporting customer: own site, reader status and reason, review count, next action. A row expands to that customer's site queue and product-page links. Not usable and other-retailer rows sit behind a count. After Apply, the preview shows Added, Sent to review, and Waiting now, then keeps the old detail collapsed. Propose candidates shows the phase, checked of total, and elapsed time, and keeps polling until the preview finishes or progress stays unchanged for 10 minutes.
- Vitest 45 passed, including Market surface 27. Competition preview pytest 24 passed, no database. `tsc --noEmit` exited 0. Opus PASS WITH FINDINGS three times (`docs/.tmp/overnight/2026-12-20/consults/c-ux-verify-r3.md`). Live Discover & link shows the B3 reasons. Takealot, Evetech, and Amazon show the site key and no site link, because those customers have no confirmed own-site domain. No discovery preview was stored, so the applied preview was not on the live page. Propose was not clicked. Viewport emulation was blocked, so the screenshots are the browser window, not 1280x800 or 390x844. The progress tests still do not cover a run longer than two minutes, or the backend progress save (C3-F3).

## Confirm to reader (20 Dec, deployed)

- `d384b887`. Confirm queues the on-demand autoconfigure run even when `discovery.confirm_coalesce_seconds` is unset. Scheduled runs still require `discovery.schedule_enabled` and both timings. The schedule setting was not written. A confirmed domain is the search origin when the seed names none. Unconfigured sites show a plain-language reason. Opus FAIL, FAIL, PASS WITH FINDINGS, then PASS.
- One approved autoconfigure on `cip`, task `f1ad2984-a95f-489a-9623-75f533d183eb`. Takealot did not configure: 57 linked listings, probe page did not match the product. Amazon stopped at linking: 0 product ids. Computer Mania and Game: search ran out of time. Incredible and Makro: search pattern filled, no product pages found. Evetech stayed `html_page`. `adapter_key` was not hand-set. `restore_listing_site_readers.py` was not run.

## Product search term (20 Dec, deployed)

- `78401b57`. Discover product search already queries `sales_model_name` and `part_number` only (`candidates.product_queries`). Site listing discovery queries barcode, then `part_number`, `model_name`, and `sales_model_name` (`discovery._identity_queries`, `identity.product_models`). Neither path searches `dim_product.name`.
- Competitor preview previously searched `"{brand} {product.name}"`, which is the long description. It now searches brand plus sales model, then model, then part number, and skips a product that has none of those. Scoring still uses `product.name` as the title. That is scoring, not the search query.
- The "In stock, not watched" product column now shows sales model or model, then part number or sku. It does not show the description. The API still returns `product_name` for other readers.
- Direct pytest: competition preview and candidates, 51 passed, no database. Worklist files 11 passed on `cip_test`, rolled back. `ALLOW_TESTS_ON_DEV_DB` was unset. Worklist vitest 9 passed. `tsc --noEmit` exited 0. No migration. `cip` was not written. Opus PASS WITH FINDINGS (`docs/.tmp/overnight/2026-12-20/consults/product-search-verify.md`). Live Coverage worklist shows `E1504GA-N82B0W · 90NB0ZT2-M026A0`.

## Competition preview ledger (20 Dec, deployed)

- `85155c6b`. `listing_capture.competition_preview` starts with `(tenant_id, preview_id)`. The task-run ledger treated the tenant id as an import-job id and raised `ValueError` on `int("default")` before the preview ran. The mapper now records that task as `competition_preview` / 0, the same shape as discovery preview. The walk of registered tasks also found `reports.fanout_import_complete`, `listing_capture.autoconfigure_sites`, `listing_capture.poll_listings`, and `listing_capture.fetch_now`. Those have branches too. Fetch-now stores the first listing id when the list has one.
- Unit tests, database forbidden: ledger files 13 passed on the merged tree. Opus PASS WITH FINDINGS (`consults/ledger-hotfix.md`). Opus read the files and could not run pytest. API pid 32744 and worker pid 25772 restarted healthy. `/health/ready` 200. No migration. `cip` was not written by this unit. After the worker restart, the next DSI or shipment apply can send `on_import_complete` report schedules again, because that fan-out task had the same crash. The default mapper still calls `int()` on an unknown task's first argument (BACKLOG-335).

## Planner channel and ledger (18 Dec, committed, deployed 18 Dec)

- `8da03b8e` merges `33b81b1a` and `339cd4ca` from `fix/C-20261217`. The evidence note lists the sell-through run rate over the horizon, cover surplus, and the suggested cost. A seed case keeps its stored channel and type, and the panel says so. One saved channel fills a request that leaves channel out. Two saved channels and no choice still refuse. `channel_not_configured` and `promotion_type_not_configured` have sentences. `channel_required` and `promotion_type_required` become "Choose a channel." and "Choose a promotion type." The competitor-price read still accepts `approved` and `auto`. No new migration. `cip` was not written.
- Direct pytest on the merged tree: the two new builder tests and the planner sell-through sources, 35 passed. No database write. `DATABASE_URL` pointed at `cip_test` so Settings could load, and was unset after. `ALLOW_TESTS_ON_DEV_DB` was unset. On the side branch before the merge, the builder file and the sources file were 45 passed, and the three planner vitest files were 17 passed. Opus PASS WITH FINDINGS (`consults/laneC-finish.md`). Opus ran the builder file (12 passed) and the planner vitest set (136 passed) and wrote no database. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. The auto filter has no planner test (BACKLOG-333). Unknown channel codes and the cost wording differ (BACKLOG-334).

## Competition matrix (18 Dec, committed, deployed 18 Dec)

- `6ebdb5d2` (with `1a662ddd`). `GET /api/v1/competition/matrix` reads only. A row is one of our products. A column is a retailer host. Our price is the newest stored listing snapshot for that product and host, parsed again. Their price is the newest stored competitor price for that competitor product and host. Nothing is calculated from the other price. A cell with neither price nor competitor is left out. Visible mappings are `auto` or `approved`, and both the product and the competitor product belong to the signed-in tenant. A failed read returns `data_unavailable` and the page shows a load error.
- The review queue is on Competitor mappings. It reads the latest preview and lists the review band. Confirm selected and Confirm each post the existing confirm route, which uses the same writer. A later confirm keeps the earlier candidate ids. A match that already exists leaves the queue. The buttons are shown to a steward or admin. Start points the queue at the new preview. The worker does not point it back at an older one. No new migration. `cip` was not written.
- The matrix is `/competition?tab=matrix`. Direct pytest on the merged tree: apply and preview-start unit files, 12 passed, no database. Matrix cell vitest 2 passed. Market surface vitest 27 passed. `tsc --noEmit` exited 0. The matrix database test passed on `cip_test` and rolled back. `ALLOW_TESTS_ON_DEV_DB` was unset. Opus FAIL, then PASS WITH FINDINGS (`consults/c7.md`). Opus read the files and could not run pytest. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. A confirm that stores nothing does not say why (BACKLOG-328). A new preview clears the queue before it finishes (BACKLOG-329).

## Competition writer (18 Dec, committed, deployed 18 Dec)

- `1efe0e2b`. Approve, reject, delete, and both clear-all routes use the signed-in tenant. A mapping follows its product's tenant. A price follows its competitor product's tenant. Another tenant's row is left as it was. Clear-all still requires confirm. Proved on `cip_test` and rolled back. `cip` was not written.
- The catalogue propose function and `POST /competition/mappings/propose` insert nothing. They return `state` `retired`. The only application insert of a mapping is `apply_competition_plan` (`_write_row`), which confirm also uses. `seed_demo.py` still builds demo rows and is not a request path.
- Propose candidates starts `POST /listing-capture/competition/previews`, which queues the existing `listing_capture.competition_preview` task, then applies that plan when the status is done. Live fetch off returns 409 and queues nothing. At `1efe0e2b` the button polled for two minutes. `d1154a83` keeps polling until the preview finishes, or until status, phase, and checked counts stay unchanged for 10 minutes. The start and apply routes require a steward or admin. The button is still shown to other roles (BACKLOG-327).
- Each preview row carries the time that page was read. Rows from one read share it. Apply upserts the price on that time, so a second apply of the same plan updates the one price. The shelf lookup uses only the newest snapshot for that host. No ISO price on that snapshot leaves the row unscored. No new migration.
- Direct pytest on this tree before the docs commit: unit and preview files, 37 passed, no database. Propose-button vitest, 2 passed. `tsc --noEmit` exited 0. The database files, 6 passed on `cip_test`, rolled back, including the cross-tenant actions. `ALLOW_TESTS_ON_DEV_DB` was unset. Opus PASS WITH FINDINGS (`consults/writer.md`). Opus read the files and could not run pytest. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`.

## Competition prices (18 Dec, committed, deployed 18 Dec)

- `2f765b66`. A required price band reads the same-retailer shelf price from the latest stored listing snapshot whose URL host matches the candidate page. The snapshot is parsed again. Nothing is fetched. A sale price below a list price in the same currency is the current price, and `on_promo` is set. One price is not a promo. No snapshot, no ISO currency, or a different currency leaves the row unscored.
- Apply upserts the brand on tenant and name, and the product on tenant and page address when the address is present. A price is written only with an ISO currency, on competitor product, host, and observed time, with the promo flag. The same key updates that row. Undo still removes only an `auto` mapping and keeps the product. A later apply keeps the earlier mapping ids.
- At this commit the propose route stayed and was tenant-scoped, and approve, reject, delete, and clear-all were not. `1efe0e2b` retired that insert and scoped those row actions. Mapping and price lists were already limited to the signed-in tenant.
- Migration `20261218_0071` revises `20261218_0070`. It adds `fact_competitor_price.on_promo` and a unique index on `(tenant_id, page_url)` where `page_url` is not null. Proved upgrade, downgrade, upgrade on `cip_test`. `cip_test` was left at `20261218_0071`. This unit did not migrate `cip`. On 20 Dec `cip` is at `20261218_0071`. `ALLOW_TESTS_ON_DEV_DB` was unset.
- Direct pytest on the merged tree: unit, page-fact, and preview files, 49 passed, no database. The database file, 2 passed on `cip_test`, rolled back. Opus PASS WITH FINDINGS (`consults/C6.md`). Opus read the files and could not run pytest. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. The page-read stamp and the single propose writer are in `1efe0e2b` (BACKLOG-324 and BACKLOG-325 done).

## Competition apply (18 Dec, committed, deployed 18 Dec)

- `eb415998`. One writer, `apply_competition_plan`, reads a scored preview. A number at or above the plan's auto threshold is stored as `approval_status` `auto`, audited, and removable while it is still `auto`. The competitor product stays. A score between review and auto stays on the queue until the selected ids are confirmed as `approved`. Below review is not written. An empty score, a boolean, or a plan with no approval writes nothing. `eligible` is not read. The same pair applied again is skipped. Routes are `POST /listing-capture/competition/previews/{id}/apply`, `/confirm`, and `/undo`. They use the competition plan store and take no lock. The two approved-price readers also accept `auto`.
- Direct pytest on the merged tree: apply unit file, 5 passed, no database. The database test passed on `cip_test` at `20261218_0070` and rolled back. `ALLOW_TESTS_ON_DEV_DB` was unset. This unit did not migrate `cip` and did not write it. On 20 Dec `cip` is at `20261218_0071`. Opus PASS WITH FINDINGS (`consults/C5.md`). Opus read the diff and could not run pytest. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. One product per page is `2f765b66` (BACKLOG-323 done).

## Competition scores (18 Dec, committed, deployed 18 Dec)

- `de4cc957`. `score_competitor_candidate` scores only from the comparability config it is given. An unset config returns score None, decision None, and `unscored`. There is no stand-in weight. Classes use `normalise_class` on the text stored under that attribute key. Numbers use `parse_quantity` and the saved tolerance. The price band compares two shelf prices in the saved currency, within the saved percent of the internal price. A required gap leaves the score empty. Optional gaps are left out and the remaining weights are scaled to 1. The decision is auto, review, or drop from the saved thresholds. `eligible` is not a score.
- Preview sets `eligible` only when the score is present and the decision is auto or review. It still writes no mapping and no price. `propose_competitor_mappings` with no config returns created 0 and does not query. The propose route's tenant scope is in `2f765b66`. `PoliteGetter.get` checks `allowed_hosts` before the cache and withholds a cached body whose final host is outside that list.
- Direct pytest on the merged tree: scorer unit file and preview file, 24 passed. No database. No web file changed. Opus PASS WITH FINDINGS (`consults/320.md`). Opus could not run git or pytest (`SESSION_PUSH_REQUIRED`).
- Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. The live shelf price is in `2f765b66` (BACKLOG-322 done). A page number still drops its unit (BACKLOG-318). List and propose reads are tenant-scoped there; approve, reject, delete, and clear-all are not (BACKLOG-317). The cached final-host branch is in the getter and is not the branch the cache test hits.

## Class ids (18 Dec, committed, deployed 18 Dec)

- `b34fbf75`. Spec noise is left out of `normalise_class` by structure, with no brand, GPU-name, or memory-type list. A joined `8G`, a lone `g` on a short number, a bare memory amount (a power of two, or three times a power of two), a memory-type word (letters then a short generation), and the unit word `in` are left out. `in` does not remove the model number before it. `RTX 4060` and `RTX 4060 Ti` stay different. `16`, `16 GB`, and `RAM 16` are not classes. `Ryzen 7 7735HS` stays `7-7735hs`.
- Direct pytest on the merged tree: comparability unit file, 14 passed. The unit conftest forbids a database connection. No web file changed. Opus PASS WITH FINDINGS. Opus could not run git or pytest (`SESSION_PUSH_REQUIRED` on its shell). Leftovers are BACKLOG-321. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`.

## Competition preview (18 Dec, committed, deployed 18 Dec)

- `cfb306b6`. A preview reads pages and stores a plan. It writes no competitor brand, product, mapping, or price. Empty competitor brands, sites, or category labels refuse the run before search. A robots refusal is not parsed. A private address sends no request. A host outside the saved site list, including the target of a redirect, is not fetched. An excluded host is dropped even when it is also on the site list. Our own GTIN excludes the page. A missing required attribute flags `spec_missing` and stays ineligible; the run still finishes. Scoring and the cache allow-list check are in `de4cc957`, above. At this commit the preview did not call `normalise_class` or `score_competitor_candidate`.
- The task `listing_capture.competition_preview` is on the default queue, not on beat. Live fetch off returns before a session. This unit did not migrate `cip`. On 20 Dec `cip` is at `20261218_0071`. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`.
- Direct pytest: preview, robots, and comparability, 66 passed. No database. Opus FAIL on an excluded-host test that did not prove the check, then PASS WITH FINDINGS. Opus could not run the tests (its shell was closure-gated). The cache allow-list gap was closed in `de4cc957` (BACKLOG-319).

## Competition page facts (18 Dec, committed, deployed 18 Dec)

- `8dd5e358`. The existing extruct parse now keeps `additionalProperty` name/value pairs from the first product. A complete GTIN with a wrong check digit stays on the raw evidence and is not a barcode. An 11-digit UPC that lost its leading zero still matches by digits. A bad check digit in the page JSON does not get a second chance from embedded JSON.
- Direct pytest: page-facts, GTIN, and linking, 83 passed. Linking was pointed at `cip_test`. The page-fact tests open no session. Opus PASS WITH FINDINGS, then PASS WITH FINDINGS after the two medium findings were closed. A `QuantitativeValue` drops its unit text (BACKLOG-318). Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`.

## Competition tenant scope (18 Dec, committed; `cip` at `20261218_0071` on 20 Dec)

- `6b39d705`. Migration `20261218_0070` revises `20261209_0069`. Competitor brand and product gain `tenant_id` (backfill `default`). A brand name is unique per tenant. The product gains optional `page_url`. A mapping is unique on product plus competitor product. A price gains optional `currency` (`varchar(3)`, null on new rows as well) and is unique on competitor product, channel, and time, including a missing channel. Row security stays off.
- Live `cip` was read at `20261209_0069` with 0 rows in all four tables. This unit did not upgrade `cip`. `cip_test` went upgrade, downgrade, upgrade and was left at `20261218_0070`. Rolled-back probes rejected a repeated brand, a repeated null-channel price, and a repeated mapping, and allowed one brand name on two tenants. An ORM insert that omits `tenant_id` stored `default` and was rolled back. Model tests 4 passed with no database.
- Opus PASS WITH FINDINGS. The price upsert and the tenant filter on list and propose reads are in `2f765b66`. Approve, reject, delete, and clear-all were scoped in `1efe0e2b` (BACKLOG-317 done). `cip_test` was later left at `20261218_0071`. The endpoint test in `test_competition_propose_import.py` was re-run there and its three tests passed. Clone of `cip` was not taken (`SMOKE_ADMIN_PASSWORD` unset). On 20 Dec `cip` is at `20261218_0071`. Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`.

## Competition comparability (18 Dec, committed, deployed 18 Dec)

- `593fd2ea`. `competition.comparability` is absent until a steward saves it. No weights, brands, or class-token lists are seeded. A class id is the model span after a memory size is removed, including a size written with a space or in front of the model. A steward correction replaces that id. The panel is on Settings for a steward or admin.
- Wired + unit-tested. Comparability unit tests 12 passed with no database. Form tests 3 passed. `tsc --noEmit` exited 0. Opus: FAIL, FAIL, then PASS WITH FINDINGS. Leftovers are BACKLOG-315.
- Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. Later builds replaced that id. The running web build is `JXHE0mFzKwWNDXxWjG2VL`.

## Customer merge fix (18 Dec, merged, deployed 18 Dec)

- Merged onto this branch at `5bf73722` from `fix/merge-derived-20261217` (`a36a27cd`). Deployed 18 Dec in web build `8ZQrgsc_KO-YtTpjMhsJ8` at `c952926f`. It deletes the loser's velocity rows and non-override demand-forecast rows inside the merge, then queues the existing recompute. Evidence unique-key collisions block the preview and the confirm. Once a task id exists, a status check that fails or never finishes says the result is unknown. The dialog does not say the merge succeeded and does not say nothing changed.
- After the merge, on this checkout: dialog vitest 15 passed, `tsc --noEmit` exited 0, `tests/test_customer_full_merge.py` 11 passed. That pytest printed `current_database=cip_test`. `ALLOW_TESTS_ON_DEV_DB` was unset. Opus: PASS WITH FINDINGS, then FAIL, then PASS WITH FINDINGS. Dialog leftovers are BACKLOG-316.
- 18 Dec live UI, before this fix was on the running app: 6236 merged into 20. 5591 into 20 rolled back on the grain key. That pair was held until this fix was deployed. The pair was not retried on 20 Dec. 1910 into 11 is not selectable (BACKLOG-314). Homeless records were not merged.
- Read-only on `cip`, rolled back: 0 exact similarity groups. 222 related-name default pairs, none blocked. 5591 has 494 derived forecast grains already on 20 (0 overrides). 5678 has 26, all already on 295 (0 overrides).
- Clone applies of 5678 into 295 and 5591 into 20 are halted: `SMOKE_ADMIN_PASSWORD` is unset. `pg_dump` is present. Do not clone 1910 into 11. Do not merge those pairs on live `cip` until the clone has run or Warren accepts that gap.

## Web hygiene set aside; web rebuilt (17 Dec)

- The 16 Dec pre-push hygiene work (web eslint ignores, settings and CST test fixes, `admin/imports`, vitest part scripts, PriceMatrixLens shard timeout, AGENTS.md test guidance, its CURRENT/CONTEXT lines) now lives on `fix/web-hygiene-20261216` (`2c5e66c8`, worktree `.worktrees/web-hygiene-20261216`, pushed). WIP: Opus FAIL, 3 `tsc --noEmit` errors in `admin/imports`, not reviewed. It is the next correction unit. Its 10 files were restored to HEAD in the live checkout after a file-by-file diff match.
- Web rebuilt from the clean checkout at `9d8fea2c` (tsc 0 errors): build id `AjX8Qbohkd3kGZAbe0fql` -> `nel3NnnF2VkxlN2wLVr0J`. Web restarted through the supervisor (pid 43072); `/login` 200 and serves the new build id. The Discover UI changes (own sites first, Other retailers section, checked name guesses copy) are now visible.

## Discover close-off: checked name guesses (17 Dec, committed and pushed)

- `1a539870` + `affec24b` + `323f2803`. D-0154 (ledger, scope N-0102): checked name guesses. Domains come from the stored name's normalised variants × the tenant domain endings, proposed only when they resolve, at most 6. A guess alone is kept only when its home page names the customer, then goes to review; it is never auto-accepted. A guess that a product search also found follows the ordinary rules, capped at review. Names of customers merged into a customer are name-search variants. Aliases and merged names are not guessed (BACKLOG-312).
- Read-only duplicate check of the 8 reporting customers (`docs/.tmp/overnight/2026-12-17/14-reporting-duplicates.py`): 11 "Hifi" vs 1910 "Hi-Fi Corporation" is not flagged by the Duplicates or Related screens (BACKLOG-314). Merges are Warren's, in the UI.
- BACKLOG-312 (dealer-group and source-alias variants), 313 (containment signal), 314 (normaliser hyphen/Corporation gap).
- Opus: FAIL on `1a539870` (1 blocking, fixed in `affec24b`), then PASS WITH FINDINGS on the fix (applied in `323f2803`).
- The 3 `tsc --noEmit` errors in `admin/imports` (`CstImportJobResolutionSection.tsx`, `useCstCandidatesPage.ts`) come from the uncommitted hygiene work in the working tree, not from Discover.

## Discover: own sites first (17 Dec, committed and pushed)

- `1427baf1` + `cf63060f`. Preview runs the own-site pass (on file, email, name search) for every customer, then product searches, then product pages, so the time limit cannot starve a later customer's own-site search. A customer cut short gets a note. Name search: stored name, name without legal suffixes (existing normaliser), approved global aliases (`customer_source_token_alias`, no source or distributor), quoted then unquoted, max 4. Product search: sales model and part code only (description dropped).
- A name + country-ending match that refuses the check (challenge, or home page redirected to a robots-disallowed path) goes to review as "This site blocks automated checks", never auto. Weaker claimants carry `possible_lookalike` and go to review below the stronger one. Product-search-only sellers with no identity move to `other_retailers`, shown in the collapsed "Other retailers selling these products" panel on Discover & link; never applied.
- DNS name guesses stay off: the 27 Nov close-off (`3bdf609a`) says "Domain/site detection per Warren ... Free search only." Warren to decide whether verified guesses are wanted.
- Live check, report only: makro.co.za and www.makro.co.za redirect every request to `/blocked`, which robots.txt disallows; the browser fallback reads through the same polite getter and is refused. No capture code changed.
- Tests on `cip_test`: discovery 206 + API 17 (in two halves; the file alone exceeds 5 minutes). Web Discover vitest 27. tsc: no new errors. Opus: PASS WITH FINDINGS; 1-4 applied, 5 (alias hits need a matching home page; trading-as names can use all 4 searches on quoted variants) and 6 (lookalike label can go stale in the queue) deferred.

## Monitored Listings Discover (17 Dec, committed and pushed, not deployed)

- Warren ran Discover for all reporting customers at 09:45. Attempts: `ddgs_auto` error `ddgs ValueError`, `ddg_html` paused, `ddg_lite` unsupported, `ddgs_auto` paused.
- Diagnostic `docs/.tmp/discover-diag/diag_customer11.py` (read-only DB transaction, rolled back; pause store not touched) built customer 11's first query with the real builder and called ddgs auto once: 10 rows, every href a relative `/go/v1/<opaque token>`, none accepted by `unwrap_result_href`. `_ddgs_page` then raised `ValueError('No usable ddgs result URLs')` (old `search.py:349`). The token carries no target URL, so this is not a parser gap.
- Fix `86edaed3` + `0fff8eff`: rows with no usable URL return an empty page with reason `no_usable_urls`. No pause is written, the answer is not cached, and `ddg_html` still runs. `_run_provider`'s except branch is unchanged, so timeouts, network errors, 202/403/429 and other exceptions still pause.
- Tests on `cip_test`: search 83 passed; candidates + preview write-free 33 passed. Opus consult: PASS WITH FINDINGS. Its finding (do not cache the empty answer) was applied in `0fff8eff`.
- Not live until the worker is restarted (preview runs in the worker). The API does not run this code. The live search pause was not cleared; it expires on its own.
- Not done, recommended separately: give `ddgs_auto` its own gate key so a failure in auto cannot pause `ddg_html`; require a hyphenated region in the search-options validator.
- Push of `86edaed3`..`555a86ba` (17 Dec): no web file changed, so `pnpm lint` and the web test parts do not apply to it. Only API search code, its tests and docs changed.
- Worker restarted through the supervisor at 12:18 (wrapper pid 50008, healthy 12:19:30), so the no-usable-URLs fix is live. `restart-dev.ps1` refuses while the supervisor runs; the worker-only path is `cip-supervisor-stop.ps1 -Component worker -Restart`.
- Follow-up `91c09757` + `5fa52926`: `ddgs_auto` pauses on its own key `search:ddgs_auto`, so an auto failure no longer pauses `ddg_html`; the two still share the tenant's spacing (auto may query DuckDuckGo itself). The search-options region must be country-language (`za-en`) and is stored lowercase. Test: a `ddg_html` answer with no usable URLs is empty and falls back to SearXNG. Search + settings 105 passed, candidates + preview 33 passed (`cip_test`). Opus: PASS WITH FINDINGS; findings 1, 2, 4, 7 applied. A pause written before this deploy under `search:html.duckduckgo.com` still blocks `ddg_html` until it expires. Open: the settings form gives no region hint and shows the region error under another field (web, not changed).

## Catalogue gaps (16 Dec, committed, not deployed)

- Assignment 02. Read-only inspection of `cip`, then a code correction. No live resolve, alias, migration or restart. Reviewed and committed by Claude Code, which reran 26 gap tests and 50 adjacent CST steward tests on `cip_test` and removed an unused helper. Review follow-ups are BACKLOG-310.
- **Pre-push exception, 16 Dec (approved by Warren).** The branch was pushed to `origin/feat/cpor-import-centre-20261211` although the pre-push checks did not pass:
  - Lint: plain `pnpm lint` does not finish within 10 minutes, because eslint walks the stale untracked `apps/web/.next-*` build folders. With those folders and `.tmp` excluded, web lint has 0 errors and 47 warnings.
  - `pnpm test:web` cannot finish in one 10-minute run. Run in four parts (`vitest run --shard=N/4`), it covered 337 files and 2,195 tests.
  - The Settings page save test times out (17 s against a 15 s limit) every run. The sell-through steward "source identifiers" test (`CstImportJobResolutionSection.test.tsx`) is flaky: it failed in 2 of 3 runs.
  - Both failures predate this work. Neither test, nor the code it covers, changed in the pushed commits, and an earlier full run had already recorded both files failing. The fix is the next Cursor assignment.
- Sell-through resolve goes through `resolve_cst_candidate_sync`. A candidate is resolved only when at least one open line in its own job and customer scope is updated; otherwise it stays unchanged (`skipped_no_lines`). The count returned is lines, not candidates. Sell-through does not write a global ProductAlias. The customer article alias stays on `remember_cst_product_mapping`, and a restricted-circulation barcode still writes nothing.
- The same fail-closed line rule applies to DSI. Shipment and CPOR writers are unchanged. DSI scan still takes `needs_review` only. DSI list rows stay one per candidate and remain selectable.
- List, scan, preview and apply share `cst_gap_actionable`: `needs_review`, ignored as `ignore_no_catalogue`, or a legacy ignored row explicitly marked `catalogue_gap`. Catalogue-has-product ignores and identifier warnings are listed separately and are not gaps.
- Scan takes `after_token` and returns `next_cursor` and `truncated`. The worklist shows scanned N of M and continues on request. The grid row id is per candidate. The deep link uses the newest job, and several jobs open a list. Counts stay staging lines and units, with fact units at 0.
- Tests used `cip_test`, not `cip`. Gap scan, resolve and catalogue-gap: 26 passed. CST mapping and bulk: 25 passed. Steward memory: 8 passed. Identifier slots: 25 passed. Catalogue-gap unit file rerun after the DSI list correction: 5 passed. Web vitest: 16 passed. `tsc --noEmit` exited 0. `git diff --check` exited 0, with an existing CRLF notice on `test_cst_catalogue_gap_b129.py`. Browser smoke was not run. API `:8001`, the worker and web `:3000` need a restart before this is visible.
- Open for Warren: whether a later loaded job supersedes an older open candidate for the same customer and token. Job 1713 has `error_summary` exactly `Cancelled by user` while status is completed, so it is not treated as a user cancel. The live `catalogue_gap_bulk_resolve` path has never marked a candidate on `cip` (counts were 0).

## Inbound shipment progress (16 Dec, committed, not deployed)

- Correction for `inbound_shipments`, reviewed by Claude Code, committed and pushed under the 16 Dec pre-push exception (see Catalogue gaps), not deployed or browser-smoked. Generic-retry inline 503 deferred as BACKLOG-309. The wizard loads the focused shipment job, including a fresh upload that has not changed the URL. A resting job uses that row; an in-flight validate or apply uses only its own fresh snapshot. Apply claims the existing pipeline dispatch lock. Finished shipment jobs stay on the existing task menu for 60 minutes, ordered by `completed_at`. Dismissal is one finished attempt (`task_id` plus `completed_at`), so dismissing validation does not hide a later apply. A failed apply with evidence and no facts retries through `imports.shipment_apply` and keeps stewardship. When the broker is down, that retry runs the same apply inline and returns the finished job. A second apply claim while one is busy returns 409. A job that already has facts, or has no evidence, is left for the operator. A user cancel records `completed_at`, so a later cancel of the same job stays visible after the first was dismissed. A user cancel is not written over as a successful validation or apply. A late response from a previous job does not start polling the job now on screen. Stewardship refresh invalidates the menu once. An unknown review count is not shown as ready. Job 1718 was not rerun. The running API, worker, and `next start` build do not contain this diff. Apply-retry concurrency was proven with a mocked lock, not Postgres.
- `.cursor/rules/engineering-rules.mdc` is not in the tree. The memory palace still lists it. It was not invented.

## Mustek historical DSI (15 Dec, deployed locally)

- Supervisor deployment `deploy-20261215-160438.json` passed at 16:04 SAST. Build `iLN4V8Mc9nnsi6aB1Sy5d`, healthy API, worker and web, fresh heartbeat and stable launches. Local web served the new mapping label. No validation or Apply started during deployment.

- Warren paused CPOR and Listings. Job 1716 recovered from the province checkpoint defect. Apply succeeded at 18:02 SAST. Reconciliation, velocity and forecasting finished. 20,646 sell-out facts and 651 returns. All 897 pending staging rows have steward ignore markers. Do not rerun for duplicate review.
- Supervisor deployment `deploy-20261215-182205.json` passed at 18:22 SAST. Customer search includes approved aliases, related names prompt review before automatic provisional creation, and inactive polls no longer supply progress. 87 focused API tests and 54 web tests passed. Browser reached login. Warren owns signed-in review and any merge decisions under Admin → Customers → Duplicates → Related names. See BACKLOG-308.
- Separated region evidence from checkpoint progress. Failed DSI jobs now signal worker failure. Optional fallback product mapping uses the same matcher only on blank primary values. Scope the resolution cache by product column and distributor. No customer or alias writes. Syntax and diff checks only. Warren owns verification and validation. See BACKLOG-308.

## CPOR matching and case readiness (15 Dec 2026, deployed)

- Supervisor deployed `38b05a6b` at 10:50 SAST, record `deploy-20261215-105015.json`, web build `gAbGQ9S4fH81EUlPvJu3n`. API ready 200, fresh worker heartbeat, two web 200s a minute apart, stable launches. Public tunnel already blocked on outbound TCP 7844. No migration or live mappings, case writes or plan actions.
- Historical and payment staging share DSI's tenant-scoped party cache. Payment stays exact-only. D-069(b) keeps similar parties review-only. The historical screen separates text similarity, qualitative confidence, supporting history and readiness. Only the plan grants automatic mapping.
- D-068 product alternatives are checked over each customer, distributor and window. Prior positive shipments, actual POD, DSI transaction/invoice dates, inventory and completed sell-through help review. A direct collision needs one eligible variant with shipments and DSI purchases agreeing within every window, without conflicting history.
- Job 1714, read-only replay of 226 outstanding tokens. 29 medium, 175 low, 22 without suggestions, none ready to map. Seven previous assignments on 25 rows lack exact support or recorded confirmation. Review before applying. Summary and apply share blockers including mixed customers and reversed dates. 345 of 1,335 cases eligible versus 348 before.
- 161 API checks and 5 boundary tests passed on `cip_test`, plus 23 focused web tests and TypeScript. Full web 2,154/2,156. Both affected files passed all 10 tests when rerun serially (Settings and CST). Package lint excluding generated `.tmp` and `.next-*` trees had 0 errors and 48 warnings. Unfiltered lint fails in generated builds.
- The job's 20,268 staging rows retained the same assignment checksum, 233 token IDs and zero audit events. Playwright passed on isolated job 29259. A separate replay of 1714 against deployed web assets showed the expected counts, bands, product evidence and seven prior choices. Two replay runs reported request cleanup errors. Authenticated live verification remains open under BACKLOG-307.

- Fresh workbook test on `cip_test` job 29336. API upload, mapping and async validation succeeded in the isolated stack. Playwright opened the steward and showed customer confidence bands. Plan completed with 945 unresolved names against the test catalogue. No Apply. The browser file picker flow remains unverified. SHA-256, mapping and all 20,268 source keys matched 1714. A live repeat would reassign those staging rows (BACKLOG-307).
- Read-only replay of the fresh rows against 1714's live masters and source yielded 153 products, 72 customers and 8 distributors pending. 29 medium, 182 low, 22 without suggestions, zero automatic targets. Seven previously selected products returned to review on 25 included rows across 14 cases, plus three skipped rows. 345 of 1,335 cases eligible. Live assignment checksum unchanged.

## Next priorities from Warren (15 Dec)

- Monitored Listings first. Discovery scheduling and both timings unset. The 15 Dec 09:02 UTC poll skipped 51 Amazon and 65 Takealot listings for missing readers. Amazon has no linked products across 51 listings. Takealot has 57 linked across 79. Evetech uses `html_page`. Of 45 matrix prices marked in stock, 26 were over 30 days old. Check existing probes, linkage and freshness before changing readers. No settings changed (BACKLOG-279).
- Then competition discovery and display using the listings interaction model, then system-drafted CPOR promotion cases based on stock and market conditions.

## CPOR batch review (14 Dec 2026, 18:12 SAST)

- Deployed `e0403e12` through the supervisor, record `deploy-20261214-181204.json`. API, worker, web healthy, ready 200, fresh heartbeat, two stable web checks. No live mapping or customer creation.
- CPOR historical Customers and Distributors have Review suggestions. On the visible filtered page (or selected subset), check each correct pair, then Map confirmed. Up to 100 pairs, one guarded staging update and audit transaction. Only admin/steward may optionally remember confirmed customer aliases for this source (default off). Stale row counts or alias conflicts roll back the batch. D-069(b) unchanged. DSI ready includes actions such as provisional creation and ignore. CPOR ready only covers mappings.
- Jobs with at most 500 candidates reuse the full summary result for switching tabs, paging and filters. Larger lists retain server pagination. Suggestions precede the case list. CPOR no longer displays text similarity or a shared identifier as automatic confidence on competing choices. EAN/UPC labels use the existing Excel suffix normalizer.
- 1714 read-only. Of 19,675 named non-skipped customer rows, 16,813 already assigned. Remaining 2,862 across 72 names (58 suggestions, 14 no match). 7 distributor suggestions. A shadow evaluation of the existing product tie-break on individual promotion scopes supported 23 of 3,711 collision rows across 7 tokens, no token had two supported variants. No change to D-014 token-wide mapping.
- Before this release, Chrome confirmed refresh, counts, alias and product evidence and single/bulk provisional previews (cancelled). This release passed 112 API tests on cip_test, TypeScript and lint (48 warnings). Web run during edits 2,154/2,155. The memory checkbox test failed to find the label, then all 19 affected web tests passed on the committed code. The new production page opened, but two browser captures failed. See BACKLOG-307 for outstanding visual verification.

## Deployment and remaining review (14 Dec 2026)

- Full supervisor deploy `1448596c` (record `deploy-20261214-095915.json`, web build `Bkxm-H8Urn7wbK1hIV4z3`). API, worker, web healthy, readiness 200, login 200 twice 60 s apart. API-only follow-up `e277d5e8` via supervisor component restarts after idle checks. API and worker started 14:55 and 14:56 SAST. Readiness 200, worker heartbeat fresh, all three healthy at 14:59. No migration or live apply.
- `historical_import/resolve.py::_review_party_evidence` reuses shipment alias uniqueness and DSI name comparison. A unique approved customer alias from another source in the same tenant is advisory. Distributor and dealer-group scoped aliases are excluded. A normalized name explains an existing suggestion. Neither changes automatic readiness. Historical and payment screens share this evidence.
- Job 1714 read-only recompute 8.95 s, 226 open, 0 ready. One cross-source alias covers 1,179 customer rows. DSI normalization explains the top suggestion for 18 other customer tokens (402 rows) and 3 distributor tokens (845 rows). Counts across entities can overlap.
- Among 120 product collisions, 28 have shipment and DSI evidence for the same single variant somewhere in the windows (2,164 rows), 25 have one source only, 9 have competing variants and 58 have neither. In 105 collisions no variant met lifecycle across all windows. In 73 some customer or distributor IDs were missing. Keep the every-window rule. Review party names before reconsidering product ties.
- 109 focused API tests passed on cip_test. Web code unchanged since 56 focused tests passed after two failures in the broader run. Signed-in live Chrome showed 1714 validated in the Import Centre. The browser tool timed out twice capturing the full steward screen, so live counts, preview and customer creation remain unverified. Use the table link `/admin/imports?job=1714`. Adding the template parameter opened the first step during the check.

## CPOR stewardship (14 Dec, through f57accc0)

- Step 1 covered speed. This follow-up changes CPOR historical matching and review. D-068 uses the shared identifier resolver. D-069(b) keeps fuzzy names for review. A unique exact name or approved source alias can be ready. Conflicts stay open. Inferred bases and unscoped product aliases alone are insufficient. For exact product collisions, see `historical_import/product_evidence.py` for lifecycle and DSI plus shipment evidence across promotion windows.
- Read-only shadow of 1714 on cip, no apply. Of 226 remaining tokens (146 products, 72 customers, 8 distributors), the old 51 ready were 47 fuzzy parties and 4 fuzzy products. New plan had 0 ready. Products split into 120 collisions, 18 other review, 8 unmatched. Cold/warm builds took about 10.4/7.3 s under load, slower than step 1. A separate comparison reproduced 15,892 existing non-skipped product assignments by ID. Another 25 were unexplained by either exact rule. No rewrite or claim that these are wrong.
- Historical job-wide recompute refreshes tab counts and previews targets. Apply rechecks readiness and preview IDs. Admin/steward can explicitly create unverified customers individually or in a confirmed batch of up to 100 using the shared DSI insert. Remembering an existing customer mapping is opt-in and scoped to tenant and source. Both CPOR screens share the DSI loading component. Payment suggestions require explicit selection (BACKLOG-307 W3).
- Isolated Playwright against cip_test jobs 29259 and 29273. Historical apply changed 2 open / 1 ready to 1 open / 0 ready without reload. Provisional creation cancelled. Payment selection cleared the customer count and left the unlinked case alone. Listing discovery returned 503 with Redis isolated. Isolated checks only in this pass. Before using the changed rules on existing jobs, recompute to refresh old previews.

## Import consolidation step 1: speed (13 Dec 2026, D-069)

D-069 in `docs/STEWARD_ENGINE_DECISIONS.md` (approved by Warren on 13 Dec) records the canonical implementation per import stage (IMPORT_SYSTEM_MAP.md §5 with amendments a–c). Its consolidation order is: 1 speed, 2 steward screens, 3 matcher, 4 plan engine, 5 entity resolution. Step 1 is done:
- **Shared workbook reader** `app/services/imports/workbook_reader.py`. Full reads and the sheet list use python-calamine with openpyxl's cell conversion. Sniffs and previews use openpyxl read-only, because calamine parses the whole sheet first (1712 sniff: 11.1 s vs 0.2 s).
  - On 1712, calamine read the whole workbook in 25.1 s, against 105.7 s for openpyxl and 78.4 s for the CPOR streaming opener (which returns dates as serials).
  - Identity: 21.0 M cells over 1703 and 1712, 0 value and 0 type differences.
  - Sell-through single and group feeds, the layout preview and the worksheet list use it. `python-calamine` 0.10 is in `requirements.txt` and must be in the venv (`cip-deploy.ps1` does not pip install).
  - Not switched yet, for the §5 swaps:
    - `dsi_workbook.py:384–451`, `dsi_file_stamp.py:39/50`;
    - `cpor/historical_import/parser.py:16/142/196`, `cpor/payment_evidence/parser.py:105/176`, `cpor/customer_calendar/parser.py:218`, `cpor/claim_evidence_apply.py:130`;
    - `shipment_evidence_import.py:1179/1208/1215`, `cst_article_alias_import.py:98`, `historical_lineup.py:280–283`;
    - `commercial_planner/lineup_case_parser.py:147/160`, `lineup_bulk_backfill_preview.py:240`, `ingestion/infer.py:15–19`.
- **Shared staging write** `app/services/imports/row_batch_writer.py`, DSI's flush extracted.
  - Sell-through stages through it with COPY in 2,000-row batches, in the job's one transaction.
  - DSI calls it with its old multi-row INSERT. The SQL and parameters are byte-identical, so it is a pure move.
  - Candidates now read staged lines in id (insertion) order, because their sample lists keep the first rows seen.
- **CPOR plan compute.** Lookup tables are built once per plan and surrogates load in one query. Fuzzy keys are scored only when difflib's quick_ratio bound reaches the 0.70 bar, so the result is exact.
  - On 1714, the plan computed in 66.4 s before and 4.6 s after. 226 plan rows, 0 differences. Surrogate queries went from 226 to 1.
- **Guard** `tests/test_import_boundary.py`, AST only. It fails on a new import of a retired D-068 product matcher. The 11 existing sites across 10 callers are allowed exceptions; delete each as its swap lands.
- **Timings on cip_test, same workbook, old vs new code.**
  - 1712: 685.1 s → 368.7 s.
    - read 92.1 → 24.6 s;
    - parse 71.2 → 74.6 s;
    - resolve 47.8 → 49.6 s;
    - staging write 323.1 → 59.6 s;
    - candidates 96.9 → 108.4 s.
  - Makro 1703: 96.4 s → 43.9 s.
  - The 1712 ledger on cip had a median of 530.8 s.
- **Parity.** Staged-row hashes over all business columns were identical: 385,589 rows for 1712, 47,633 for Makro.
  - Candidates of the old runs, recomputed from their own staged rows in insertion order, equal the new runs: 1,257 and 187 candidates, 0 differences.
  - Before that recompute, 121 and 1 candidates differed only in sample-list order. The old code took samples in the table's physical order, which on the bloated cip_test table is not source order.
- **Finding for steps 2–3 (D-069 (b)).** On 1714, all 47 ready party rows are fuzzy: 40 customer and 7 distributor, by prefix or fuzzy_high. Amendment (b) allows fuzzy party suggestions to be shown only, never ready. Step 1 kept the plan output unchanged, so this is not fixed yet. 4 ready product rows are also fuzzy.
- **Remaining time on 1712:** candidates (108 s) and parse (75 s). That is the next speed work, not done here.
- **Review.** A fresh-context reviewer on a different model (Sonnet; the builder was Opus) was given only the diff and the goal. It found no must-fix issues. Fixed in `cc126e75`:
  - COPY now rounds a float on a NUMERIC column as the ORM does (`%.15g`; 1.0000499999999999 stores 1.0001).
  - A size cap on the fuzzy count matrix.
  - The guard now catches package aliases and star imports.
  - A number-format parity test, including a 1904 workbook.
  - Its report reached us only as a file (`apps/api/.tmp/import_speed/review_report.md`); three earlier runs delivered nothing.
- **Deployed 13 Dec 19:05–19:11** at `21fd8971` through the supervisor (record `deploy-20261213-191120.json`).
  - Before the deploy:
    - `python-calamine` 0.10.0 was installed into the live venv;
    - cip showed no import job or import task working;
    - the broker was empty after a listings poll finished.
  - The deploy: build ok (BUILD_ID `gqSJrHEdTXAfCQy91wWfJ`); api, worker and web restarted healthy; /health/ready 200; worker heartbeat fresh; web 200 twice, 60 s apart.
  - After the deploy: the live code reads through calamine, and the broker has 0 queued and 0 unacked.
- **Commits:**
  - Step 0: `6b584b49` (audit docs merge), `5b1267aa` (D-069).
  - Reader `a46cab58`, staging write `033cafa3`, CPOR `fe6fe846`, guard `cdf25a66`.
  - Tooling `d6bbe1e9` (`apps/api/scripts/ops/import_speed/`), review fixes `cc126e75`.

## CPOR imports in the Import Centre (11 Dec 2026, branch `feat/cpor-import-centre-20261211`)

Warren's decisions of 11 Dec: CPOR uploads are always imports; the Import Centre is the only place to upload them; Promotions & Funding links open the right type; the old routes redirect; planners keep both CPOR types, everything else stays steward/admin.

- Both types are Import Centre cards with the shared flow: Import type → Template details → Upload file → Column mapping → Validate & resolve → Apply. The steward step uses the shared steward workspace for both (payment section rebuilt on the shared components).
- No new importer or endpoint family: the existing CPOR routers gained `mapping-state` / `field-mapping` on the job.
- Fixed along the way: every payment apply raised `UnboundLocalError` (pre-existing on main); the historical job note now follows the latest apply.
- Proven on cip_test in the browser at 1280x800 as a planner: historical job 29042 and payment job 29043 each went upload → map → validate → steward → apply. Planner case C26C00003 kept workflow `draft` after both; the payment row is linked to it as evidence with "Closed" kept only as evidence.
- Commits: `b186053f` (API), `db5ee84f` (web), `ee437c3d` (fixes), `b16159e4` (independent-review fixes: every sheet's alias kept in the column choice, mapping locked during validate, stable payment row ids), plus cip_test proof tooling in `apps/api/scripts/ops/cpor_ic_*`.
- Review: codex was at its usage limit (no review); an independent fresh-context reviewer (same model family, not a different model) reviewed the diff and the fix diff: one must-fix, fixed; re-review READY.
- Deployed 11 Dec 12:55 at `b16159e4` through the supervisor (api, worker, web restarted; /health/ready 200). Live still needs `cpor_channels` and margins in Settings before a historical apply writes cases.
- Difference table: `docs/audits/CPOR_IMPORT_CENTRE_DIFFERENCES_20261211.md`. Open rows: BACKLOG-307 (finance role, sheet roles, payment suggestions/plan/async apply, payment row IDs (schema), CSV payments, planner-case collision shown only at apply, live `cpor_channels` and margins not configured).

## D-068: one product matcher for sell-through (10 Dec 2026)

Warren's algorithm of 7 and 10 Dec, recorded as D-068 in `docs/STEWARD_ENGINE_DECISIONS.md`. Sell-through matches both layouts through `product_resolution_standard.resolve_product_by_identifiers`. The rules:
- exact separator-free keys;
- a one-segment peel, accepted only on a unique full-code match;
- embedded codes read from multi-word text;
- a barcode always wins;
- step 5 for barcodes missing from the catalogue;
- lifecycle narrowing as of the row date;
- customer memory unchanged (`apply_customer_memory`);
- per-row evidence and worklist flags.

DSI, shipments, line-up, SKU economics and CPOR are unchanged and were compared in shadow only. `_product_token_key`, the index maps and the index cache are unchanged (0 diff lines). Commits are listed in D-068.
- **Clone replay** of every staged CST row (559,191, read-only): Makro +123, Evetech +364, CM +449 rows resolved, with no product changes. Job 1712: +1,586 resolved and 2,621 ready suggestions (2972, 4516, 3033, FX608JHI, one typo barcode); 90MP/90YH/90GC/90NV unchanged. 460 older-layout **Makro** rows (customer 15, jobs 965–972 and 1659–1665; the first version said Incredible Connection) move to the product their own Barcode column names, and are flagged. On older layouts a payload Barcode/EAN/UPC column now takes the barcode rules: 2,135 rows that HEAD already held become ready suggestions showing both barcodes.
- **Shadow (clone, read-only)** of DSI and shipments: DSI 215,308 same, 1,426 newly resolved, 16 different, 2,816 newly held (twins DSI separates with its distributor tie-break). Shipments 106,385 same, 4,214 newly resolved, 228 different, 111 newly held. These are the gates for BACKLOG-302.
- **Job 1712, units and value "?".** Units are parsed exactly (0 mismatches). 82 product candidates show 0 because their rows are stock-only. The value is a layout mapping gap, not a parser defect: only "Avg Price Sold Incl VAT" is mapped (26,192 rows); "Sales Value Excl VAT" (95,431 rows) is not.
- **D-068 addendum (11 Dec).** Warren decided that GS1 restricted-circulation numbers count as no barcode: EAN-13 starting 020–029, 040–049 or 200–299, and UPC-A starting 2 or 4.
  - They abstain, set off no step 5, never key a candidate and are never stored as an alias.
  - On the clone exactly 1,828 rows change, all in job 1712: 1,170 move from suggestion to resolved (FX608JHI → 70085, and the three D500 desktops on 2050002141230), and 658 stay unmatched without a gap flag.
  - Lifecycle-vs-alias stays as built.
  - Shipment ranking for sell-through is BACKLOG-306, not built.
- **Pepkor double-count check (11 Dec, clone, read-only, `.tmp/psu/dcsim.py`).** This simulates applying job 1712 with the new matcher, with IC→12, HIFI→11, OK FURNITURE→3037 and HOUSE & HOME→2035 (the feed's approved aliases on `cip`).
  - The only older overlapping facts are jobs 912 (IC) and 913 (HIFI), week 2025-06-09. `cip` holds the same.
  - Superseded: IC 2,994 rows (192 units, SOH 3,880) and HIFI 709 rows (90 units, SOH 1,507).
  - Kept because the product differs: IC 346 rows (4 units, SOH 76) and HIFI 161 rows (1 unit, SOH 28). These are four articles (10276805, 10274947, 10284643, 10288445) where the 2025 weekly file loaded the older variant and the history export carries the newer variant's barcode.
  - Kept because the item is not in the new load that week: 1,571 rows with no units and SOH 1.
  - No rows are kept for a different customer account or for an unresolved product.
  - No existing path moves the product-differs rows aside.
  - **Warren accepted the residual on 11 Dec:** two same-week Pepkor reports disagree on the variant, 5 units and 104 SOH. The 507 facts of jobs 912 and 913 stay as loaded.
- **Barcodes are point-in-time (Warren, 11 Dec).** There is no per-feed setting, and the July 2024 Pepkor file (46,130 rows, 2023-01-02 to 2024-06-17) is accepted as is. The evidence is in D-068's further decisions.
- **Lifecycle check (11 Dec, clone, read-only, waiting for Warren's decision).**
  - Lifecycle narrowing alone decided 0 rows.
  - Lifecycle picks that customer memory then decided: 190 rows (CM 106, Evetech 84; memory agreed on 152).
  - Shortlists that lifecycle only ordered: 2,548 rows.
  - Product Master lifecycle defects, identical on the clone and `cip`: 3,960 of 18,157 products. 2,795 are retired before launch, 1,464 launch after their first shipment and 497 launch after their first sale.
  - None of these defects is on the Product Master gaps worklist.
- **cip_test.** An orphaned session (pid 36048) had held 1,243 locks for about 6.75 hours on a `DELETE FROM fact_customer_sellthrough`. Its client was gone, so it was cancelled with `pg_cancel_backend`. The 1712 workbook rerun under a new test feed (job 28499) stopped at the five-minute cap during its first Validate and was not rerun. Regression jobs 28493–28498 are on cip_test.
- **Next.**
  1. Full suites in a Cursor cloud agent (`docs/handoffs/2026-12-10/CLOUD-FULL-SUITES-PROMPT.md`, BACKLOG-305).
  2. Warren's app test: see the D-068 hand-off.
  3. BACKLOG-302–304.

## CST feeds: one job per file, feed-owned layouts (9–10 Dec 2026)

Warren's decisions of 9 Dec. D1: customer is a per-row value; a single-customer upload is a feed with a fixed customer, a group upload a feed with a customer column resolved through the feed's customer aliases. D2: one job per file, Apply all-or-nothing, rows with an unmatched customer held and visible. D3: the feed is the only owner of layouts (D-067, supersedes N-0111). D4: article aliases stay per customer; the feed setting "article numbers shared across this feed's customers" only suggests a ready match, never applies it. D5: feeds are picked from a list; typing creates one only when nothing matches.

- Commits on the branch after `72eb71de`: `d1edc795`, `879d6631` (model + migration `20261209_0069`), `1ad62eb7` (retry former group jobs from the stored workbook), `b4b2cca7` (steward mapping patches only the candidate's rows in SQL), `99afee15` (sync steward endpoints, RBAC matrix), `2e5afc70`, `9ca07bf8`, `9520df10`, `5d34a612`, `3cae8f64` (review must-fixes). A customer assignment or ignore takes effect through **Validate assigned rows** (`POST /jobs/{id}/cst-revalidate`); Apply returns 409 until then. Validate claims the job, so mapping edits and a second Validate are refused while it runs. A revalidate withdraws the report slots, listing seeds and report dates it no longer carries.
- Rehearsal on clone `cip_cst_d67_rehearsal_20261209`: migration 0069 moved 14 layouts into 6 fixed feeds one-for-one; layout fingerprints matched `cip`; every historical CST job file (134) matched the same layout before and after, 0 differences.
- Pepkor on `cip_test`: the archived workbook made one job; Customers, Products and Locations filled on the first Validate; Apply loaded HIFI 38,590 and IC 74,028 facts in one transaction; 13 other chains held. Products were mapped TEST-ONLY to arbitrary `cip_test` products. Makro, Evetech and Computer Mania regressions gave identical staging digests. Workbook read holds no transaction (test past `idle_in_transaction_session_timeout`).
- Job 1711: **Retry workbook** on the job page re-runs a former group job from its stored workbook. Proved on the clone (1711 → 1712); `cip` 1711 untouched.
- Independent review: fresh `claude -p --model opus` over the diff, BACKLOG-300 and D1–D5; must-fixes fixed and re-reviewed until none remained (review 4).
- Known limits: Validate assigned rows on the full Pepkor workbook takes about 8.5 minutes; residual re-check and rebuild skip group-feed jobs; browser walk-through of D1–D5 and S11 progress not yet verified; a seed or report date the wrong customer got from an older, pre-slot upload is not reconstructed.
- 10 Dec: Warren migrated `cip` `20261204_0068` → `20261209_0069` as `postgres` after a full dump (`.tmp/backups/cip_pre0069.dump`, 3.4 GB). Read-only check: 14 layouts in 6 feeds, none without a feed, no `cst_group_layouts` left, as rehearsed. `customer_sellthrough_layout` is still owned by `postgres`, so future migrations on it need the superuser too.
**Deployed:** Local API, worker and web at `e711bfc8` (web BUILD_ID `8yIKTipOHY_yJZa7JqvV5`). The build passed. The first deployment stopped waiting for the API during a host time gap (`deploy-20261209-190628.json`). The API recovered. The supervisor restarted the worker and web from the completed build. API readiness, a fresh worker heartbeat and two web checks 60 seconds apart passed.
**Database:** live `cip` at `20261204_0068`. The new CST code was tested on `cip_test`. Live Makro checks used read-only transactions.

## Makro CST upload and steward follow-up (7–9 Dec 2026)

- Job 1702 stalled in the former inline upload path. The asynchronous upload was deployed and job 1703 initially loaded 35,972 of 47,633 staged rows across 168 weeks.
- CST flat files use a unique barcode over a disagreeing model or retailer article, record the override, and keep incompatible OEM part numbers for review. Multi-week receipt tracking uses the weeks in the rows, and the job page refreshes steward candidates when processing completes.
- Verified: 374 backend tests on `cip_test`, 53 focused web tests, typecheck and isolated browser smoke. The speed-only benchmark of the Makro workbook went from 192 s to 95 s with identical staging fingerprints. The read-only resolver run would match 7,666 held rows and leave 3,995 unmatched.
- Source review verified all 46 flagged compiled quantities against Makro's store, barcode, article and week. Of these, 31 were changes between reports for the same identifiers. The other 15 compared older facts assigned to the same product even though their barcodes name different Product Master variants. All 15 compiled lines are staged and held on job 1703.
- The loaded-job page now offers **Preview held rows**. Its read-only preview shows fact changes, report dates and the remaining product tokens. **Confirm changes** sends the reviewed preview to the existing CST apply worker. The worker checks it again, writes the confirmed changes in one transaction and refreshes the steward queue. Verified with 528 backend tests on `cip_test`, focused web tests, and the confirmation flow in an isolated browser. Warren owns the live confirmation and any remaining mapping.
- Read-only trial on `cip` for Makro job 1703 projected 7,666 inserts, 324 older facts moving to supersession history, and 3,995 rows held across 66 product tokens. Checked all 324 by store and week against the compiled job. Of these, 295 had the same product and the other 29 had the same raw barcode assigned to a different Product Master variant. Report bookkeeping would mark 162 more weeks received and move the file period and last-received date to 30 Nov 2026.
- Reinstalled the fail-closed Cursor guard from EIF `7406e7d` through the installer. The CIP commit `605f8f3a` records the regenerated manifests and pins the PowerShell launcher to LF. All 33 runtime files matched both Git checkout settings. The installed launcher denied a protected database write, a push to `main`, the dev database flag and a control-plane edit in hook-input tests. The unfinished EIF experiment is preserved. Large writes in real Cursor still require a separate transport fix (BACKLOG-285).
- The deployed preview initially returned 500 because the product-line transaction listener ran a query before the endpoint set isolation. The API fix sets repeatable-read and read-only on the connection before the listener runs. 187 focused tests passed on `cip_test`. A signed-in live browser opened job 1703's preview and showed 7,666 rows ready, 3,995 held, 324 older facts replaced and the report date moving to 30 Nov 2026. Warren owns **Confirm changes**. The local services passed release checks and the public tunnel was already blocked.
- The preview puts fact totals and report dates first. Existing and new fact details expand separately on request. The 18 focused web tests passed, and a live browser verified the summary and both detail controls before Warren confirmed the batch.
- Job 1703 shows 43,638 rows loaded and Makro's last report date of 30 Nov 2026. The Products table shows and searches the model, barcode and retailer code. Use **Back to validate & resolve** from Apply complete. **Refresh plan** uses saved suggestions. Catalogue refresh is tracked in BACKLOG-299. The 66 Makro and 67 Evetech unmatched product candidates are now marked ignored for no catalogue match.
- Read-only `cip` check on 9 Dec. Makro job 1703 saved 36,771 on-hand facts over 98 of its 168 reported weeks, through 30 Nov. Named sites are retained on the facts. Evetech job 1704 saved 2,284 customer-level on-hand facts over 77 of 120 reported weeks, through 23 Nov. A further 2,980 Makro and 347 Evetech stock-bearing source rows were excluded with the ignored products. Job-attributed reported on-hand totals matched the stored Stock gap positions for all compared product-weeks. Wave 1E still lists N-0110 and N-0111 at Verify. The Makro and Evetech results are live evidence for that review.
- Computer Mania jobs 1705–1708 failed before staging because layout 14 omitted **Inventory Qty**. The workbook has stock values. A signed-in browser verified **Check column layouts → Edit column mapping → Inventory Qty → On-hand (stock) → Upload files** sends the saved-layout correction. The intercepted submit made no live changes. Replaying that correction with the archived workbook on `cip_test` validated 10,807 rows with on-hand and was rolled back. Warren submits the corrected live upload.
- CST accepts active Customer Master accounts. **Reports expected** controls reporting and scheduling. **Customers from file** stores the workbook once and lists worksheets. Choose a worksheet and use **Check column layouts** and the shared mapper in the upload dialog. **Validate file** stages the selected rows. The group job shows **Customers**, **Products** and **Locations** in the existing steward workspace. **Validate assigned rows** makes the customer-scoped product and location candidates available there. **Apply matched rows** uses the existing CST writer from the group job. CIP retains the original workbook, sheet and source row and remembers approved mappings by feed name. On `cip_test`, the archived Pepkor workbook identified **Chain** on **Store sales** and staged 10,723 Incredible Connection and 3,978 HiFi Corp rows. The 42 focused API tests and 52 web tests passed. The deployed browser verified the upload, worksheet selection, mapper, three tabs and Apply with writes intercepted.
- CPOR upload screens were verified in a signed-in browser. Use **Promotions & Funding → Plan templates → Upload historical cases** for case-level promotion and funding history, then **Payments** for paid amounts and credit notes linked by the same case ID. The historical importer maps approved rows to ended or settled. Use **Promotion planner → Create promotion plan** for new cases that need to go through the active workflow. Warren owns the uploaded records and their confirmation.

## Customer sell-through steward parity (4-6 Dec 2026, branch `fix/cst-steward-parity-20261204`)

Warren's brief: CST stewarding to DSI parity with no hardcoded vocabulary and no fuzzy auto-apply. Commits `41c819a2` (1/n promo price, realised price, `on_promo`; migration 0068), `f7158639` (2/n money fields named with VAT basis, readers use `COALESCE(realised_unit_price, unit_sell_price)`, money-column review screen without upload), `b8e0da6b` (3/n catalogue-led matching, learned trailers per customer, steward memory), `cdf33293` (4/n map drawer at DSI level, candidate evidence), `ad1c0106` (5/n rebuild, re-score, rows matched since), docs `32a84221` (BACKLOG-290), `781cb21f` (BACKLOG-291/292).

- STOP 1 (6 Dec): `cip` `20261127_0067` -> `20261204_0068` (six nullable columns: `unit_promo_price`, `realised_unit_price`, `on_promo` on `fact_customer_sellthrough` and its staging line). Deployed `cdf33293`, BUILD_ID `qNigg8SDIvH9dMUW7PHhV` -> `xiZqwYp2baPTiVy50spm7` (record `deploy-20261206-181302.json`).
- Unit 5 (`cst_rebuild.py`): each staging line re-derived from `raw_row_payload` with the layout its file matches now (header signature, else exactly the stored columns of the layout's origin job), through column resolution, unit <-> total derivation and `finalize_cst_money`; figures the layout does not map (companion sheets) kept. Only jobs whose own loaded rows change are rebuilt; owned lines re-applied through `apply_customer_sellthrough_staging` on the same `source_key` (updated in place, nothing deleted). Re-score via `enrich_cst_open_candidates`. A loaded job's Apply step now offers "Load N rows matched since" (rows a steward mapped after the load were never loaded).
- Decisions (Warren 6 Dec): a promo price <= 0 means no promo; Game daily lines in one week are summed (13 rows of week 2025-08-11, job 911, +14 units); Evetech job 1699 loaded as a normal Apply; Game job 1664 left as loaded (its migrated layout maps `EAN/UPC` and `Sales R TY`, which the file never had); other parsers' promo read is BACKLOG-291.
- STOP 2 run on `cip` (6 Dec, `u5_run.py cip --execute --also-apply 1699`, normal services, one commit per job): 11 jobs rebuilt (911, 1659-1663, 1665, 1667, 1690, 1691, 1698), job 1699 applied, 43 jobs re-scored; no errors, no superseded rows. Per customer: Makro 977 rows on promo, 1,689 with a sell price, 1,054 with a promo price; Takealot +14 rows / +69 units, 2,342 rows ex VAT (was inc VAT, figures unchanged); Amazon +300 rows / +127 units, realised price on 2,651; Evetech +20 rows / +42 units (two lines took over equal rows of older jobs 1647 and 1654); Game +14 units, realised price on 200; Hifi, Incredible Connection, Computer Mania unchanged. Facts 25,349 -> 25,683. Queue: 1,741 open; 277 gained a suggestion, 349 became ready (catalogue-prefix matches stay suggestions).
- Verified: the run was rehearsed on a clone (`cip_u5_rehearsal`; the first rehearsal caught re-applying a validate-only job, fixed before cip); cip matched the rehearsal row by row (25,683 facts by `source_key`, 99,174 staging lines, 3,179 CST candidates, 0 differing), a second dry run on cip finds nothing to rebuild, load or re-score. Clone dropped after the match. tsc 0; `next lint` no errors; vitest imports and admin/imports 208 passed; pytest CST, alias, layout, plan, apply and parser modules passed on `cip_test`.
- Deploy (record `deploy-20261206-195456.json`): build ok, BUILD_ID `xiZqwYp2baPTiVy50spm7` -> `t7zRvBirdnMm4BaWm_IPb`; API, worker, web healthy; `/health/ready` 200; local `/login` 200 twice and public `/login` 200 at 19:55 SAST.
- Open: no promo column mapped for Game or Evetech; rows of jobs 903 (Makro 47), 917 (Computer Mania 78), 918 (Amazon 22) and Hifi / Incredible Connection kept as loaded (no saved layout matches their file); Game files needing re-upload: `Asus Week 33.xlsx` (898), `Asus Sales W27.xlsx` (921, 926, 928, 971, 1664), `Asus Sales W29.xlsx` (922), `Asus Sales W30.xlsx` (923). Map on job A does not patch already-loaded job B until it is re-processed. EIF node events for this work not recorded.

## Home restyle round 3: chart board, buttons vs links, job-default dates (4 Dec 2026, same branch)

Warren's approved chart board (D1-D11), buttons vs links on `/brief` (F) and job-default date ranges (E). Commits `241f5f98` (chart style D2/D4-D10), `82e973f7` (card heading, hover tools, one-surface KPI: D1/D2/D3/D11), `8d56dc9b` (ranked bars content-sized on home: D9), `92f7256b` (buttons vs links: F), `4db3d033` (starters open on the last 13 weeks; home runs under its saved filters: E), `5cd57cfe` and `6472c52f` (fixes from the screenshot review). Deployed `6472c52f`.

- Cards (D1-D3): no header divider, padding 18/20/16, title 15px/650, subtitle 12px secondary giving grain, scope and range in words; a generated "<label> (<breakdowns>)" title shows as the label, a typed title as typed (`widgetHeading.ts`; `autoTitleV2` moved to `builder/titles.ts`). Axis titles are visually hidden (kept for screen readers and PNG export). Edit icons hidden until hover or focus, always shown on touch (`WidgetCardHeader.tsx`).
- Charts (D4-D10, `charts.tsx`): 4 round value ticks from 0 with compact tenant-locale labels; month labels on time axes (at most 6; a crowded first month dropped; narrow cards drop touching ticks via `preserveStart`), never week codes; dashed value-axis gridlines only; linear lines (over 26 points 2px with ~16% fill and a hollow end marker; 26 or fewer 2.5px with hollow dots and values on first, highest and last, labelled under a dip so a target never reads as a minus sign); target a dashed 1.5px warning line with legend "Actual / Target: <value> / <period>"; multi-series at most 5 plus "N more not shown"; ranked-bar domain from the bars shown.
- KPI (D11): one surface (`HeadlineFigure` `embedded`), sentence-case label, third width by default; a label that only repeats the card title is visually hidden; no ISO date caption under it. Warren's own saved home layout is why "Pipeline (inbound)" is full width; left for him to resize.
- Home layout: ranked bars are a content-sized `ranked` tile kind; a tall ranked tile no longer stretches the chart beside it.
- F: an action that opens work is `ActionButton` (workbench-ui; 30px tonal, radius 8, label plus arrow, focus ring): Needs attention items use the API `action_label`, else "Review"; "Add tile". Navigation stays text links (All reports, Open Stock · Cover, Open channel intelligence, Add a target).
- E: the four job starter templates in `dashboard_templates.py` save `filters_json.date` preset `last_13_weeks` (CPOR starter was `all_time`). Existing dashboards keep their saved filters. `/brief` now runs under the home dashboard's saved filters as `/dashboards` does (no API change); header reads e.g. "Last 13 weeks · 5 Sep – 4 Dec 2026". No code or doc gave a reason for home running unfiltered.
- Verified: tsc 0; `next lint` clean on changed files; vitest dashboards, workbench-ui, overview, shell 67 files / 490 tests passed (then chart and builder suites 269 passed after the last commit); pytest `test_dashboard_v2_definitions.py` 50 passed on `cip_test` (three URLs overridden, `current_database()` = `cip_test`). Fixture `.tmp/home-restyle-20261203/round3/fixture3.py` (untracked: 140-point spiky weekly, 13 weeks with a target, 15 of 22 ranked rows with long names, 8 series, KPI 0 without target, 6 attention items) at 1440x900 and 390x844, dark and light, `/brief` and `/dashboards`: no console errors, `/brief` writes nothing, phone width 390 with no sideways scroll.
- Open: on `/dashboards` a ranked tile already on the board keeps its saved size (existing rule, `DashboardWorkspace.tsx`), so a Top-15 tile at its old height scrolls inside the card; D9 holds on `/brief` only until Warren decides.
- Deploy (record `deploy-20261204-122828.json`): build ok, BUILD_ID `gwlqrwP6XJG89NrU7Pv3w` -> `qNigg8SDIvH9dMUW7PHhV`; API, worker, web restarted healthy; `/health/ready` 200; worker heartbeat fresh; local `/login` 200 at 12:27, 12:28 and 12:29 SAST and serves the new build. The script reported FAILED at its last step (launch counts not stable: tunnel relaunched 19 -> 20): the supervisor's tunnel retry, blocked since 09:56 SAST, before the deploy. **Public `/login` 500** at 12:29 SAST. `cip` `20261127_0067` before and after; no migration.

## Home restyle: live-defect fixes (3 Dec 2026, same branch)

Warren's live screenshots showed nine defects the first fixture run missed. Commits `7b8d58b0` (API `former_labels`), `cb7f7e89` (content-sized tiles), `a15a92d5` (Job default label), `9e1e1c06` (rail width). Deployed `9e1e1c06`.

- Root cause: tile heights came from a fixed per-kind table. Now each content tile (Needs attention, KPIs, tables, Stock health, Pinned reports) is measured (`FitBox` in `HomeTiles.tsx`) and takes the grid rows its content needs (min 2, per-kind cap), re-measured when content or width changes. Charts keep a fixed box. A height the person sets in edit mode is saved with `sized: true` and wins; Tidy up and Reset clear it. Grid uses `noCompactor` plus `settleLayout` (push down on overlap, close empty row bands).
- Defect 4 cause: live widget 11 (Sell-out units, distributor x product) is a saved v1 **table**, not bars. Its grid had `height="100%"` inside an auto-height box, so it drew 0 px and only the controls showed. `WidgetBody` now gives the table an explicit height (header + up to 10 rows).
- KPI without a target stays a third wide (standard HeadlineFigure); Stock health scrolls inside its border with the Open links sticky; Pinned sized to content; Needs attention drops the owner/age line when both are unknown; target row is one slim line with zero targets, compact add tile with one or two.
- `former_labels` is now in the `/api/v1/semantics/catalog` response (response layer, `_catalog_payload`; parser unchanged), so `currentTitle` works on live data. API test on `cip_test`.
- Rail `RAIL_WIDTH` 222 (was 208): measured longest heading row (DATA & STEWARDSHIP + count + chevron) needs 193 px of a row that is RAIL_WIDTH - 29 px. No ellipsis on headings. Lab mock-up rail stays 208.
- Verified: tsc 0; `next lint` clean; vitest 805 passed across overview, dashboards, workbench-ui, shell, promotions-funding, market-listings, data-stewardship; semantics pytest 25 passed on `cip_test`. Fixture `.tmp/home-restyle-20261203/live_fixture.py` (untracked; live dashboard 4 shape, 1,678-category hbar, zero targets, KPI 0, 80+ char stock rows, 6 attention items with unknown owner and age): every tile at 1440x900 and 390x844, dark and light, has under 44 px empty space, no overflow, no clipping, scrollbars inside the border. Screenshots in `after2/`.
- Deploy OK (record `deploy-20261203-160609.json`): BUILD_ID `7lSpooYs6T0mGfK_NIFXO` -> `gwlqrwP6XJG89NrU7Pv3w`; API, worker, web healthy; `/health/ready` 200; worker heartbeat fresh; local `/login` 200 at 16:05, 16:06 and 16:09 SAST. `cip` `20261127_0067` before and after.
- **Public `/login` 500** at 16:09 SAST: supervisor reports "network blocks tunnel port 7844 (outbound TCP)" since 15:59:18, before the deploy started; next fresh attempt 16:29:18. Same symptom as 2 Dec, which cleared on retry. Not re-checked here.
- The guard hook crashed (`HOOK_INTERNAL_ERROR: ValueError: Invalid IPv6 URL`) on a command containing `https://[`; recorded as BACKLOG-286 (EIF repo).

## Home restyle (3 Dec 2026, branch `fix/home-dashboard-restyle-20261203`)

Home page (`/brief`) to the approved spec, for Warren to check. Commits `12bbe22e` (chart grammar), `ad89543f` (home grid), `0e54aeaa` (metric names and sell-through copy), `91ffa42f`/`902bfaef` (attention numbering), `d7631086` (build lint fix), `a3ad237a` (BACKLOG-285).

- One 12-column grid (`LayoutGrid`, factored out of `DashboardGrid`) holds every widget plus Needs attention, Stock health and Pinned reports; target row of up to 3 target KPI tiles plus Add a target; controls row (Job default, Home dashboard; Edit layout / Done editing, Add tile; Tidy up and Reset to job default in edit mode). Charts per row removed.
- Each person's arrangement is stored only under `/api/v1/me/ui-layout/dashboard.home.grid` (`{v:1, dashboards:{<id>:{<tile>:box}}}`); the dashboard's widget `layout_json` is never written from home. No new endpoint, no migration.
- Catalogue labels: `cst_sellthrough_units` "Sell-through units", `sellout_units` "Distributor sell-out units", `former_labels` recorded. The registry ignores `former_labels` (parser not touched); the API now returns it from the response layer (`7b8d58b0`, see the section above).
- Verified: tsc 0; vitest overview, dashboards, workbench-ui, shell, promotions-funding, market-listings and touched suites 1175/1176 in one parallel run (PriceMatrixLens timed out under load, 16/16 alone); semantics pytest 177 passed on `cip_test`; browser fixture harness `.tmp/home-restyle-20261203/` (untracked) at 1440x900 and 390x844, dark and light, view and edit, drag, resize, arrow key, Done, reload, Tidy up, Reset, on dev and on the deployed build.
- Deploy: first `cip-deploy.ps1 -Execute -SkipPull` failed at the web build (lint `react/display-name` in `charts.tsx`; record `deploy-20261203-135701.json`); no restart happened and live stayed 200. Fixed in `d7631086`; second run OK (record `deploy-20261203-140555.json`): API, worker, web healthy, `/health/ready` 200, local `/login` 200 twice 60 s apart, public `/login` 200 at 14:09 SAST.
- Open: committed `apps/web/next-env.d.ts` references `./.tmp/parity-20261202-next/types/routes.d.ts` (from the parity session); every build rewrites it to `./.next/types/routes.d.ts`, so it shows as modified. Not changed here; Warren to decide.

## Design and Discovery parity (2 Dec 2026, branch `fix/design-discovery-parity-20261202`)

Price-matrix column picker, dashboard and target tiles, 172px rail, target-builder form and trend-chart strokes to the dashboard-v2 references; Discovery scoring and redirect-refusal fixes with no per-customer logic. Local commit and deploy of this branch for Warren to check; not pushed, not merged. Migration head unchanged (`20261127_0067`). Read `docs/handoffs/2026-12-02/PARITY-HANDOFF.md` for what was done, what was verified and what is not (live Discovery on the named customers is Warren's check).

## Deploy 2 Dec 2026

- Account recovery (2 Dec): at Warren's request, reset existing user 3 through the canonical admin password handler, revoked prior sessions and recorded its audit event. Credential login returned 200 for the expected account; verification session logged out (200). Temporary credential not stored in project files. No role or tenant change.
- `scripts/cip-deploy.ps1 -Execute -SkipPull`: **OK**, exit 0, record `%LOCALAPPDATA%/CIP/deploys/deploy-20261202-124150.json`. Windows local stack; no Docker.
- First attempt built successfully but failed waiting for an exited supervisor. Started the normal hidden supervisor with `cip-supervisor-stop.ps1 -Restart`, then retried the normal deploy successfully.
- API, worker and web restarted healthy. API `/health/ready` 200; fresh worker heartbeat and diagnostic ping replied. Local `/login` 200 at 12:40:50 and 12:41:50 SAST; all component launch counts unchanged.
- Public unauthenticated GET `https://cip-public.cursorclaudemcp.workers.dev/login`: initially **HTTP 500**, with supervisor reporting outbound TCP 7844 blocked. Retry on 2 Dec at 12:56 SAST returned **HTTP 200**; fresh supervisor heartbeat reports API, worker, web and tunnel healthy. No redeploy or configuration change on this retry. The supervisor's cached `public_login` was still 500; the direct GET is the fresh observation.
- Next: monitor tunnel availability; the earlier network block is not reproduced by the latest direct GET. Historical deployment/migration claims below describe their dated sessions.

## Ledger through seq 2980 (1 Dec 2026)

`7b03c38c` records events 2964–2980. `a9ed28c8` records the close-off views and run log. This close-off did not record a suite result.

- **N-0099** is `complete` in the working-tree ledger (seq 2991). Testing and observability are filled (seq 2988–2989). Warren's acceptance is seq 2990. API suite at `eb8e3e57` on `cip_test`: 5231 passed, 0 failed, 80 skipped. Web vitest: 2053 passed, 0 failed. Named tunnel up 1 Dec 2026 14:51 SAST, pid 52048, readyConnections 4. GET `/login` 200, GET `/api/v1/auth/me` 401, GET `/docs` 404. No Cloudflare 1101 (seq 2982–2984).
- **N-0074** is `complete`. The 14:51 SAST named-tunnel check is seq 2982–2984. D-0054 is superseded and BL-0014 is cleared.
- **N-0108** is `complete`. Row sets match on live `cip`. Remeasure finished 1 Dec 2026 afternoon SAST. Brief `/api/v1/brief/signals`: 12 samples, 2 over 1.5s, max 3.615s. Cover `/api/v1/channel-ops/cover-distribution`: 12 samples, 1 over 1.5s, max 1.613s. Warren accepted those times (seq 2981).
- **N-0119** check matches live `cip` (EV-N0119-OTW-20261201) and acceptance is recorded. Baseline `BLN-N0119` is seq 2986–2987 and cites the existing retroactive close (seq 2963) plus `9213902f` (history query joins the job tenant; pulled-in ETA text) and `558c2d73` (map caption outside the map). `node.stage` to `implement` was refused: `RETROACTIVE_COMPLETE: cannot stamp implementation_run on a retroactively completed node`. `program.py verify` still lists N-0119.
- **N-0114** passed light, dark, desktop, and phone (EV-N0114-CHARTS-20261201). Acceptance is recorded. The node is `complete` (seq 2985).
- **N-0082** note corrected (seq 2979) and the node is `complete` (seq 2980). The corrected note is VERIFIED_WITH_LIMITATIONS: public GET and POST return 429 with Retry-After; the invalid-link check showed the not-valid message and no login. The second look is N-0099.

## 1 Dec 2026

Suite repair on `feat/integrate-20261103`, tested only on `cip_test`. 0067 was not applied. No margins or controlled-cost change. No deploy. No push to `main`.

The red run was not one bug. A fresh alembic database is missing pieces a long-lived database already had (import templates, the grain check, budget-ledger write policies, and a second permissive policy on listing links). Discovery fetched robots twice and treated a cut-short search as "not found". An import-triggered report still reused the shared portfolio cache. CPOR tests omitted `channel` and `currency_code`, which have no server default.

Previously failing API nodes, re-run on `cip_test`: 142 passed, 3 skipped, 0 failed. Previously failing web tests plus the supply warm-up tests: 52 passed. At that moment the full suite had not been re-run, and the bulk lineup test skipped because `cip_bulk_smoke` was still at `20261123_0066`.

Full API suite after that repair: 5241 passed, 2 failed, 0 errors, 68 skipped, 7 xfailed. Web suite: 2053 passed, 0 failed. `cip_bulk_smoke` was migrated to `20261127_0067` for the lineup test only. `cip` and `cip_test` stayed unmigrated (`cip_test` is still `20261123_0066`). No margins or controlled-cost write.

The two API failures from the 5241-pass run are fixed on this branch. The preview write check allows a preceding product-line `set_config`: that is transaction context from a pooled connection, and `SET TRANSACTION READ ONLY` still rejects a write. The bulk lineup fixture marks Amazon and PlanCustomer reporting, so the fan-out parse keeps the NB and NR lines. Those two tests passed on re-run. `test_write_pattern_on_cip_test_rolls_back` still skips: it reads confirmed URLs from `cip`, which is not on this machine.

The full run at `c27e5d0d` then failed four tests. `806439c1` fixes them. Historical DSI validate auto-apply had committed approved aliases and provisional masters for Mystery Dealer Zed, the Wootware group, and NO-SUCH-DISTI, so the next run resolved those tokens. The three tests retire only those exact matches and do not enqueue auto-apply. The assertions are unchanged. The preview check now accepts either statement order: read-only first on a fresh connection, `set_config` first when the pooled connection already carried a product-line scope. Write SQL is still rejected.

Full API suite after `806439c1`, on a `cip_test` at `20261123_0066`: 5231 passed, 0 failed, 0 errors, 80 skipped, 7 xfailed, 306.47s. No database named `cip`. This machine had no `cip_bulk_smoke`, so 80 tests skipped against 37 on the machine that already had `cip_bulk_smoke` at `20261127_0067`. 0067 was not applied to `cip` or `cip_test`. No margins write. Web suite not re-run. No push to `main`.

**Next:** leave 0067 and margins until Warren asks. Do not promote this branch to `main` from this repair.

## 30 Nov 2026

Trunk `feat/integrate-20261103` at `a985f3aa`, pushed. Deployed. BUILD_ID `ZbLRwknU5c3swqYwwNNdK`. API ready 200, worker heartbeat fresh, web `/login` 200 twice 60 seconds apart. 0067 not applied. No margins write. No push to `main`.

- Warm-up merged `e16932b8`. A settled background poll no longer pauses nav warm-up.
- Supply overview: the warm-up prefetch keeps an observer until `GET /api/v1/supply/overview` settles, so a route change no longer aborts that in-flight read and makes `/supply` ask again. Wired and unit-tested. Not deployed.
- Targets merged `b49dcd45`. `/dashboards/targets` uses My accounts, a per-tile comparison, the saved calendar, and actual-to-date through the reporting day.
- Page colours merged `a985f3aa`. Three leftover washes use the palette. Chart series, the map and the email sheet were left.
- Full note: `docs/handoffs/2026-11-30/RUN-REPORT.md`.

**Next:** leave 0067 and margins until Warren asks. Warren's open calls are in the run report (editable dates without a calendar, live tile instead of the mock ring, catalog unit text).

## 29 Nov 2026 evening

Units A, B and F were already deployed at `f26e96f3` / BUILD_ID `BFJqpUbLAb4CFNhChntie`. This session reviewed C, shipped D and E, then deployed.

- C review merged `4094ffe23f383968a574eb73d1747561c87c64a0`. An older preview can no longer replace the current run. Codex re-review: no new findings.
- D theme merged `561b2f97701fae0828f8c1c71cd21cb228a4fa33`. Shared type matches the dashboard mock-up. Login gradient and page-owned shadows and chips were left.
- E targets merged `021aaf81`. Route `/dashboards/targets`. No new table. The tile uses `definition_v2.display.target`.
- Preview plan type merged `ee76ef99c89138733acb538deef6bce791a50627` so `next build` accepts the cancelled status the API already stores.
- Deploy `ee76ef99` -> BUILD_ID `kIF7P8KGc65lis50EOqeF`. Public proof on `https://cip-public.cursorclaudemcp.workers.dev`: Edge `/login` 200, `/api/v1/auth/me` 401, `/docs` `/redoc` `/openapi.json` 404. Signed-in `/brief` (h1 Dashboard), promotions, CPOR case book, Settings, Monitored listings, Discover sites and Targets, dark and light.
- First supervisor restart did not restore the tunnel within 2 minutes. `cloudflared` 2026.9.1 rejects `--metrics` after `run`. Fix `f7868244`. Second restart: Edge `/login` 200 at about 60 seconds. A client with no browser user agent gets Cloudflare error 1010.
- BACKLOG-275 warm-up is on the deployed shell. It prefetches after the page is idle. It does not render other pages. Warren's "pages do not seem to load in the background" matches that.

**Next:** leave 0067 and margins until Warren asks. Do not restart the supervisor on a checkout older than `f7868244`. The separate `/dashboard` URL timed out through the public host; the dashboard screen is `/brief`.

## 28 Nov 2026 morning

Deploy did not run. `pg_dump` as role `cip` failed on row security for `budget_ledger_entry`. The partial 28 Nov dump was deleted. The last complete dump is the 26 Nov file, header `PGDMP`, 3375201234 bytes. 0067 is in the tree and was not applied. Margins were not saved. The clone stays blocked (42501). The note is `docs/handoffs/2026-11-28/MORNING.md`. Next is Warren's call on a complete backup, then deploy of this trunk. Do not push `main`. Do not claim closure.


**Deploy gate (BACKLOG-245, 2026-11-24):** `cip-deploy.ps1` now gates the worker on a fresh Redis heartbeat (`python -m app.worker.liveness_check --since <restart>`) plus a live pid; `celery inspect ping` is recorded as a diagnostic only (the solo pool cannot answer it while busy). **AI import (2026-11-24):** spec integrated at `docs/specs/AI_ASSISTED_IMPORT.md`; build waits on Warren's decisions (BACKLOG-271). BACKLOG-168 verified Done. **Theme (BACKLOG-272, 2026-11-24):** tokens aligned to the dashboard-v2 mockups (secondary text 0.82, dark Paper shadow 0.25). **Theme/scroll follow-up (t417u, 676fe8c3 / 98e19cf7, live 13:40):** typography and elevated chrome closer to the mockups; nested empty-space page scroll removed (AppShell main is the only scroller). BUILD_ID `FtjQS2XoM4HHQBgL0pHOw`. **Close-off (2026-11-24):** BACKLOG-262/263/264/250 closed (merged and live); stage/wave table at `docs/audits/STAGE_WAVE_STATUS_20261124.md`; EIF nodes N-0102/N-0119 built and live but closable only through EIF. **Deploy (2026-11-24 04:08):** first passing `cip-deploy.ps1 -Execute`; BACKLOG-245 Done; live BUILD_ID `q9HdrTrS8TCvaWBgiNm2y` at `4c8b0355`. **VAT (Opus R-04/R-05, merged 2026-11-24, Warren t417u):** planner SRP uses the tenant VAT rate (Settings -> tenant profile -> VAT rate), new case lines and incl-VAT SOH costs too; no implied 15%; gazetteer from tenant country. Live rate 0.15 saved through Settings at deploy. **Wave t417u (2026-11-24, coding by local Cursor):** VAT live (BACKLOG-273 Done); standalone `/promotions/timeline` reporting-only (BACKLOG-253, 14eb0cfc); planner Timeline by customer reporting-only and 6-month axis (c4f85535, t426u-t430u); timeline full width with detail in a drawer (035ff93c, t435u); reporting-only defaults on planner queues/headline counts, case book, plan templates, store-map chips and sell-through overview (19c7fd46, t437u-t440u); Discovery on live (BACKLOG-274, API live fetch via `apps/api/.env`); background loading (BACKLOG-275). Cursor jobs run one at a time (concurrent sessions tripped EIF SESSION_CLOSURE_REQUIRED). **Next agent:** Dashboard V2 slices 1 and 2 merged (BACKLOG-269 done except light-theme screenshots); BACKLOG-267 panel caption done. Next: BACKLOG-266 audit, then price fixes R-04/R-05. Read [durable handoff](../handoffs/2026-11-23/README.md).

## 26 Nov 2026 recovery status (read `docs/handoffs/2026-11-26/CURSOR-HANDOVER.md` first)

- Steps 1 (Monitored listings price matrix, SRP chain sell-out > accepted line-up > website off-promo) and 4a (theme titles, gradient, overflow, 244px nav rail to the mock-up) are merged at `f4feb367` and deployed live (backup `.tmp/backups/cip_20261126_205640_pre-step1-4a.dump`). Live text measurements pass in dark and light; mockup-vs-live comparison not done, so VERIFIED_WITH_LIMITATIONS (independent consult was cross-model Claude, Codex out of usage until 27 Nov 14:15 SAST).
- U0 (26 Nov, no product behaviour change): discovery autoconfigure commit `5f2d6971` on `feat/discovery-autodiscover-20261125`; planner timeline commit `5444352f` on `fix/planner-sellthrough-calendar-20261125` (was `cba724cc`); step 2 brief `7fa05c68` fast-forwarded onto `origin/feat/integrate-20261103`. Step 2 still needs the mock-up finish, visual gate and hand-back. Step 3 libraries and confirm bar are not built. Programme logs that had reused seq 2929+ are recorded on this branch through seq 2980 (`7b03c38c`, views and run log `a9ed28c8`).
- Not started or unfinished: Step 4b (theme through shared components), Step 2 web finish, Step 3 discovery libraries and confirm bar, Step 3b live activation, targets "Add tile" builder (awaiting Warren's confirmation), Step 5 clean-up (Warren approves deletions from a list).
- Backup method when `backup_cip.ps1` would print the DB URL: `pg_dump -Fc --enable-row-security` with `PGOPTIONS="-c cip.product_lines=*"`, URL never printed.

## Branch, database and topology

- Web last verified atc685bf63 / BUILD_ID`CbNqqIUC9jWVb7H6po90e`. API/worker last deployedb3b54f5e; no backend restart for the final UI corrections. Integration and product feature branches were pushed; no main promotion.
- Windows local ModeB; web3000/API8001/Postgres5432 database`cip`/Redis6379. No Docker. API Python3.12 venv; system3.14 only for non-API documentation scripts.
- Source/applied UI Alembic`20261120_0065`, last verified22November. Warren executed natural0063->0064->0065; do not repeat the old operator wrapper. Schema/grants/798existing relation metadata/counts and3.35GB backup/hash independently checked; exact backup path/hash in handoff.
- Retained clone`cip_ui_migrate_20261122_1df81d9e4dcb`: real backup/restore/naturalUP-DOWN-UP passed without stamping. Final browser fixtures restored to tenant1/app_user3/auth_session135/layout0 with exact full-row digests; independently rechecked READ ONLY. Sharedcip_test untouched by this continuation.
- Original untracked`.agents/`,`.eif/upgrade-history/`,`.eif/upgrade-work/`,`apps/api/.env.bak-20261117` preserved/unstaged. Source worktrees preserved; no automatic cleanup or restoration.

## Proven live / limits

- Inventory:055bc770/f8bb446f integrated2d374040; six actual browser route/redirect checks pass, including same-origin filters and Movement navigation. Movement dataset acceptance is outside those route checks. BACKLOG-266 covers other aliases.
- Line-up:071be7bb integrated7f2785d4; native button/grid double-toggle corrected.177reporting items/sixgroups and reporting header semantics checked, five acceptance records/ten real mouse-keyboard gestures pass. Approval/edit/import writes were not exercised.
- Database-map:23f47395/567f8bfa integratedc685bf63; seven independently executed live checks pass:142tables/285FKlinks, readablefit340px/zoom1, empty/clear cycles, stable positions and FK selection. ReactFlow internal-store visibility fixes transient minimapNaN; no alternate writer/layout algorithm.
- Final clean product gates:lint0errors/48baseline warnings, nonincremental types0, build84pages, unfiltered291files/1818tests0 (623.31s, no retry/filter/suppression). Clone browser Save/reload/user+tenant isolation passed with actual app ASGI IPC; unrelated shell readers stubbed, fixture bearer sessions. This does not test Save via the Next proxy/password logout or retained-client switching. Live normal sign-in/catalog/rendering separately proved.
- Web-only release0; launches5->6, others unchanged; two web/API200/healthy-state/count/build samples82.349s apart. Candidate3107 stopped after ownership checks; stale PIDs in evidence are historical. Original failures retained, never relabeled PASS. Portable summaries in handoff/evidence; raw local proof under`.tmp/coordinator-20261121/` and`.tmp/coordinator-20261122/`.
- Earlier canonical stack deploy`deploy-20261122-145442.json` remains FAILED at busy-solo Celery ping. Later idle ping/heartbeat and stability are separate evidence. BACKLOG-245 retains the heartbeat-based deploy gate follow-up; read DEV_TOPOLOGY before worker changes.

## Discovery V2 and listing scope (2026-11-24)

- Discovery V2 merged `a6f498ce` (Crawlee, Playwright, extruct, price-parser, tldextract, protego, ddgs; licences in the merge commit). Migration `20261123_0066_web_discovery` applied on live as owner after a 3.36 GB backup. Live Discovery settings saved 24 Nov 00:57 by Warren's approval (ZA, .co.za/.com, free web search, 5 s/10/20 s, browser on); schedule OFF. Discover is not hard-disabled. The buttons stay off only while `previewBlockReason` is set (`DiscoveryLens.tsx` lines 39-45; `discoveryApi.ts` line 290 when `capabilities.live_fetch` is false). `GET /listing-capture/discovery/capabilities` (`listing_discovery.py` lines 69-84) returns `live_fetch` from `listing_live_fetch_enabled()` (`observation.py` lines 230-243), which is true when `CIP_LISTING_LIVE_FETCH` or Settings `cip_listing_live_fetch` is truthy. D-0061 is not worker-only (`observation.py` line 235). This session did not read `.env`. The scheduled beat runs discovery only for tenants with `discovery.schedule_enabled` true (`tasks.py` lines 885-895); a missing `tenant_setting` row is off (migration `20261120_0064` docstring). This session did not query that row. The "schedule OFF" words above are the 24 Nov CURRENT claim, not a new query.
- Stock-based listing scope (BACKLOG-270) uses existing stock facts and the existing poll beat. Off until `listing_scope.settings` is saved for the tenant.

## Store map (BACKLOG-268) — OpenFreeMap chosen 2026-11-23

- 2026-11-24 t417u: StoreMap shares On the water's side hover cards and basemap dot/land treatment (pps/web/src/features/maps/mapHover.tsx, mapBasemap.ts). Merged a3fcbd5d to integrate (pending this deploy). Steward pin flows unchanged.

- Sell-through shows the MapLibre store map when this tenant has a TileJSON URL in tenant settings. No provider URL is hardcoded in code or migrations; Warren chose OpenFreeMap and it is stored as this tenant's setting via the existing settings API. The SVG dotted basemap remains the fallback and is still used by On the water. Attribution stays the compact OSM/provider (i) control.
- Shared land dots stay on the dense 0.7 deg / 4px grid, but are smaller and semi-transparent (SVG stroke 1.0 at about 0.42–0.45 opacity; MapLibre dotted-land uses a tighter, ~0.42 alpha stipple) so the land reads cleanly.
- Confirmed pins are not draggable until the user presses Move pin. Unconfirmed and proposed pins stay draggable. Pin moves can be undone in the session with Ctrl+Z / Cmd+Z or Undo, through the same save path. Boundary rings were replaced with the shipping-map soft glow (`MapMarker`). No store locations were auto-confirmed. BACKLOG-267 still applies. Fourways A02 and Clearwater A01 stay unverified.

## Targets / Dashboard V2 - slice 1 shipped 2026-11-24

- Personal KPI targets live on existing KPI widgets as `definition_v2.display.target` (no migration). Editor: Number options -> My target. Tile: target line, attainment rail, On track / At risk / Behind. Slice 2 (2026-11-24) adds the home dashboard choice and role-default reset (`dashboard.home` ui-layout plus the tenant setting `dashboard.job_defaults`, unset on live), stock-below-sales starters, the Overview stock health panel, attention owner/age, target period and the trend target line. See BACKLOG-269.

- Only a design spec and standalone HTML Dashboard/target-builder prototypes were recovered. Submit opens an illustrative dialog; no matching new Targets route/API/product implementation was found. Draft dark/light styling exists; the requested live redesign is not delivered.
- Exact original drafts now preserved in`docs/design/dashboard-v2/` and`docs/specs/DASHBOARD_V2.md`; they retain design-only provenance. See handoff/TARGETS_STATUS.md for source evidence and limitations.
- Earlier Dashboard visual direction approved in **both themes**, stock health BELOW sales charts. Expanded replenishment/aged-stock mock-up/detail/build pending. Previous saved light screenshot duplicated dark and is not light-theme acceptance evidence. BACKLOG-269 tracks remaining delivery.

## 24 Nov regressions and recovery

Checked in this session against `ca8f5f7f` unless a commit is named. This session did not query live `cip`.

- Theme2 `edbdfc00` (merged `b79b1d33`, ancestor of this tip) sets `h5` to `0.9375rem` (`apps/web/src/theme/cipTheme.ts` line 36). Page titles use `h5` (`PageHeader.tsx` line 29, `DomainHeader.tsx` line 43). The dashboard mock-up `h1` is 27px (`docs/design/dashboard-v2/index.html` line 62). 0.9375rem is 15px when the root is 16px. Step 4a.
- The page gradient puts a colour in `background-image` (`cipTheme.ts` line 65: `radial-gradient(...), ${t.bg.default}`). A colour is not a valid `background-image` layer, so browsers drop the declaration. The shell root paints `bgcolor: 'background.default'` (`apps/web/src/features/shell/AppShell.tsx` line 129). Step 4a.
- `f1a561cb` renders `PriceMatrixLens` for the listings lens (`MarketSurface.tsx` line 918) and does not render `ListingCaptureHealth` there. Current tests expect the matrix and expect `listing-capture-health` to be absent (`MarketSurface.test.tsx` lines 135 and 138). `0bd7ed1b` does not rewrite six tests: `git show 0bd7ed1b` is a 5-line `beforeEach` that sets `nav.search = 'tab=observations'` in `MarketSurface.test.tsx`. Step 1.
- The planner calendar scope sends `reporting_only` and `official_promotion_types` (`planner/plannerCalendarScope.ts` lines 2-10). Official types are Sell out PP, Sell-Through PP, and Stock PP (In-Direct) (`promotion_type_vocab.py` lines 9-13; filter at `cpor_cases.py` line 653). The planner list query does not drop ended rows (`PromotionPlannerSurface.tsx` lines 170-179 and 270-271). Create-case defaults the type to `Sell out PP` (line 991). Ended cases are loaded on purpose (lines 194-202 and 518). Step 2.
- Live case counts were not re-queried. `terminals\audit-20261124-recovery-sql.txt` section `cpor_superseded` is the row `0 | 310`. The Opus audit reads that as 310 live cases and 0 open (`docs/audits/RECOVERY_AUDIT_20261124.md`). The same file's type/status breakdown includes draft, ended, settled and cancelled rows.
- Takealot and Amazon `listing_site.adapter_key` values are empty; Evetech is `html_page` (same SQL file, section `listing_site`). Observations in that file: Evetech 2026-11-24, Amazon and Takealot 2026-11-04. The 19 Nov audit says commit `3ea6cce4` (3 Nov) deleted the per-site readers, and Warren stopped the 19 Nov restore because the deletion was on purpose (`docs/audits/LIVE_SCREEN_AUDIT_20261119.md` lines 31 and 146). The step prompt's "removed on 19 Nov" mixes those two dates. Step 3.
- `web_discovery/__init__.py` lines 9-10 say the scheduled path applies auto-linked sites. `apply.py` lines 300-313 queue both `auto_accept` and `queue` as proposed sites. `scheduled.py` lines 85-86 call `apply_plan(..., sites_only=True)`, which skips `apply_link_items` (`apply.py` lines 376-384). `scoring.py` lines 230-232: `auto_accept` is exact name key plus country, product hits, home HTTP 200 and robots allowed. That outcome is queued, not confirmed.

## Next

The 24-26 Nov recovery steps 0-4b have landed on `feat/integrate-20261103` (BACKLOG-269, 276-278, 280-281). Remaining work:

1. N-0099 is `complete` in the working-tree ledger (seq 2991). The `.eif` commit is not on origin: `git add` was refused `CONTROL_PLANE_PROTECTED`.
2. N-0074 named-tunnel check is recorded (seq 2982–2984). The node is `complete`.
3. N-0108 remeasure is recorded and Warren accepted the times (seq 2981). The node is `complete`.
4. N-0119: `program.py verify` still lists it. `node.stage` to `implement` refused `RETROACTIVE_COMPLETE`. Baseline `BLN-N0119` is seq 2986–2987. No further event on that node.
5. Promote still waiting: do not push or merge to `main` until Warren explicitly says to promote. Leave `20261127_0067` and margins until Warren asks.

Still deferred until Warren asks: BACKLOG-279 (discovery live activation and reader gaps), BACKLOG-282 (worktree rescue/prune), BACKLOG-283 (appearance settings), BACKLOG-271 (AI-assisted import). Store-location confirmation stays unauthorised (BACKLOG-267).

## Boundaries / blockers

- No main push/promotion. OpenFreeMap is this tenant's setting only, not a product default. No store-location confirmation is authorized.
- Codex session registration was absent on22November. Future protected DB work requires installed operator mechanism; never fabricate state/self-grant/borrow a session/use missing hooks as permission. Do not set ALLOW_TESTS_ON_DEV_DB casually. Cloud guard denial is a stop condition.
- No hook/policy/.claude/CLAUDE.md edits; engineering-rules.mdc missing and not invented. Preserve existing failed artifacts and the two-attempt stop rule. Agent quotas may be exhausted; all outstanding scope is durable outside chat.

## Opus R-04 / R-05 (2026-11-24)

- **R-04:** the planner price read now selects `vat_basis`. `planner_sellthrough.srp_from_price`: incl-VAT price is the SRP; ex-VAT is grossed up by the tenant VAT rate; unknown basis gives `price_vat_basis_unknown`; no rate gives `vat_rate_not_configured`. The planner draft (`promo_plan_builder`) and aged-stock Promote (`stock_actions._srp_for_line`) use `srp`, not the raw price. Live price rows: 2,804 ex_vat, 59 inc_vat, so ex-VAT SRPs were understated by the VAT factor before this.
- **R-05:** `commercial_tenant_profile.configured_vat_rate_pct` returns only the tenant's own `vat_rate_pct` (None when unset). It is used for case-line `vat_rate` (case create refuses with `vat_rate_not_configured`) and the SOH check divisor (incl-VAT costs are withheld with the flag `vat_rate_not_configured`). Settings -> tenant profile has a VAT rate field that is empty until set. The store-map gazetteer is `data/<tenant.country code>_populated_places.csv`; with no country or no file the proposal is manual `no_gazetteer_for_country`. Live has tenant.country ZA, so the store map is unchanged.
- **Still built in elsewhere (not in R-05 scope):** `DEFAULT_VAT_RATE_PCT = 0.15` behind `vat_rate_pct()` (sell-through overview and others) and `support_bias` 0.15 fallback.

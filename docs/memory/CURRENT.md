# CURRENT state

**Last updated:** 2026-12-21 (six-site confirm/setup live run).
**Branch:** `feat/cpor-import-centre-20261211`. Confirm HEAD with `git rev-parse`. Latest committed unit: unlinked-listing setup reason `877d6d79`, pushed. API pid 32012 and worker wrapper pid 39332 were restarted through the supervisor. Worker log pin `sha=877d6d79`. `/health` 200. Web pid 39440.
**Database:** `current_database=cip`, alembic `20261218_0071` (head). Setup and price-check writes went through the app after `current_database()` was printed. `adapter_key` was not hand-set. `restore_listing_site_readers.py` was not run.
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

## In progress / not proven

- Opus VERIFY is unavailable until 23 Dec 15:00 SAST (weekly limit). Units after `d132d50f`, and pair-setup `09ca4312` which last returned PASS WITH FINDINGS, are VERIFY-debt (BACKLOG-336). Promotion to `main` stays gated.
- Incredible pair record still holds stale `links_need_confirm` text. Discover uses configured health and shows Configured / None.
- Takealot listing 53 was not re-fetched after 00:27:49 SAST. The live page still shows R 19,999 and In stock.

## Next

1. After 23 Dec 15:00 SAST, run Opus VERIFY on the VERIFY-debt units in BACKLOG-336.
2. Amazon: a person links each of the 51 listings to a product, then Set up reader.
3. Computer Mania: after the pause ends, Set up reader. Do not fetch during the pause.
4. Game and Makro: Set up reader only after the site serves product pages without a human check or a robots-blocked hop.

## Blockers requiring Warren

- No migration is pending.
- Do not promote to `main` until VERIFY-debt is cleared and Warren says promote.
- Game human check and Makro `/blocked` stay unread. CIP will not complete a bot check or fetch a robots-disallowed path.
- Amazon linking is the stored next action. Asking the retailer for a feed versus linking by hand is a commercial choice if that becomes the remaining path.

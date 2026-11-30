# 30 Nov 2026 run report

Trunk is `feat/integrate-20261103`. Nothing was pushed to `main`. Migration 0067 was not applied. Profit margins were not touched. Node work is not part of this chat.

## What you can test now

The live site is the checkout `a985f3aa`, build `ZbLRwknU5c3swqYwwNNdK`. Sign in on the machine and open:

- http://localhost:3000/dashboards/targets — the target builder. Account scope uses My accounts for this sign-in. Comparison is chosen on the tile. Dates fill from the saved business calendar when that day is covered. The preview figure is the actual to the reporting day. The signed-in check account has no assigned accounts, so the page says it is showing the wider book.
- http://localhost:3000/brief and http://localhost:3000/dashboard — same dashboard screen. Headings appeared in about 0.6 seconds on the live check.
- http://localhost:3000/listing-capture?tab=discovery — Discover & link, six sections in order.
- http://localhost:3000/supply — opening it from the dashboard still asked the server for the supply overview. The background load had already asked once, and the page asked again.

Background loading: a poll that already has data, or has already failed, no longer holds the other pages back. The first load of a poll still does.

## What you need to decide

1. Period start and end stay editable when the business calendar is not set. A review asked to lock those fields and the save button. The page shows a notice instead, and it does not invent a period. Saving a typed period is allowed.
2. The preview uses the same tile as the dashboard, not the mock-up's ring, left-hand steps, or sample sentences.
3. The note under a measure is the catalog's model name. The mock-up's three sample explanations were not copied.
4. A per-week figure uses the same unit text as the saved tile. The box beside the number shows the catalog's own unit words, which can be longer.
5. Chart series colours, the map drawing, and the white sheet behind an email were left. They are not page background, card, or text colours.
6. Migration 0067 and profit margins stay untouched until you ask.

## Earlier merges today

Review text for these five was not in this chat and was not re-opened. Git parents and files below are VERIFIED. Review verdicts are not claimed.

- `6902dd3c` parents `abdf9a1b` + `e870808c`. "merge: drop product-search hits with no shop evidence." `apps/api/app/services/listing_capture/web_discovery/scoring.py`, `apps/api/tests/test_web_discovery_scoring.py`. A product-search hit is dropped when the checked page has no shop evidence. VERIFIED files.
- `691d1801` parents `6902dd3c` + `3b5d64ae`. "merge: keep old discovery tabs scrolled to their section." `DiscoverLinkLens.tsx` and its test. VERIFIED files.
- `548bc42a` parents `691d1801` + `7fccfb95`. "merge: theme computed pass into integrate." Login page and test, design-lab Directory, Domain overview, Plan templates and Promotion planner surfaces, Admin overview, Lineup plan action bar, Planning overview, promotions Plan templates, Capability directory, Capability status, Command palette, Supply overview, Capability ledger. VERIFIED files.
- `3d282f3f` parents `548bc42a` + `8d2e562c`. "merge: mock-up supporting text and tile surface." Page header, map hover, planner KPI card, customer timeline, store map and prototype, proposed pins, On the water, domain header, headline figure, `cipTheme.ts` and its test, `packages/ui/src/theme.ts`. VERIFIED files.
- `ce69e1d8` parents `3d282f3f` + `01620bb8`. "merge: one evidence scan for the dashboard pipeline tile." `lineup_po_reconciliation.py`, `plan_vs_executed.py`, and the four reconciliation tests. One materialised read supplies shipped totals, resolved customers, purchase orders and the first ship date. VERIFIED files. The sentence about the open-order remainder is the commit message, ASSERTED as the author's description.

## Step 0

VERIFIED at the start of this chat, then the trunk moved. Primary was `feat/integrate-20261103`. After step 1 it was `e16932b8`. It is now `a985f3aa`. Live database read returned `cip`. Measure email and password were set (values not recorded). Ports 3000 and 8001 were not stopped. Listeners on 3010–3016 were spare Next processes from this checkout, not worktrees, and were left running. That port list was not taken again after the deploy.

## Step 1 — warm-up

Branch `fix/nav-warmup-ignore-polls-20261130`. Commit `bb19d3e3`. Merge `e16932b8` into trunk, pushed. Files: `navWarmupScheduler.ts`, `navWarmupScheduler.test.ts`, `useNavQueryWarmup.ts`, `useNavQueryWarmup.test.ts`. A settled or failed background poll no longer pauses warm-up. The first load still does. A function interval counts as a poll without calling it. Pause clears the queue. One complete event per generation.

Tests: vitest 2 files, 15 passed. VERIFIED in the test output. The later deploy build includes these files and passed. VERIFIED.

Review: Claude Opus, ready to commit, one low finding and four nits. VERIFIED verdict. Handling before the commit: the comment now says later fetches are ignored too; a real QueryObserver test reads the interval the library copied onto the query; a second pause clears the queue; a prefetch that finishes while paused does not start queued work; the idle reason uses a helper. VERIFIED by the committed tests and comments.

Numbers from today's terminal files. Paint time, then how many API calls fired, then how many were already warm. VERIFIED from the terminal JSON.

- Before, `928644`: inventory 507 ms, 8 fired, 7 warm; supply 322, 4, 3; promotions 809, 12, 4; listing-capture 875, 12, 5; admin/imports 5966, 8, 5; settings 2367, 7, 4.
- First after, `928661`, worse: inventory 2254, 6, 5; supply 12625, 4, 3; promotions 824, 12, 4; listing-capture 3214, 12, 5; admin/imports 9530, 6, 3; settings 1188, 9, 6.
- Longer settle, `928662`: supply 437 ms, 7 fired, 6 warm.
- `928669`: supply 360, 9, 8; settings 728, 12, 7.
- `928670`: inventory 837, 8, 6; promotions 953, 12, 5; listing-capture 1166, 12, 5; admin/imports 3067, 8, 5.
- Public host supply, `928648`: 555 ms, 4 fired, 3 already warm. That file has no warm-up event count.
- Theme collect `928634` only says 224 rows were written. No colour numbers in that file.
- Theme after `928642`: dark page `rgb(20, 22, 26)`, title 27px weight 650 `rgba(245, 247, 250, 0.96)`, card `rgb(34, 38, 46)` radius 12 shadow `rgba(0, 0, 0, 0.25) 0 8px 28px`. Light page `rgb(243, 245, 247)`, title `rgba(16, 22, 30, 0.94)`, card white, shadow `rgba(20, 35, 50, 0.08) 0 4px 20px`. Listing-capture's sampled paper was a green wash. Promotions paper had no shadow. Inventory paper was null.
- `738376` wrote 256 rows and the sampled routes answered 200. No colour deltas in the lines read.
- `738388` starts with a 30 second timeout on a Dashboard heading, then per-route colours. Dark dashboard and brief match the card and the secondary text. Some captions and crumbs are the accent instead.
- `928631` and `928630` are the earlier Discover scroll run, not this deploy. Section order was the six discover sections. "Discover & link 0". Theme label stayed "Switch to light theme" in that run.

## Step 2 — targets

Branch `feat/targets-gaps-20261130`. Commits `b4638695` and `193d6772`. Merge `b49dcd45`, pushed. No migration. No new model.

The page now has sections Choose what to measure, Set a target and period, and Check the tile. Account scope calls the existing My accounts switch (`X-Cip-My-Accounts`, `/auth/me` `my_accounts`). Assigned is disabled when none are assigned. Comparison is stored on the tile as `display.kpi.mode`. The dashboard comparison is used only when the tile has no mode. Dates prefill only when a business calendar is saved and the preview says the reporting day is covered. Otherwise the fields stay empty and a notice is shown on this page only. The actual and the sparkline stop at the reporting day. The comparison stays the whole previous period or previous year. A saved KPI tile with a target period uses the same bound. Other widgets do not. Open dashboard goes to `/brief`.

Tests on `cip_test`, `ALLOW_TESTS_ON_DEV_DB` unset, `current_database()` printed `cip_test`. VERIFIED. `test_business_calendar.py` plus the default profile snapshot test: 12 passed. Web vitest: 6 files, 43 passed, including dates, tenant period, target draft, target progress, the widget card and the widget body. VERIFIED.

Reviews, all VERIFIED from their terminal text:

- Opus, not ready. The saved tile now stores the sparkline. The preview uses the tile's number format. Comparison text stays in the footer. Open dashboard goes to `/brief`. A shared "calendar not set" flag was not added to the profile, because that flag would show on every page. The comparison was not shortened to elapsed days, because the control says "same length".
- Claude Opus second pass did not run. Weekly limit, resets 2 Dec 15:00 Africa/Johannesburg. Exit 1.
- Codex, not ready, four findings. All four were implemented: actual and sparkline bound to the reporting day; placeholder figures are not shown as ready; a custom calendar that does not cover the day does not prefill and shows a notice; a refusal shows its reason.
- Codex, not ready, three findings. A missing reporting day now returns no window. Saved tiles use the same bound and say when the day is missing or the period has not started. The request to disable the date fields and the save button was not adopted. See decision 1.
- Codex confirmation, not ready, eight findings. Fixed: the reporting day is used even when the calendar is unset; a saved tile shows loading, the error, or a plain unavailable line instead of a blank card; an at-most target shows target divided by actual (40 against a limit of 50 is 125%); a decimal target can be submitted with Enter; the model name shows once a measure is chosen. Not adopted: rebuilding the mock ring and the prototype layout (decisions 2 and 3); copying the mock's measure essays (decision 3); changing the figure unit away from the saved tile (decision 4).

Correct to differ from the mock: the app shell, the theme toggle, the real catalog instead of three sample measures, a real save, ISO dates, and the live tile. Blocked: none. Nothing needed a migration.

## Step 3 — remaining page colours

Branch `fix/page-colours-20261130`. Commit `71868998`. Merge `a985f3aa`, pushed. `PlanWorkspace.tsx` editable wash uses the primary colour at low strength. `StewardEntityTabsBar.tsx` hairline uses the divider. `exportPng.ts` uses the frame's muted colour instead of `#888`.

Left in place: the eight chart series colours (the theme has one accent and three semantic colours); map land, panel, gradients and basemap stroke; map tooltip shadows (they are not the panel shadow); the email iframe background, because mail is authored for a white sheet. Design-lab was out of scope. VERIFIED by the diff and the review.

Codex: ready to commit, no blockers. VERIFIED. The small unit tests for the export and the steward tabs were run before that review. This closing pass did not re-run them. ASSERTED.

## Step 4 — backup and deploy

Backup as role `cip` against database `cip`. `pg_dump -Fc --enable-row-security` with `PGOPTIONS=-c cip.product_lines=*`. `pg_restore --list` exited 0. Size 3381013490 bytes. Table-of-contents entries 2026. VERIFIED. Path and URL are not recorded.

Deploy `scripts/cip-deploy.ps1 -Execute` from the primary checkout. Tracked tree was clean. Pull was already up to date. Lockfile unchanged. Build passed. BUILD_ID `kIF7P8KGc65lis50EOqeF` to `ZbLRwknU5c3swqYwwNNdK`. API, worker and web healthy. `/health/ready` 200. Worker heartbeat age 1.8 seconds and the diagnostic ping replied. `/login` 200 at 17:11:52 and 17:12:52, launch counts unchanged. Result OK. SHA `a985f3aa`. VERIFIED from the deploy record. No rollback.

Live checks, signed in, read-only, Playwright, viewports 1280x800 and 390x844, dark and light. Credentials were not written. VERIFIED:

- Discover & link section order on all four: run, queue, links, other, sites, coverage. Tabs include Monitored listings with no count, and Feed proposals 0. The review line that belongs on Monitored listings was not on the Discover page.
- `/brief` heading in 599 ms. `/dashboard` heading in 539 ms.
- `/dashboard`, `/brief` and `/dashboards/targets`, all four viewport and theme combinations: page background, card, title and secondary text matched the mock-up (dark `#14161a` / `#22262e` / `rgba(245,247,250,.96)` / `rgba(186,198,210,.82)`; light `#f3f5f7` / white / `rgba(16,22,30,.94)` / `rgba(40,54,68,.82)`).
- Targets heading "What does good look like?". Sections Choose what to measure, Set a target and period, Check the tile, Your tile. Scope "All permitted accounts" and the no-assigned-accounts note. Compare "Previous period, same length". Preview "Your target" and "Enter a title." No tenant-config notice on this account.
- From `/brief` to `/supply`: the supply overview had been requested once before the click and was requested once again after it. The Supply heading was up in 280 ms. The data was not already warm. Warm-up had started again after the dashboard polls settled, and it had not logged complete before the navigation.

## Step 5

This file is docs commit `ccf7f590`. The changelog pin is `43d16287`. Both are docs only, so the running build stays `a985f3aa` / `ZbLRwknU5c3swqYwwNNdK`. Closure handshake was not run: this turn received no new closure refusal. An older retry debt was left as it was. No guard logs were opened.

## Git status

Tracked product tree is the deploy `a985f3aa`. Docs commits are `ccf7f590` and `43d16287`, plus this correction. Untracked leftovers were left alone: `.agents/`, `.eif/upgrade-history/`, `.eif/upgrade-work/`, `REVIEW.md`, `REVIEW2.md`, `apps/api/.env.bak-20261117`, `apps/api/20`, and the spare `.next-*` directories under `apps/web`.

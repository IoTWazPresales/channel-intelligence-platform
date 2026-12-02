# Handoff: design and Discovery parity (2 Dec 2026)

Branch `fix/design-discovery-parity-20261202`, based on `main` at `33cfa939`. Nothing here is committed, pushed or merged
unless `docs/memory/CURRENT.md` says otherwise. Migration head stays `20261127_0067`. No margins or controlled-cost write.
Read `docs/memory/CURRENT.md` for the live state; this note is the work done on this branch.

Warren's rule for the Discovery fix: **no hardcoding.** Nothing in the code names a customer, a retailer or a domain.
Customer names appear only as test inputs. Warren tests Discovery himself after the fix.

## 1. Price matrix (Monitored listings)

Problem: every populated spec was added as a column before the customer prices, with no way to hide or reorder them.

- `PriceMatrixLens.tsx`, new `usePriceMatrixColumns.ts`: the matrix uses the shared fact-column picker. Product, sales model,
  SRP and the selected customers are shown by default; specs are optional. Columns can be shown, hidden and reordered, and the
  arrangement is saved per viewer.
- `ListingCustomerScopePicker.tsx` now takes the scope from the matrix, so the picker and the displayed query cannot differ.
- `gridFind.tsx`: saved views take an optional `viewerScope`, so views are isolated by tenant and viewer. Browser storage failure
  no longer throws.
- Verified: market-listings tests pass; in a browser (fixture data) specs hidden by default, hiding Product and a customer and
  showing a spec worked, and survived a reload. **Not tested:** drag-to-reorder.

## 2. Visual parity with `docs/design/dashboard-v2/index.html` and `targets-builder.html`

- `HeadlineFigure.tsx`: two opt-in presentations, `tile` (dashboard) and `target` (builder). Standard callers are unchanged.
  `tile`: 3px tone bar, 33px value with unit, trend at the top right, status beside delta, progress rail. `target`: title and
  period, value beside an attainment ring, full-width trend. Colours come from the theme; every figure comes from props.
- `V2WidgetBody.tsx` and `TargetBuilder.tsx` use them; the status label is now separate from the target line.
- `TargetBuilder.tsx` and new `targetFieldSx.ts`: form in a bordered panel, boxed section numbers, static labels above 39px
  fields with an 8px radius. Scoped to this form; the theme's 34px controls elsewhere are unchanged.
- `CapabilityRail.tsx`: rail is 172px (was 244px). Group headings wrap instead of widening the rail. The tests that pinned 244px
  were updated (`CapabilityRail.test.ts`, `FundingChrome.test.ts`).
- `charts.tsx` (trend chart only): 3px lines, 1.5px dashed target line, solid gridlines.
- Verified in a browser (fixture API data) in dark and light on `/dashboards/targets`, and the rail with real headings.

**Not done:** gradient fill and hollow value-labelled points on the trend chart; a real dashboard page's chart panels were not
compared with `index.html`; the builder value shows "24 860 units" with the unit inside the number (the reference puts the unit
below); the builder trend has no month labels (the data carries none); font family (reference Segoe UI, app Inter) is a global
choice left to Warren.

## 3. Discovery (customer identification and monitoring)

Audit result: one canonical path (`/discovery/previews` -> preview/candidate/scoring -> `/previews/{id}/apply`). The defects
were in scoring and fetch classification, before anything is saved.

- `scoring.py`
  - A home page with no price or Product markup no longer drops a site that has an identity signal. Shop evidence now only
    separates other sellers from sites with no identity (`explain`).
  - New weaker identity signal `name_match.leading`: the domain, or a home-page name segment, equals the leading whole words
    of a multi-word customer name. It sends the site to the review queue only and never auto-saves. Whole words only, no
    substring or similarity score. Reason shown: "The domain name is the start of this customer's name".
- `polite.py`, `candidates.py`: a robots refusal after a redirect is classed `robots_after_redirect` and reads "The site
  redirected the check to <host><path>, which its robots.txt disallows. The home page itself was not refused." Nothing is
  fetched at the disallowed URL.
- Tests: scoring (4 new), candidates (1 new), robots (2 updated). 221 pure tests pass; 86 DB-backed discovery tests pass on
  `cip_test`.
- Evidence check: the observed Incredible Connection evidence (`incredible.co.za`, HTTP 200, no price) now scores
  `steward_queue`; an unrelated seller found only by product search is still `other_seller`.

**Not established:**
- Whether Makro can be monitored. History shows no Makro-specific reader; only the failure reason is now accurate.
- Live results for Incredible Connection, HiFi, Computer Mania, Makro, Evetech and Takealot. Finding a site and monitoring its
  products are separate checks; Warren runs them.
- The customer-name search still takes only the first 3 result hosts (`HOSTS_PER_QUERY`); left alone.

## Gates run

- Web: dashboards, shell, workbench-ui, market-listings, reports test folders pass (515 and 287 tests in two runs). `tsc --noEmit`
  shows no errors in the touched files. Full web suite and lint not run.
- API: see section 3. Tests ran only on `cip_test`; the guard refusing `cip` was respected.
- Two dashboard integration tests timed out in a large combined run and passed alone (slow-load timeouts, not this change).

## Files

Changed: `apps/api/app/services/listing_capture/web_discovery/{candidates,polite,scoring}.py`, three
`apps/api/tests/test_web_discovery_*.py`, `apps/web/src/features/{dashboards,market-listings,promotions-funding,shell,workbench-ui}/...`
(see `git diff --stat`). New: `usePriceMatrixColumns.ts`, `targetFieldSx.ts`. Verification scripts (untracked, not product):
`.tmp/parity-20261202/` (`matrix_browser.py`, `targets_browser.py`, screenshots).

# Unit A — planner / CPOR cases crash

- **Status:** Fixed on `fix/planner-crash-20261129`. Not deployed. Live checkout not edited by this unit.
- **Branch:** `fix/planner-crash-20261129` from `fe89ec39`
- **Worktree:** `.worktrees/fix-planner-crash-20261129`

## FACT before the fix

Signed in with the 26 Nov credential file (values not written down).

- `http://127.0.0.1:3000/promotions` and `http://127.0.0.1:3000/commercial-planner/cpor-cases` showed "Application error: a client-side exception has occurred".
- Page error: `TypeError: Cannot read properties of null (reading 'toUpperCase')`.
- `GET /api/v1/cpor/settlement/book` was HTTP 200. `currency_code` was null, `currency_not_configured` was true, `book_total` was present. No HTTP 400 was on those navigations.
- `/promotions/timeline` and `/commercial-planner` did not crash. They do not mount the funding strip that formats the book.
- Public URL, same sign-in, same two routes: the same `toUpperCase` throw and the same Application error page. This is not a Worker-only fault.

## Root cause

`FundingChrome` formats `book_total` with `settlement.currency_code`. Optional chaining does not turn a null code into a missing argument, so the old `currency = 'ZAR'` default did not apply. `format.ts` then called `toUpperCase` on null. Both crashing routes mount that strip. There was no `app/error.tsx`, so Next replaced the screen with the white error page.

## What landed

- Compact and local money render the number with no symbol when the currency is missing. ZAR and USD still use R and $ when that code is actually passed.
- One shared notice, `TenantConfigNotice`, names the missing setting and links to `/settings`. The shell mounts `ObservedTenantConfigNotice` for the current page's queries and for mutations that still have a screen watching them. Sell-through, on-the-water, the business-calendar preview, the new-plan dialog and the add-line dialog use the same component where a raw code used to stand in for the view.
- `(app)/error.tsx` and `app/error.tsx` render `RouteError`: a contained message and Try again, or the settings notice when the thrown message is a `*_not_configured` code. The white Application error text is not used.

## Review

Codex `exec` read-only, four passes on the diff plus this unit's rules.

- Pass 1: a mutation failure only toasted the sentence, with no Settings link. Fixed: the shell notice includes an on-screen mutation.
- Pass 2: seeding every cached mutation as watched could show an old failure on another page. The seed was removed.
- Pass 3: a remount could miss `observerRemoved` and keep a stale count. The watch now stays on the QueryClient. A test unmounts the screen and asserts the notice is gone.
- Pass 4 repeated one flag: sell-through returns only the notice when filters fail. Judged not a defect. `StockChrome` (title "Stock & Sell-through" and the lenses) stays around that body. The filters request is what the controls need, and it is the request that failed. The previous code already replaced that body with an error alert. The shell notice stays. Not changed again.

## Gates

- Vitest, 13 files, 123 tests, all passed. The notice file was re-run after the last edit (9 tests). The other files were not edited after their pass.
- `tsc --noEmit` in the worktree web app: exit 0.
- Production build of the worktree web app, then Playwright on `http://127.0.0.1:3010` at 1280x800, signed in, dark and light.
  - Dark body `rgb(20, 22, 26)`, paper `rgb(34, 38, 46)`. Light body `rgb(243, 245, 247)`, paper `rgb(255, 255, 255)`.
  - `/promotions`: no Application error, h1 "Promotion planner" 27px weight 650, six planner cards, notice "Currency is not set. Profit reservation margins are not set. Reporting timezone is not set. Open Settings".
  - `/commercial-planner/cpor-cases`: no Application error, h1 "Promotions & Funding", notice "Currency is not set. Open Settings".
  - `/promotions/timeline` and `/commercial-planner` did not crash.
- The route boundary text is covered by `RouteError.test.tsx`. No production page was forced to throw.

## Constants kept

- `R` and `$` in `fmtCompact` (no space) and `formatLocalMoney` (`R ` / `$ `), only when the ISO code ZAR or USD is passed. Existing display of a known code.
- `en-ZA` grouping for compact amounts under 1000 and for `fmtInt`. Existing grouping, not a tenant currency.
- `formatUsdMoney` `$` and the booked-rate sentence that says ZAR. The figure is a USD basis. Unit B checks whether currency and timezone actually depend on each other.
- Notice sentences for the four `*_not_configured` codes the API already returns, and the existing `/settings` route.
- Chart axis "Outstanding (R)" / "Outstanding (US$)" only when the book currency is ZAR or USD.

## Constants removed

- Default `ZAR` on `fmtCompact`, `fmtMoney`, `formatLocalMoney`, `buildFxMoneyDisplay`, the case book, the plan workspace, the settlement desk and the settlement confirm dialog.
- Default `USD` on a payment-evidence amount, and the fallback sentence that assumed a ZAR book.
- `vat_rate: 0.15` on a new plan line. The server uses the tenant rate or returns `vat_rate_not_configured`.

## Left for unit B (not this crash)

- `COMMON_SKU_COST_ISO_CODES` in `skuEconomicsCurrencyUi.ts`
- `CurrentLineupSection` initial currency `ZAR`
- VAT form initials `0.15` and help text that uses `0.15` as an example

## Schema

None. Migration 0067 was not applied. No live settings were saved.

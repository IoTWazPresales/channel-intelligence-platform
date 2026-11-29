# Unit D — theme, the rest

Branch: `fix/theme-rest-20261129`
Base: `fac4d1f3` (integrate before this unit). The review of unit C is `4094ffe2` and does not touch these files.

## What changed

Shared theme and shared components only.

- `panelTitle` and `subtitle2`: 13px / 650 / -0.15px / line-height 1.45 (mock-up panel heading).
- `pageSubtitle`: 12px. `DomainHeader` descriptions use it.
- Buttons: 13px, weight 400, min-height 34, radius 10. Primary stays weight 700.
- Small chips: 11px / 500 / normal letter-spacing, height 22, radius 7.
- Dashboard card titles use `panelTitle`.
- `HeadlineFigure` number: weight 650, letter-spacing -1.2px, line-height 1, lead size 33, unit is caption (11px). The tile uses the theme shadow. Fluid `fitBox` sizing is unchanged.

## Constants kept

| Constant | Reason |
|---|---|
| `panelTitle` / `subtitle2` 0.8125rem, 650, -0.15px, line-height 1.45 | Mock-up panel heading. Product type, not a tenant setting. |
| `pageSubtitle` 0.75rem | Mock-up page subtitle. Product type, not a tenant setting. |
| Button 13px / 400, primary 700, min-height 34, radius 10 | Mock-up buttons. Radius is the existing control token. |
| Chip 11px / 500, radius 7, height 22 | Mock-up badge. |
| Headline number 650, -1.2px, lead 33, unit caption | Mock-up KPI number and unit. |
| `fitBox` clamp(22px, 22cqh, 64px) | Fluid widget figures stay fluid. |
| Inter | Product font. The mock-up uses Segoe because it has no webfont. |
| Rail 244px | Accepted earlier. The mock-up sidebar is 172px and was not adopted. |
| `PLAN` sizes were not added | No new tenant fallback. |

## Classification

MIGRATE, fixed in the theme: panel title size and tracking, page subtitle, button size and weight, default chip, KPI number weight and tracking, KPI tile shadow, dashboard card titles.

CORRECT, left as they were: h1 27px/650/-1px, body 13px, colours, paper radius 12, theme shadow on content papers, field min-height 34 and radius 10, primary weight 700, Inter, rail width, fluid KPI size, flat action cards.

BLOCKED, page-owned, not edited: login gradient; cards that set their own `boxShadow: none`; `/admin/po-management` and `/admin/mappings` section weight 600; `/lineup/cases` contained button weight 600; listing and historical-import chips that still compute at 10.5px/600. Dialogs and drawers were not opened. AG Grid text stays the shared 13px; the grid root was not in the first paint.

## Tests

`cipTheme.test.ts`, `Panel.test.tsx`, `DomainHeader.test.tsx`, `HeadlineFigure.test.tsx`: 4 files, 17 tests, passed. The panel-title expectation moved from 0.875rem to 0.8125rem because that is the mock-up contract.

## Review

Codex `exec` read-only sandbox, approval never, model gpt-6.1-sol, isolated to the diff, the unit text and the rules. Verdict: NO NEW FINDINGS.

## Visual gate

FACT. Before: live `:3000` at the deployed checkout, 1280×800, signed in, dark and light. After: worktree `next dev` on `:3012` (not a production build), signed in on `:3000` so the session cookie was sent, same viewport, dark and light. 54 top-level routes. Dark and light computed the same type on every route that returned both. h1 stayed 27px/650. Where a panel title was on the page it was 13px/650 except the two blocked weights above. Page subtitle 12px/400. Text buttons 13px/400. Primary buttons 13px/700, min-height 34, radius 10. Fields min-height 34, radius 10.

`/reports`, `/inventory/hand-entered` and `/forecasts` aborted once during the dark pass. A second load of each returned 200 with an h1 at 27px.

No standalone KPI glyph at 24px or larger was in the first paint of `/brief`. The number style is the shared `HeadlineFigure` change; widget figures that use `fitBox` stay fluid.

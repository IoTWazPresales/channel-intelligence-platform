# Unit E — targets

Branch: `feat/targets-20261129`

## What was already there

No `/targets` route and no Targets menu entry. Chart builder is `/dashboards`. A personal target is already `definition_v2.display.target` on a KPI widget (`value`, `direction`, `risk_margin`, `period`). Comparison is `display.kpi.compare` plus the dashboard's `filters_json.compare`. No new table.

## What this unit adds

`/dashboards/targets` and a "Set a target" link on Chart builder. The page follows the target-builder mock-up: title, measure, direction, target, period, comparison, at-risk margin, a preview, and "Add tile to my Dashboard".

The measure list is the v2 catalog. The tile is created with the existing `createWidgetV2` on the person's home dashboard (`dashboard.home`, otherwise the first dashboard they can see). The preview does not invent an actual figure. Saving is disabled until the title, measure, finite target and date range are valid. No dashboard, or no catalog, shows an explanation and does not crash.

## Not stored, on purpose

- "My assigned accounts" is not a field on the target. The tile uses the dashboard the person already has, which is already limited to accounts they can see.
- Previous-period versus previous-year is the dashboard comparison, not a per-tile field. The form can turn on that existing comparison. It does not write a second mode.
- The mock's sample actual (24,860) is not used.

## Constants

| Constant | Reason |
|---|---|
| At-risk choices 10%, 5%, 0 | The mock-up's three bands. Saved as the existing `risk_margin` amount, percent of the target. Not a tenant setting. |
| First band 10% | The mock-up's first option. Nothing is saved until the person submits. |
| KPI visual, layout 6×8 | The existing new-widget placement on a dashboard. |

## Tests

`targetDraft.test.ts`: 1 file, 3 tests, passed. The web typecheck reports one existing error in `DiscoveryPreview.tsx` (`cancelled` is not on the run status union). It is not in this unit.

## Review

Codex `exec` read-only sandbox, approval never, model gpt-6.1-sol. First review: a failed catalog or dashboard request, and a catalog with no measures, were not explained. Those notices were added. Re-review: NO NEW FINDINGS.

## Visual gate

FACT. Worktree `next dev` on `:3013`, 1280×800, signed in through `:3000`. Dark: h1 "What does good look like?" at 27px/650, the form labels (tile title, measure, good result, target value, period start and end, comparison, at-risk margin), the save button and the preview. The page was not submitted. A submit would write a widget to the live dashboard.

Light was not held on screen. `GET /api/v1/auth/me` from this worktree returned 401 and the shell left for login. The page uses the shared theme, which unit D measured in both modes.

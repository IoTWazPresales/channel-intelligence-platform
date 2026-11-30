# N-0099 second look

30 Nov 2026. Branch `feat/integrate-20261103`. Tip `4eaff659178fdb581c2db2300bc872e951d90db0`, already the same commit as `origin/feat/integrate-20261103` after `git pull --no-rebase`. This look read the tree and the programme log. It changed no ledger row and no node status. It did not query or write the `cip` database, did not apply migration `20261127_0067`, and did not edit the profit definition.

N-0099 itself stays `proposed`. This file is the second look. It is not a ledger close.

Counts: **10 accept, 6 send-back** (16 items).

## Held items

**Profit margins.** The profit definition is still DAP per unit minus PM controlled cost per unit, minus support on a CPOR line (`apps/api/app/services/profit_definition.py`, `compute_profit`; `apps/api/app/services/cpor/case_margin.py` says the case line is not written). None of `e16932b8`, `b49dcd45`, `a985f3aa`, `a4bffb4a`, `85e7db86`, or `4eaff659` change those files. `b49dcd45` does write `display.target.risk_margin` on a KPI tile (`apps/web/src/features/dashboards/targetDraft.ts`). That field is the at-risk band as a percent of the target, not the profit definition. `a985f3aa` changes the editable-cell wash in `PlanWorkspace.tsx` to the theme primary colour. It does not change margin math.

**Migration 0067.** `apps/api/alembic/versions/20261127_0067_drop_implied_tenant_defaults.py` drops column defaults that would otherwise fill a VAT rate, `customer_margin_pct`, `distributor_margin_pct`, and a currency. Its header says stored rows are not changed and that applying it on `cip` needs the table owner and Warren's approval. That file is not in the commits reviewed here. This look did not apply it.

**Writes to `cip`.** This look did none. The six commits above add no migration and no database script. Older ledger claims that a previous run wrote `cip` are named under the node they belong to. They were not repeated.

## Nodes

### N-0102 — accept

Still `proposed` in `.eif/program/PROGRAM.yaml`. The last ledger patch is seq 2922 (13 Nov 2026), which widened the title to the generic pipeline and did not complete the node. Confirm is still one row. `ListingLinksLens.tsx` posts `/api/v1/listing-capture/link-queue/${id}` for that row's Confirm button. `post_link_queue` in `apps/api/app/api/v1/endpoints/listing_capture.py` locks and decides that one queue id. The older seed path does the same: `confirm_suggested_proposals` in `apps/api/app/services/listing_capture/registry.py` calls `confirm_proposal` once per seed. Left open on purpose.

### N-0103 — accept

Still `proposed`, and it depends on N-0102. There is no ledger status change off `proposed`. The coverage section is on the Discover page (`ListingCoverageLens.tsx`, `DiscoverLinkLens.tsx`), so the node is not empty. The acceptance line that Confirm selected takes corroborated rows in one action is not what the screen does. The link queue confirms one row at a time, as N-0102. Left open on purpose.

### N-0119 — send-back

Voyage columns and `port_condition` are in `apps/api/alembic/versions/20261101_0049_on_the_water.py`. The read is `GET` on-the-water in `apps/api/app/api/v1/endpoints/shipping_water.py`, with the cohort logic in `apps/api/app/services/shipping/on_the_water.py`. Seq 2963 (`a4bffb4a`, run `RECONCILE_20261130`) is `node.retroactive_complete` with `independence_unrecoverable` true. The note says this recording run is not the implementer and that Warren's acceptance is met by the reconcile instruction. The charter on the node still says acceptance is Warren's and that this record does not grant it. The 2 Nov review (`.eif/audit/REVIEW_20261102/FINDINGS.md`) matched on-the-water figures and also left defects (history join without a tenant, badge text, map overlap). This look did not re-read `cip` and does not treat that instruction as a fresh acceptance.

### N-0108 — send-back

`729ac02c` is on this tip. `apps/api/app/services/woc_observation_read.py` keeps one cover row with a limit-1 lateral (`_latest_from`) instead of sorting the whole tape. That part of the close note is true. Seq 2957 then marks the node complete. The acceptance text still requires a row-for-row comparison on `cip` and both reads under 1.5 seconds, and the complete note says this reconcile did not re-measure. The same commit's `20261104_0057_inbound_lineage_lookup.py` is the inbound lineage helper, not a cover index. Its header and the commit message say it was applied on `cip_test` only, not on `cip`.

### N-0074 — send-back

`f26e96f3` is on this tip. `scripts/cip-supervisor.ps1` starts `cloudflared tunnel run token-file` only when the local token file exists, and it keeps the quick tunnel when that file is absent. The token path is under the operator's local app data, not in the repo. Seq 2960 closes the node and says this reconcile did not measure public `/login`. The node's own deferred block is still Warren's D-0054 (ledger seq 1530, 7 Oct 2026): stay on the quick tunnel, no named tunnel. No later decision on N-0074 supersedes D-0054. The generated node is both `complete` and still deferred on D-0054.

### N-0095 — accept

Still `in_progress` at stage `verify`. A confirmed merge seals the loser's name as approved aliases and does not overwrite a third customer's alias (`apps/api/app/services/customer_merge_alias_seal.py`, `seal_loser_display_name_aliases`). Resolvers follow `merged_into_customer_id` through `follow_customer_merge_redirect_sync` in `apps/api/app/services/merge_redirect.py`. Callers include DSI (`distributor_sales_inventory.py`), sell-through (`customer_sell_through.py`, `resolve_customer_id_for_job`), shipment (`shipment_resolved_entities.py`), and lineup (`lineup_customer_token_stamp.py`). The stage note's "112 seal aliases on `cip`" is a historical write by `RUN-20261015-N0095-IMPL`. This look did not run that backfill and did not query `cip`. The node stays open, which matches operator acceptance still pending. The recorded pass was the same session as the build.

### N-0110 — accept

Still `in_progress` at stage `verify`. `apps/api/app/services/channel_intelligence/customer_stock_gap.py` stores expected on-hand beside the report and sets gap to this report's on-hand minus that expected figure. Neither number is rewritten. In transit and on order stay out of on-hand. The stage note still says on-hand combining for summed repeats awaits Warren, so the node should stay open. Historical `cip` writes, not repeated here: migration `20261015_0038` is recorded as applied on `cip` (node `migration_safety`, run `RUN-20261014-N0110-REPAIR`), and the repair-2 stage note records unit changes on `cip` for customers 15, 20, 57, and 18. The verification pass was the same session as the repair.

### N-0114 — send-back

Still `in_progress` at stage `verify`. Behavioral verification is `blocked`, evidence `.eif/audit/REVIEW_20261102/FINDINGS.md`, which says the node cannot close. The stage note still quotes the 23 Oct pass (`RUN-20261023-N0114-VER`) as if that pass stood. Two of the 2 Nov misses are no longer the code on this tip: dual axis over categories now passes `categoryAxis` and saved top N into `TrendChart` (`V2WidgetBody.tsx`, and `chartsBatch3.test.tsx` expects wrapped ticks and Sort), and widget CSV uses the raw cell (`csvCellValue` in `apps/web/src/features/dashboards/builder/table.ts`) rather than the display-name recasing. This look did not render signed-in charts in light and dark at both widths, and it did not re-check every caller for an axis title. Neither the 23 Oct pass nor the 2 Nov block is a current verdict.

### N-0080 — accept

Still `in_progress` at stage `verify`. Margin is DAP minus PM controlled cost, and landed cost is returned beside it and not subtracted (`profit_definition.py`, `HEADLINE_COST_BASIS = "pm_controlled_cost"`). `case_margin.py` is a read. A missing customer rebate or distributor margin is passed as 0 and flagged (`no_customer_rebate_term`, `no_distributor_margin_term`), which matches the stage note. The module docstring that says missing inputs are never filled with zero is the sentence that does not match those two `or 0.0` arguments. Rendered quality on the node is still pending. This look did not save a margin and did not write `cip`. The recorded pass was the same session as the build.

### N-0082 — send-back

The link behaviour in the stage note is still in the code. `customer_approval.py` stores `token_hash=hash_session_token(raw)` and puts only the raw token in the mail. The public payload is the `PUBLIC_KEYS` tuple. The stage note still says there is no rate limit on the public route. That sentence is stale. `case_approval.py` calls `_limit_public` on the public GET and POST, and `_limit_public` refuses with 429 through `case_approval_throttle` before the link is looked up (`apps/api/app/core/case_approval_throttle.py`, marked N-0100). The node is still `in_progress` at `verify`, which is right while operator acceptance is pending, but the recorded limitation is not the tree at this tip.

## Commits

### e16932b8 — accept

Merge of `bb19d3e3` onto `ce69e1d8`. The diff against the first parent is only `navWarmupScheduler.ts`, `useNavQueryWarmup.ts`, and their tests. `countsTowardWarmupPause` in `useNavQueryWarmup.ts` ignores a background poll that already has data or has already failed, and the comment says the first fetch of that poll still pauses. No profit-definition file, no `0067`, no database script.

### b49dcd45 — accept

Merge of `193d6772` onto `e16932b8`. No migration. `TargetBuilder.tsx` uses the existing My accounts switch, disables Assigned when `assigned_count` is 0, and shows a notice when the business calendar was not saved or the preview says the day is not covered (`tenantPeriod.ts`, `calendarWasSaved`). The tile stores the comparison as `display.kpi.mode` (`targetDraft.ts`). `commercial_tenant_profile.profile_snapshot` adds `reporting_today`. The `risk_margin` field on that tile is the KPI band described above, not a profit-margin write. No write to `cip` in this commit.

### a985f3aa — accept

Merge of `71868998` onto `b49dcd45`. Three files. `PlanWorkspace.tsx` paints the editable wash with the theme primary colour at low strength. `StewardEntityTabsBar.tsx` uses the divider colour for the hairline. `exportPng.ts` uses the frame's muted colour instead of `#888`. No profit math, no `0067`, no database script.

### a4bffb4a — send-back

Ledger and generated programme views only (`.eif/program/PROGRAM_LOG.ndjson`, `PROGRAM.yaml`, the generated views, and run logs). No product file, no `0067`, no profit-definition edit, and no `cip` script. Seq 2957, 2960, and 2963 are `node.retroactive_complete` for N-0108, N-0074, and N-0119, run `RECONCILE_20261130`, each with `independence_unrecoverable` true, because that run was not an independent review. This look sends those three completes back. The same commit also re-issues N-0120 to N-0124. Those five nodes were not given their own verdict here.

### 85e7db86 — accept

`prefetchNavWarmupQuery` in `apps/web/src/features/shell/prefetch/navWarmupRegistry.ts` keeps a `QueryObserver` subscribed until `prefetchQuery` settles, so a route change does not abort `GET /api/v1/supply/overview`. `supplyQueryOptions.ts` uses that same query key. `navWarmupRegistry.test.ts` drops a page observer mid-flight and expects one fetch, then the cached overview. `docs/memory/CURRENT.md` in this commit says the change is not deployed. The live build named in the run report is still `a985f3aa`. No profit file, no `0067`, no database script.

### 4eaff659 — accept

Docs only. Parent is `85e7db86`. The `CONTEXT.md` changelog line for the supply warm-up now names that commit and changes nothing else. It does not claim a deploy, a migration, or a margin write.

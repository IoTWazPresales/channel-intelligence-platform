# Steward Engine — Decisions Log

**Append-only.** Never rewrite or delete entries; supersede with a new dated entry
that references the old one. CONSULT **must** read this file before scoping any
steward/import unit. A proposal that contradicts a locked decision without citing
and superseding it is a defective prompt — bounce it.

Companion docs: `docs/STEWARD_EXPERIENCE_CONTRACT.md` (what done means),
this file (why it's built the way it is).

---

## D-001 · 2026-07-23 · Composition over capability flags
**Locked.** Domain-specific behavior is layered onto the engine core by
composition (a consumer-owned hook/slot wrapping the core), never by a
`capabilities` flag or branch inside the engine body.
**Origin:** DSI geo (region/channel catalogs, unresolved-geo, `refreshPlanEffective`,
`planGlobalSuspicious`, `partner_tier`) was baked into `useStewardResolutionPlan`.
Lifted into DSI composition in Unit B.
**Rejected:** `capabilities: { geo: boolean }` branching in core.

## D-002 · 2026-07-23 · Never fossilize a capability gap as an engine mode
**Locked.** When a consumer lacks a capability the engine requires, the consumer
keeps its local implementation and the gap is waived + scheduled. The engine does
**not** gain a mode to accommodate it.
**Origin:** Shipment bulk has no preview step (S8, PREVIEW-ABSENT, discovery-quoted).
**Rejected:** `bulkStrategy: 'direct' | 'preview'` on the bulk engine — would have
made "bulk writes with no preview" a permanently supported option for every future
importer and made S8 unenforceable.
**Test to apply:** is the divergence *domain variance* (consumer legitimately has no
such concept) or a *capability gap* (consumer should have it and doesn't)? Variance
→ compose. Gap → hold local, waive, schedule.

## D-003 · 2026-07-23 · Single canonical signature on core entry points
**Locked.** `applyResolutionPlan.mutate(candidateIds: number[])` — one shape.
Consumers adapt at their wrapper (`buildApplyBody`, section call sites).
**Rejected:** core accepting both `number[]` and `{ candidateIds, overrides }`.
Dual-shape entry points are where divergent behavior breeds.

## D-004 · 2026-07-23 · Ready predicate is core-minimal, gates compose
**Locked.** Core ready filter = `ready === true`. DSI's `duplicate_review_required`
gate composes on top as `dsiPlanRowIsReady`.
**Evidence required before this was allowed:** shipment plan services emit no
`duplicate_review_required` (zero hits in `shipment_resolution_plan.py`) — so this is
D-002 *variance*, not a shipment safety gap. **Any future consumer-specific gate must
prove the same** before composing it away.

## D-005 · 2026-07-23 · Apply-all has two valid placements (unresolved)
**Provisional.** DSI renders apply-all in the section workspace toolbar; shipment
renders it in the plan toolbar via optional `onApplyAllReady`. Both preserved in
Unit B for zero behavior change.
**Open:** normalize in Unit D. Unit C must pick one deliberately for CPOR and record
the choice here — do not coin-flip.

## D-006 · 2026-07-23 · Prefixed *modules* prohibited; API vocabulary is not
**Locked.** No importer-prefixed files (`Dsi*`, `Shipment*`, `Cpor*`) in
`features/import-steward/`. Importer code lives in its route folder.
**Clarified (C1):** `entity_type` string literals like `shipment_distributor` and
DSI corroboration markers are **API contract vocabulary**, not prefixed modules —
they may appear in shared code. Grep the module/export surface, not the substring.
**Tracked debt:** remaining `Dsi*` domain modules in `features/import-steward/`
(geo, product export, candidates page, cache updates, display helpers);
`inboundEvidence*` hardcoding shipment entity types. Sweep = Unit F.

## D-007 · 2026-07-23 · Baseline harness rules
**Locked.**
- Before/after must run an **identical, explicitly listed file set**. Different
  selections are not a no-regression proof (Unit B report claimed 19+93 → 84;
  rejected at VERIFY; re-run locked 17 files → 113 passed / 6 skipped both sides).
- `tsc` is compared as a **full error list before vs after**, not "clean on
  touchpaths." Unit A's only real defect was a tsc-only type-export error that all
  190 vitest tests passed over.
- Known pre-existing failures are recorded and excluded by name — never used as
  cover for a new one.

## D-008 · 2026-07-23 · Genericity requires a second consumer
**Locked.** An extraction with one consumer proves *relocation*, not genericity.
Unit A passed VERIFY with a DSI-shaped core because nothing could reveal it. Any
future "we made X generic" claim is graded PARTIAL until a second consumer binds it.

## D-009 · 2026-07-23 · Process scales with blast radius
**Locked.** Units touching working code (bind/migrate/refactor) get the full
discovery gate + dual baselines. Units on surfaces with no established behavior
(e.g. CST steward, currently a bare grid) get a light prompt: discovery →
implement, contract rows as done-state, no design-confirmation gate.
**Not negotiable regardless of weight:** contract-row scoping, waiver lines in
Warren's words, VERIFY against contract rows.

## D-010 · 2026-07-23 · Units are not deferrable; sessions are
**Locked.** Completion of an agreed unit is non-negotiable — no dropping contract
rows to make a unit smaller under schedule pressure (attempted and rejected for
Unit B2). **Session** boundaries between units are pure re-context tax and should be
collapsed: chain units inside one Cursor session, each keeping its own discovery,
baseline, commit, and CURRENT update.

## D-011 · 2026-07-26 · Provisional display_names via getBulkBodyExtras
**Locked.** Per-candidate provisional customer `display_names` are supplied by the
consumer through optional `getBulkBodyExtras(action)` merged into `buildBulkBody()` —
not an engine mode or shipment-specific branch inside `useStewardBulkSteward`.
Shipment keeps `bulkProvNamesById` local and gates ready state via optional
`validateBulkForm`. DSI unchanged (shared geo/tier fields remain in the hook body).

## D-012 · 2026-07-26 · Shipment waives plan-level global-suspicious toolbar
**Locked (variance).** Shipment resolution plan apply bypasses
`confirm_for_suspicious_distributor_token` at plan level; there is no plan payload
field for global suspicious confirm. Do **not** render the DSI global-suspicious
checkbox on shipment plan toolbar — single-row create retains its own confirm.
Shipment toolbar options menu: **Update plan after edits** only (effective refresh).

## D-013 · 2026-07-27 · CPOR gets a real resolution plan; plan-apply ≠ case-apply
**Locked.** CPOR historical builds the S9 resolution-plan engine (compute-async →
preview → apply-all-ready → apply-async) by mirroring shipment — **no S9 waiver**.
Plan apply is a **new, separately-named** operation:
`imports.cpor_historical_resolution_plan_compute` /
`imports.cpor_historical_resolution_plan_apply`. Distinct from
`imports.cpor_historical_apply` (whole *cases* → production). Plan-apply is
**per-token → its own suggested target** (never bulk single-target map — that stays
"Map selected to…"). Ledger kind `"steward"`; own slot
`SLOT_CPOR_RESOLUTION_PLAN` / `cpor_resolution_plan_task` — **never `SLOT_MAIN`**
(owned by validate/case-apply).
**Rejected:** reusing case-apply for plan apply; sharing SLOT_MAIN.

## D-014 · 2026-07-27 · Persisted reversible token surrogate is S14/S9/S12 identity
**Locked.** Table `import_cpor_historical_token_surrogate`
(`id BIGSERIAL PK`, `UNIQUE (import_job_id, entity, token)`, FK CASCADE). Get-or-create
on candidate list; that `id` is the row key, plan `candidate_ids`, and page key.
**Rejected:** client `cporTokenRowId` string-hash; teaching the engine string keys
(D-002/D-003); `min(staging_line_id)` (cross-entity collision).

## D-015 · 2026-07-27 · CPOR renders apply-all in the plan toolbar
**Locked (resolves D-005 for CPOR).** CPOR uses `StewardResolutionPlanToolbar`
`onApplyAllReady` — same placement as shipment. DSI workspace-toolbar placement
unchanged until Unit D normalizes globally.

## D-016 · 2026-07-27 · Apply-all normalizes to the plan toolbar (resolves D-005)
**Locked.** Canonical placement for apply-all-ready is `StewardResolutionPlanToolbar`
`onApplyAllReady` (shipment/CPOR placement; D-015). DSI converges: wire
`onApplyAllReady`/`applyAll*` into its existing shared-toolbar mount and remove the
workspace-toolbar apply-all button; **"Apply selected ready" stays in the workspace
toolbar**. Supersedes the "two valid placements" clause of D-005. Opportunistically
retire deprecated `DsiResolutionPlanToolbar` by inlining its call site.
**Origin:** Unit D CONSULT READY 2026-07-27.

## D-017 · 2026-07-27 · S6/S7 drawer UI is shared by extraction, not per-consumer
**Locked.** `StewardEvidenceSummary` (S6: samples, affected rows, units, value, +
neutral `extras` ReactNode slot) and `StewardSuggestionCards` (S7: 1..N ranked cards
`{label, band, score, reason, targetId, onMap}` + override-search slot) live in
`features/import-steward/` with **no importer prefix and no importer-typed imports**
(D-006). Consumers pass neutral data + callbacks. Second consumer proves genericity
(D-008): evidence summary = shipment + CPOR; cards = CPOR + shipment.
**Origin:** Unit D CONSULT READY 2026-07-27.

## D-018 · 2026-07-27 · Unit E is CST import resolution (not /admin/cst-steward ops)
**Locked.** Unit E brings **customer_sell_through** import token steward
(`cst_product_token` / `cst_location_token` on `ImportEntityMappingCandidate`) onto
the shared engine on Import Centre. `/admin/cst-steward` (key accounts, report
slots, article aliases) is **outside** the import-steward contract (ops/master
config — not per-job token→dim resolution). Article-alias curation is out of Unit E.
**E1 (this pass):** suggestion enrich + resolve/ignore + steward UI. **E2 (shipped 2026-07-27):**
resolution-plan compute/apply-async + own steward slot (D-019, mirror D-013).
**Origin:** Unit E CONSULT NEED_HUMAN + Warren no-Opus execute authorization 2026-07-27.

## D-019 · 2026-07-27 · CST gets a real resolution plan; own steward slot
**Locked (mirror D-013).** CST import steward (`customer_sell_through`) uses
`SLOT_CST_RESOLUTION_PLAN` (never SLOT_MAIN) for resolution-plan compute/apply-async.
Ready rule: open status, exactly one suggestion with score ≥ 0.90; collisions not ready.
Plan apply maps per-candidate → its own suggested target via `resolve_cst_candidate_sync`.
**Origin:** Unit E2 BACKLOG-074 TRIGGER (Warren prioritized, VERIFY waived) 2026-07-27.

## D-020 · 2026-07-28 · Audit branch content, never branch labels
**Locked.** Before proposing a merge, cherry-pick, or kill on any branch, diff its
actual content against `main`. Branch names describe intent at creation time and
age badly — work named in a branch may already have shipped by another route.
**Origin:** `feat/ops-master-grid-shell-parity` was assessed as unshipped
`MasterDataGridShell` work. In fact the shell shipped for masters
(`admin/customers`, `admin/products`, `admin/distributors`) in BACKLOG-061 Theme B
(U-G2 → U-B2 → U-B3b), PR #7, merged 2026-07-10. The branch only extends the shell
to *ops lists*. Warren caught the error; the recommendation had been built from the
branch name plus a discovery line that was read past.
**Applies to:** any branch-hygiene pass, and to the base-integrity check in
`scripts/verify-gate`.
**Note:** Renumbered from colliding D-013 (2026-07-28) → D-020 so 2026-07-27
D-013–D-019 (CPOR/CST) stay authoritative under their original IDs.

## D-021 · 2026-07-28 · Kill `feat/ops-master-grid-shell-parity`
**Locked.** Delete the branch (local + remote) rather than reconcile it.
**Reasoning:** Tip was `d789ad9` (~36 ahead / ~66 behind `main` at kill time); base
`618448c`. `main` advanced through Unit F (path moves), shipping commercial KPI
rebuild, and steward A–F — conflict cost exceeds recoverable value.
**Diff findings (content audit, not labels — D-020):**
- **Extract (non-trivial):** `customer_merge_alias_seal`; CST article-alias batch
  confirm/reject (`bf2afd4`); customer merge companions
  (`customer_merge_redirect.py`, `customer_related_master_groups.py`, RelatedName UI,
  repair/backfill scripts) — merge-engine adjacent, clone-proven E2E required.
- **Extract (mechanical / fold-in):** Ops-list `MasterDataGridShell` parity (CPOR
  cases, PM gaps, shipment evidence, PVE); ops-list pagination chrome; shared
  helpers `useDebouncedUrlQuery` + `skipLimitSearchParams`. Fold into whichever
  phase touches those pages — **do not schedule standalone**.
- **Do not extract / do not resurrect:** Channel-ops KPI cards (Waves 1–3) and
  `shippingUtcDates.ts` (+ tests) — **superseded by `main`'s commercial KPI
  rebuild**. Re-applying ops-master shipping/ops KPI chrome would overwrite newer
  correct contracts.
**BACKLOG targets:** 079–081, 083–085 (plus 082 from D-022 stash extract).
**Rejected:** merging. **Do not take:** `fix/web-grid-community-stabilization`
(forces community AG Grid; conflicts with Enterprise pattern).
**Note:** Renumbered from colliding D-014 (2026-07-28) → D-021.

## D-022 · 2026-07-28 · Header vocabulary is template config, never code constants
**Locked.** Accepted spellings for a canonical import field, and the never-auto-map
denylist, are **per-template configuration**. No tenant or vendor header string is a
literal in Python.
**Verified in tree 2026-08-15:** `distributor_inventory` `expected_columns._policy` in
`template_definitions.py`; `build_initial_dsi_field_mapping` overlays confirmed memory
last; `apply_exact_raw_customer_header_overrides` delegates to template exact targets and
skips `protected_headers`. No ASUS / `Dealer Name` string literals in
`dsi_mapping_workflow.py`. Residual generic substring heuristics (`dealer`+`group`,
`customer`+`name`) remain as fallback after policy — that is not a re-open of BACKLOG-082.
The paragraphs below describe the debt **at decision time**; they are not current work.
**Debt being retired:** `dsi_mapping_workflow.py` hardcodes `"dealer name group"`,
`"customer name"`, `"dealer_name_group"` in `_looks_like_dealer_name_group_column`,
`_looks_like_raw_source_customer_name_column`, and
`apply_exact_raw_customer_header_overrides`. Adding ASUS's `Dealer Name` plus a
`Dealer Code` / `Dealer Name 1` denylist on top would compound it.
**Rejected:** landing stash `park-dsi-asus-dealer-name-automap` as written. Its
domain knowledge (ASUS header spellings, denylist names) is extracted into the
template seed; the implementation is dropped.
**Precedence fix, same unit:** confirmed steward memory > template alias > heuristic.
`apply_exact_raw_customer_header_overrides` currently forces its mapping
*"regardless of learned memory"* — a heuristic overriding a confirmed human decision,
which is backwards.
**Safety note:** the denylist is the high-value half. A mis-mapped identity column
sets the wrong customer resolution identity, and per the docstring on
`dsi_customer_alias_normalized_token`, an alias stored under one token while the
resolver looks up another leaves rows `customer_unresolved` permanently while the
candidate reads `resolved`. Silent and persistent.
**Note:** Renumbered from colliding D-015 (2026-07-28) → D-022.

## D-023 · 2026-08-01 · One concept, one owning surface
**Locked.** Every metric, filter and lifecycle state has exactly one owning surface
(`docs/COMMERCIAL_SEMANTICS.md`). Other surfaces read or link; they never re-implement.
**Origin:** ROADMAP v3 stated POD completeness was "A1 core scope". A1 is the
Plan-vs-Executed screen, so POD-completeness tiles and a `landing` scorecard block
were built onto Plan-vs-Executed — duplicating Shipping, which already owns
shipped/pipeline/landed/POD ageing. Warren caught it; the PvE wiring was reverted.
**Root cause:** the roadmap named the metric but never named the owner. "Matters to
phase X" collapsed into "renders on phase X's screen."
**Rule:** a metric mattering to a phase means that phase may *consume* it. Ownership
is declared separately and explicitly.

## D-024 · 2026-08-01 · AMBER halts at design for new commercial semantics
**Locked.** New metrics, lifecycle states, or tiles/filters on user-facing surfaces
halt **before any code** — reporting concept, owning surface, pre-build
existence-audit output, and justification if proposing a new home. Data-load sign-off
and first-use-of-a-new-file-family remain post-build halts.
**Reasoning:** a post-build halt cannot catch building the wrong thing correctly. The
POD work passed its unit tests and rendered fine; it was simply on the wrong screen.
**Companion gate:** pre-build existence audit (grep `apps/web/src` +
`apps/api/app/services`) is mandatory and its output is printed in the unit report.

## D-025 · 2026-08-01 · Metrics live in COMMERCIAL_SEMANTICS or are not built
**Locked.** Metric definitions (formula, grain, source facts, owning surface) are
authoritative in `docs/COMMERCIAL_SEMANTICS.md`. If a metric is absent from that file, agents
do **not** invent or ship it. WoC grain is **distributor × product only** — matching
customer-grain velocity to distributor-grain stock is a **correctness error**, not a
preference. Cost per incremental unit is **DO NOT BUILD** until a validated baseline model
exists (BACKLOG-089). “Deal-stock landing” is renamed **over-plan intake** (overship vs plan,
not POD). Execution process (zones, dual-agent) lives in `docs/AUTONOMOUS_BUILD_CHARTER.md`
v1.2; former `WORKFLOW_DUAL_AGENT.md` is a stub.
**Origin:** governing-doc sprawl + contradictory ownership/taxonomy/roadmap claims after the
PvE POD misfire.

## D-026 · 2026-08-01 · DB writes follow autonomy zones (not a blanket ban)
**Locked.** The charter’s **Autonomy zones** are the single rule for `cip` writes.
**Supersedes** the dual-agent standing line “no cip writes without Warren” (blanket).
**Rationale:** Import loads and steward resolution applies are **idempotent / reversible by
deleting the job** — they run unattended under GREEN/AMBER as already stated in zones.
**Still require clone-proof + halt:** customer/distributor merges, supersessions, destructive
bulk applies (physically irreversible pointer rewrites). **Still require Warren’s explicit
approval:** Alembic migrations against `cip`, and any schema change (STOP and report).
**Do not** reintroduce a second contradicting blanket ban in skills or overlays.

## D-027 · 2026-08-01 · CPOR claim rate is non-computable (no distinct owed amount)
**Locked.** Do not ship a “claim rate” KPI alongside delivery rate. Settlement / claim evidence
captures **units**, then recomputes `ttl_result = support_unit × result_qty` with approval
`support_unit` — no independent **owed** amount. Former A2-03 lives in
`COMMERCIAL_SEMANTICS` **non-computable register**. **TRIGGER:** settlement stores **owed** ≠
computed support. **Not “paid”:** paid would require reconciling distributor payments
(Ken / admin) — separate from claim rate / settlement owed. **Currency for A2:** USD aggregate;
ZAR display summed per-case FX (never one period rate on a USD total).
**Correction 2026-08-01:** wording was briefly “paid”; Warren clarified owed vs paid.

## D-028 · 2026-08-03 · 1H commercial parse: month-derived split only (no uniform_half)
**Locked.** When a commercial lineup 1H workbook **has** month phasing columns, Q1/Q2
case quantities are derived from real monthly values (fiscal Q1 = months 1–3, Q2 = 4–6;
`month_split_json` written in historical shape `{header: float}`). When a 1H workbook
has **no** month columns, the parse **refuses** the split, surfaces
`half_year_split_requires_month_columns` via job `warnings` + `staged_metadata.attention_reasons`
/ `needs_attention` (existing mechanism), and does **not** fabricate quantities.
**`allocation=uniform_half` / `allocate_uniform_half` are retired from the commercial
parse path** (`lineup_case_parser`); `apply_half_year_allocation_to_row_dict` remains
hardened (safe coerce, no bare `float` on promo labels) but is unreachable from parse.
**Origin:** STATE_AUDIT §6 Q2–Q4; Warren settled decision 2026-08-03.
**Rejected:** falling back to ceil/floor(Qty/2) when months are absent.

## D-029 · 2026-08-03 · period_signal_conflict is a steward call (do not hand-set)
**Locked.** When layered period inference surfaces `period_signal_conflict` (folder /
title_band / filename quarters disagree), the proposal stays `needs_attention`. Agents
must **not** hand-set `period_label` / `inferred_period_start` to “fix” the corpus.
**Proven example:** `f3:NB:NB:unknown` — folder `NB/2025/Q4` → 2025 Q4, filename → 2025 Q4,
title band `2025 Q3 NEW PLAN` → 2025 Q3; conflict is by design (`resolve_layered_period`).
**Warren decides** which signal wins (folder/filename Q4 vs stale title Q3) before apply.
**Rejected:** silently preferring folder tier over title when quarters conflict.

## D-030 · 2026-08-03 · Lineup file numeric prefix = revision preference
**Locked.** PMs file newer quarter lineups alongside older ones with an incremented
leading numeric prefix (`1. X.xlsx`, `2. X.xlsx`). After stripping the leading `N. `
prefix, when two competing cases share an **identical base name**, the **same period**,
and the **same customer** (on the competing PO proposal), the **higher prefix wins**.
The lower-prefix case is **soft-superseded** via existing fields
(`commercial_status='superseded'`, `superseded_by_case_id=<winner>`). Active filters
(`active_lineup_case_filters`) exclude losers from planned_units and auto-link.
**Does not apply** when base names differ — those remain genuine steward conflicts.
**Does not touch** survivors 7/9/90 without explicit Warren override (version rule may
match but survivor hard-constraint wins).
**Origin:** Warren settled decision 2026-08-03 clearing the 211 auto-link queue.
**Rejected:** inventing a new supersession table/status; hard-delete of loser cases.

## D-031 · 2026-08-04 · D-030 may supersede po_issued; PO links MUST carry (blocker)
**Locked intent (Warren 2026-08-04):** D-030 applies to `po_issued` cases. Explicit
authorisation: case **122** (`2. ACZA Q2 2026 Consumer Lineup - Sales.xlsx`) supersedes
case **9** (`1. …` same base, NB 2026 Q2). Case 9 is exempt from survivor protection for
that supersession only; cases **7** and **90** remain fully protected.
**PO-link carry is mandatory:** on supersession, `commercial_lineup_case_po` rows belonging
to the loser must be preserved on the winner — not dropped, orphaned, or left only on the
superseded case (active consumers use `active_lineup_case_filters` and would lose the links).
**Engine gap (STOP):** bulk/apply supersession today only sets
`superseded_by_case_id` + `commercial_status='superseded'`
(`lineup_bulk_backfill_apply.py` ~377–382). It does **not** carry, move, or copy
`commercial_lineup_case_po` rows. No dedicated carry service exists. Unit stopped before
applying 9→122. **Do not** hand-write link rows to simulate carry.
**f3 path exists** (manual tier): `resolve_layered_period(..., manual_period_label=...)`
via steward period override; session 752 still has `f3:NB:NB:unknown` /
`period_signal_conflict` — applicable once carry + apply resume.
**Origin:** Warren D1/D2 2026-08-04; Cursor discovery STOP A2.
**Rejected:** superseding po_issued without carry; inventing ad-hoc SQL inserts as “carry”.

## D-032 · 2026-08-04 · PO-link carry on supersession is COPY (not move)
**Locked.** Soft-supersession of a lineup case **copies** `commercial_lineup_case_po`
rows from loser → winner via `soft_supersede_lineup_case` /
`carry_case_po_links_on_supersession` (`lineup_case_supersession.py`).
- Loser rows are **preserved** (historical record) — never deleted, moved, or
  repointed.
- Idempotent on unique `(case_id, purchase_order_id)`; skip-existing when the
  winner already holds a PO.
- All-or-nothing with the status change in the same DB transaction (caller commits).
- Insert path reuses `insert_case_po_link_if_missing` (same semantics as
  `link_case_to_existing_po`). Provenance on winner `notes`:
  `supersession_carry:from_case=<loser_id>` (existing Text column — no schema change).
- Wired into bulk backfill existing-case supersede
  (`lineup_bulk_backfill_apply.py`). New superseded shells (born empty) need no carry.
**Proven:** clone `cip_po_carry_smoke` C2–C6; cip 9→122 carried 28/28 (set-diff empty);
NB 2026 Q2 planned 68881→46830. Cases 7/90 untouched.
**Origin:** BACKLOG-118; Warren W1 2026-08-04; closes D-031 engine gap.
**Rejected:** move/repoint loser links; hand-written SQL inserts; provenance column migration.

## D-033 · 2026-08-05 · Contested PO requires shipment evidence that fails to explain claims
**Locked.** Multiple BUs may legitimately share one PO (domain truth). Competition /
contested classification consults ``fact_inbound_shipment`` + ``dim_product.product_line``
(never ``business_unit`` / CONSUMER).
- **not_contested** ``po_multi_bu_shared``: shipment shows ≥2 BUs and each claiming case
  overlaps shipped products in its own BU.
- **contested** ``po_competes_same_bu_same_period`` / ``po_competes_cross_period``.
- **indeterminate** ``po_compete_indeterminate_no_shipment``: stays visible; never
  silently cleared; never hard-blocks.
- FLAG ≠ BLOCK: ``competition.blocks_apply`` is always false; apply/link ignores it.
- Shared function: ``classify_po_competition`` / ``classify_proposals_competition``
  in ``lineup_po_competition.py``; wired into ``po_auto_link_proposals`` (preload only —
  no per-row queries in the classify loop).
**Live on cip after 9→122:** multi-case norms 35 → contested **13** / multi_bu_shared **22**
/ indeterminate **0**. Match key unchanged. No acceptances in the detector unit.
**Origin:** BACKLOG-119; Warren 2026-08-05.
**Rejected:** BU from ``business_unit``; treating multi-BU share as conflict; gating apply
on contested; trusting stale warren-queue JSON.

## D-034 · 2026-08-05 · Slice identity comes from the apply parser (never cross-parser align)
**Locked.** Bulk-backfill BU split emits each slice's `source_row_number` list from
`_parse_file_to_row_dicts` / parser #2 rows (the parser apply re-runs), by running BU
resolution over *those* rows. `parse_historical_workbook` (parser #1) remains the source
for sheet selection / period / title-band / schema, but **never** for per-row slice
identity. Cross-parser `row_match_key` alignment (`map_slice_rows_to_source_row_numbers`)
is retired from the identity path — keeping a tolerant/fuzzy match mode is prohibited
(D-002). Unclassifiable rows → `needs_attention` with `slice_row_unclassified_bu`, never
a silent mis-slice. Workbook sheets whose content is a subset of a sibling sheet
(e.g. `Sheet1` ⊆ `NR`) are **excluded** (`sheet_content_subset_ignored`) so apply does
not double-count — Warren Unit3 2026-08-05.
**Proven:** NR 2026 Q3 Gaming workbook — open-channel customer nulling made aligner fail
(49 unmatched); D-034 preview `f0:NR:NR:2026 Q3` ready **120** / NB **6** / Sheet1
excluded; clone `cip_unit3_smoke` + cip case **146** = **120** lines; case **130**
(Sheet1, 14 lines) soft-superseded → 146; protected 7/90/122/145 unchanged.
**Origin:** BACKLOG-108; PROGRAM-A Unit 3 CONSULT 2026-08-05; Warren answers (bar=~120,
ignore Sheet1).
**Rejected:** loosening `row_match_key` / `strict=False`; unifying both parsers in this
unit; hand-inserting the 126 sheet rows; treating sheet-row count as case-line count.

**Correction 2026-08-05 (PROGRAM-A §0):** Evidence pack implication that sheet `NR` =
Amazon-only and `Sheet1` = Computer Mania-only was **incomplete**. Live cip case **146**
(`sheet=NR`) customer_token breakdown includes Computer Mania **14**, Amazon **5**,
Evetech **20**, IC **17**, null/open-channel **49**, plus others (120 total). Case **130**
(`sheet=Sheet1`, superseded→146) is Computer Mania **14** only — those rows are present
inside 146 (Sheet1 ⊆ NR content identity from Unit 3 discovery). Supersession retained.
**New lock (Warren §0/§5):** supersession requires **same period AND same customer**;
different customer is never a revision. Subset-sheet exclusion remains correct for
Sheet1⊆NR; do not supersede across distinct majority customers without that lock.

## D-035 · 2026-08-05 · Contested residual disposition is a live layer over D-033
**Locked.** Unit 4 contested-residual triage is a **live-computed disposition layer** on
top of the D-033 detector — never a persisted status/column/table. Detector reasons stay
factual; disposition routes resolution through existing rails only.
- **W1** ``po_competes_cross_period`` (non coverage-hole) → accept claiming links, keep
  quarters, annotate ``contested_cross_period:slip`` (A1-08 slip; no new metric; no supersede).
- **leave_live / coverage hole** (cross-period + diff-BU + diff-name) → **accept all**
  claiming links + annotate ``contested_leave_live:…`` (Q-012/C1 — not-a-conflict, not
  “leave unlinked”).
- **W2** same-period prefix revision → soft-supersede (D-030/D-032) only when same stripped
  base **and** same period **and SAME CUSTOMER** (hard). W2 beats protection with
  **individual print** only — never bulk. Cross-period never uses W2 (→ W1).
- **W3** same-BU same-period → product-level ``fact_inbound_shipment`` **within contested BU
  only** (C2). Unique in-BU explainer wins (confirm + print if protected). Loser =
  contested-pending (no supersede, no unlink). Tie → OPEN_QUESTIONS (no auto-pick /
  no invented max-overlap/recency ordering).
- **No schema**, no new metric, no detector reclassification.
**Proven (cip Unit 4):** contested 13→2 after W1+C1 (24 links); W2=0; W3 both residual POs
tied → Q-013/Q-014. Clone-first on ``cip_unit4_smoke``.
**Origin:** PROGRAM-A Unit 4; Q-012; Warren A1/A2/A3/C1/C2 2026-08-05.
**Rejected:** extending D-030 across periods; disposition column; auto-picking W3 ties;
reclassifying cross-period out of contested in the detector; bulk-through-protection.

## D-036 · 2026-08-05 · ResolutionWorklist presentation contract (extract before PO pilot)
**Locked.** Extract a presentation-only `ResolutionWorklist` under
`apps/web/src/features/steward-worklist/`, distinct from the import-job engine
(`useStewardResolutionPlan` / `importJobId`). Contract is designed against the
Phase-0 seam table of **nine** surveyed consumers: PoAutoLinkProposalsSection
(pilot in Unit 5b), CustomerPromoteDialog, CustomerBulkPromoteDialog,
DistributorPromoteDialog, DistributorBulkPromoteDialog, Distributor-merge
auto-link grid (**mandated 2nd consumer**), DSI receipt-ambiguous (stays on
import engine), Catalogue-gap worklist, Unit-4 disposition triage.
- **Identity** is opaque per consumer (`getItemKey`); PO will use composite
  `(case_id, purchase_order_id)` at apply time — no new table / Alembic.
- **Promote/merge verbs + target selection** are first-class contract seams
  (`requiresTarget`, `targets`, `ResolutionTargetSelection`, `renderTargetPicker`)
  even though PO never exercises them. Designing against PO alone is rejected.
- **Async apply** is a **contract slot** (`ResolutionAsyncApplyAdapter`) —
  unimplemented for PO.
- **S10 waiver (verbatim):** *Warren waived S10 2026-08-05: PoAutoLink apply is
  bounded, fast, per-item DB writes with no file parse. The async import-job
  substrate solves a problem this surface does not have, and building a parallel
  one risks repeating BACKLOG-101 lifecycle defects.* Non-waived conditions:
  per-item idempotent apply, per-item partial-success (S13), mid-batch failure
  resumable without redoing completed items, report p95 apply time + max batch
  size. Revisit: batch >500 or p95 >30s → BACKLOG.
- **Unit split:** 5a = extract contract + component + fixtures (no consumer
  migrated). 5b = migrate PoAutoLink onto the contract and grade S1–S14 (only
  S10 waived).
**Origin:** PROGRAM-A Unit 5 CONSULT; Warren answers 2026-08-05; BACKLOG-106.
**Rejected:** genericizing `useStewardResolutionPlan` off `importJobId`; skipping
componentization; building a parallel async task-slot for PO; designing the
contract against PO alone; bundling 5a+5b in one PR.

## D-037 · 2026-08-07 · Case↔PO unlink history is steward_audit (no soft-delete)
**Locked.** Steward unlink of active `commercial_lineup_case_po` is a **real DELETE**
of the join row. History lives in `steward_audit_event` (`action=lineup_case_po_unlink`,
`payload_json` includes case_id, purchase_order_id, po_number, reason,
`carried_under_d032`, before/after status + po counts) in the **same transaction**
as the DELETE. No soft-delete column / Alembic for this path.
- **W6-2:** refuse when case `commercial_status == 'superseded'` (preserves D-032
  trail on loser cases). Active winners remain unlinkable.
- **Status ladder:** only `po_pending` with zero remaining links → `draft_imported`;
  never downgrade `po_issued`+.
- **Unit 2:** protected cases need `allow_protected`; bulk never sets it.
**Origin:** PROGRAM-A Unit 6a / BACKLOG-109; Warren option A 2026-08-06.
**Rejected:** soft-delete column; clearing lineup `customer_id` as “unlink”;
case hard-delete; PoAutoLink one-off bypassing ResolutionWorklist.

## D-038 · 2026-08-07 · Distributor-named customer-column token = Open Channel + line.distributor_id
**Locked.** When a lineup `customer_token` **names a distributor** (exact `_norm_key`
match on `dim_distributor.name` / approved distributor alias, after optional structured
strip of prefixes `sadc - ` / `channel - ` / `channel ` or suffix ` distribution`),
the steward stamp dual-writes in **one transaction**:
1. **Global** approved `customer_source_token_alias` → **OPEN_CHANNEL** (`customer_id=1`;
   `source_definition_id=NULL`, `distributor_id=NULL` on the alias — the claim is about
   the **token name**, not a scoped distributor alias).
2. **`commercial_lineup_line.distributor_id`** = the matched distributor on every stamped
   line.
3. **`distributor_attribution_status` = `token_proposed`** (D-040) — FK is a proposal until
   shipment confirmation.

Token carries identity; **never** infer distributor from case alone when the token
already names one. Exact match only — no fuzzy, no substring, no auto-create of dims.
No-dim stems (`smd`, `superdisti`, `sadc homeless`) stay free-picker / park — not this rule
(ship-corroborated Accept is a separate steward action under D-040).

**Justification (E5/E6):** prior stamps of `sadc - compuspeed`→customer 107 and
`mitsumi distribution`→customer 18 treated distributor-parked tokens as retailers
because ship/product bleed and missing dual-write. Revoked + restamped under this rule
(Compuspeed 12 / Mitsumi 22 + OC).

**Origin:** PROGRAM-A Unit 6c / BACKLOG-112 close-out; Warren W1–W2 + STOP GATE strip lock;
semantics amended by D-040 (Unit 6f).
**Rejected:** scoped alias with `alias.distributor_id` as attribution; case-level
distributor inference replacing the token; fuzzy/substring match; auto-create dims.

## D-039 · 2026-08-07 · No global alias from a single pre-selected ship-derived candidate
**Locked.** Candidate provenance is first-class: each candidate carries `source`
(`alias`|`ship`) and ship rows include `purchase_order_id`, PO `distributor_id`,
`product_id`. A candidate that is **ship-only** (no supporting approved alias) must
**never** be pre-selected for stamp — steward must make an explicit choice (including
free named-customer pick where allowed). Stamp audit `payload_json` records
`candidates_presented`, `candidate_source`, `was_preselected`, and provenance.
W6 product isolation: drop products shared with another differently-resolved
`customer_token` on the same case before building ship candidates.
**Origin:** PROGRAM-A Unit 6c W5/W6/W7; E5/E6 false retailer stamps.
**Rejected:** auto-stamp from a lone ship candidate; minting global aliases without
provenance in audit.

## D-040 · 2026-08-08 · Distributor attribution is propose → confirm (amend D-038 semantics)
**Locked.** D-038 still dual-writes OPEN_CHANNEL + `commercial_lineup_line.distributor_id`
in one txn when the customer-column token exact-matches a distributor name/alias after
structured strip. That FK is the **working** attribution for planning/PO suggest — **not**
proven commercial truth until shipment evidence confirms it.

First-class column `distributor_attribution_status`:
- `token_proposed` — set by D-038 distributor-token stamp
- `steward_set` — free-pick Accept ship-corroborated, or conflict override
- `shipment_confirmed` — confirmer upgraded (sole resolved distributor + exact qty match)
- `conflict` — eligible ships exist and proposed dist is absent (FK **kept**; never auto-clear)

Phase-1 confirmer: product + case period (evidence date crad→schedule→ship_confirm) + exact
qty; W6 product isolation. Case-PO is not an oracle. No fuzzy/substring. No auto-create dims.
Drive Control rename of dim DCC is out of scope (shipping-shaped name aids match).
Phase-2 DAP unit_price confirm is **D-041** (BACKLOG-127) — not this decision's Phase-1.

Steward actions: Accept ship-corroborated (OC + dist + `steward_set`); soft-clear
distributor only (null FK + clear status; leave OC alias/customer); override conflict →
`steward_set`.

**Origin:** PROGRAM-A Unit 6f; Warren plan 2026-08-07/08; discovery 6d/6e.
**Rejected:** JSONB-only status patch; auto-clear on conflict; fuzzy token match;
margin/DAP confirmer this unit; treating Unit 6e DCC Q2 absence as auto-revoke.

## D-041 · 2026-08-08 · Phase-2 DAP unit_price confirmer (BACKLOG-127)
**Locked.** When Phase-1 exact-qty ships span multiple distributors, confirmer Phase-2
may confirm / conflict / offer using ship ``fact_inbound_shipment.unit_price`` as
DAP-evidence against lineup ``dap_evidence_local``.

Rules:
- Relative tolerance **2%**: `|unit_price − dap| / |dap| ≤ 0.02`
- Unique distributor within tolerance among exact-qty ships for that line product+qty
- Actions: `confirm_price` / `conflict_price` / `offer_accept_price` (FK never auto-cleared)
- No migration: reuse existing ``unit_price`` (OEM sell-in evidence ≈ DAP evidence)
- Never invent DAP from margin; never conflate DAP with PM bottom (`controlled_cost`)
  or landed cost

**Origin:** BACKLOG-127; Unit 6d/6e discovery; Warren 2026-08-08.
**Rejected:** inventing a new DAP column for v1; margin→distributor; treating case_po
absence as attribution revoke (see BACKLOG-128).

## D-042 · 2026-08-14 · Bucket A qty = A3 disti SOH; cost = current CST MAC (BACKLOG-094 / 15A)
**Locked.** On-hand qty for suggested MAC is A3 derived distributor SOH
(`derived_stock_by_dist_product` / `compute_derived_for_pair_sync`), not retailer CST
`reported_soh`. Cost is current CST `unit_mac` else `unit_cost` (`_tier1_cst`). Never
value on-hand at disti WAC / `Total Average Cost` or at sell-out `Amount`. Flag
`cross_grain_valuation` when disti qty is valued at customer CST MAC. Flag `no_soh_evidence`
/ `no_cst_mac` when empty. Retailer SOH remains a promo-window diagnostic — out of 15A.

**Origin:** Unit 15 CONSULT (Opus READY 2026-08-14); Warren Amount vs MAC relock.
**Rejected:** Disti WAC as default on-hand cost; mapping sell-out Amount onto cost;
retailer `reported_soh` as Bucket A qty.

## D-043 · 2026-08-14 · Bucket B = committed in-window PO-linked inbound unit_price
**Locked.** Cost blend Bucket B is PO-linked `fact_inbound_shipment.unit_price` whose
landing date `coalesce(pod_date, est_pod_date, erd_date)` falls in the promo window.
Flag `intake_is_oem_sell_in_evidence`. Buy-plan / lineup qty is a **display supply leg**
(`planned_supply_no_native_cost`), not a cost weight. Empty B → collapse to
`suggest_cost_basis` + `no_intake_evidence`. Reject DAP as intake cost. Never use inbound
`amount` as MAC.

**Origin:** Unit 15 CONSULT; BACKLOG-094 intake-aware average.
**Rejected:** Uncommitted buy-plan as a cost weight; DAP as MAC.

## D-044 · 2026-08-14 · Intake-weighted MAC lives in the existing CPOR cost engine
**Locked.** `suggest_intake_weighted_mac()` in `apps/api/app/services/cpor/intake_weighted_mac.py`
reuses `_tier1_cst` / `suggest_cost_basis` fallback and `detect_cost_basis_drift`. No second
MAC engine. Buckets return qty/cost/as-of + flags. Approved `cost_basis` is never rewritten
(approve/activate still compare snapshot `suggest_cost_basis`). `GET …/cost-suggest` keeps
snapshot fields and adds `intake_weighted` + `intake_weighted_drift` (FLAG only).

**Origin:** Unit 15 CONSULT D-044.
**Rejected:** Parallel MAC service; auto-rewrite on recompute.

## D-045 · 2026-08-14 · Cover policy = nullable weeks on commercial_customer_term
**Locked.** `target_cover_weeks Numeric(8,4) NULL` on `commercial_customer_term`. Tenant
default = `REPLENISHMENT_WOC_THRESHOLD_WEEKS` (4.0) in `channel_ops_config.py`. Resolver
customer term → tenant default (`cover_source` ∈ `customer_term|tenant_default`).
`build_net_requirement_rows` uses share-weighted weeks × weekly velocity at dist×product.
Query/body `target_cover_weeks` omitted = policy; explicit number = override +
`cover_override`. No new table; no hard-coded customer ids.

**Origin:** Unit 15 CONSULT D-045; Warren “weeks per customer”.
**Rejected:** New cover table; hard-coded customer ids; always sending 4.0 from the API default
(that would mask policy).

## D-046 · 2026-08-14 · B1 stays one engine (15B — in tree)
**Locked.** `/forecasts` primary “Compute from history” CTA + provenance; paste/manual
demoted to override; B1-07 never-merge marked IMPLEMENTED. `velocity_compute.py` /
`analogue_compute.py` persist `tenant_id` via `resolve_forecast_tenant_id` (never NULL).
`POST /forecasts/compute-from-history` runs velocity then analogue; skip-overrides holds.

**Origin:** Unit 15 CONSULT D-046.

## D-047 · 2026-08-14 · Planner is a new editable grid (15C — not in 15A tree)
**Locked for 15C.** Backend extends `build_promo_plan_draft`. Per-cell dirty-flag;
suggestions never clobber dirty; explicit Reset-to-suggested; bucket + provenance popovers;
reuse `create_case_from_promo_draft`. Do not implement in 15A.

**Origin:** Unit 15 CONSULT D-047.

## D-048 · 2026-08-14 · Unit split 15A → 15B → 15C
**Locked.** 15C depends on 15A composer; 15B/15C are contract-decoupled from each other.
Do not start 15B/15C until 15A VERIFY PASS.

**Origin:** Unit 15 CONSULT D-048.

## D-049 · 2026-08-14 · Disti MAC/WAC is deals-only (SPEC_CPOR §9.1)
**Locked.** Disti WAC / `Total Average Cost` is not a 15A default cost. Keep `Amount` /
`Unit Price` on `unit_sellout_price_ex_tax_amount`. AGP `System Price` → sell-out is a named
one-bucket auto-map defect; 15A must not read it as cost. 15A surfaces a **display** inbound
`unit_price` WAVG proxy (`dsi_wac_not_ingested`, `disti_cost_is_intake_proxy`) for the
lineup dealer-price support promise — not blended into suggested MAC. WAC ingest remains a
deals unit.

**Origin:** Unit 15 Amount/deals CONSULT; Warren “find out / continue” 2026-08-14.
**Rejected:** Stuffing WAC into sell-out; blending the proxy into MAC.

## D-050 · 2026-08-14 · Sell-out value is a display leg only
**Locked.** On-hand qty × latest sell-out `Amount` (`unit_sellout_price_ex_tax_amount`) is
labelled `sellout_value_display_only` and is **not** in the MAC blend. Indicative gap vs
disti-cost proxy may be shown; never cost.

**Origin:** Unit 15 CONSULT D-050.
**Rejected:** Amount as MAC; System Price as cost.

## D-051 · 2026-08-14 · 15C per-line suggestion rows (transient JSON)
**Locked.** `build_promo_plan_draft` returns one suggestion row per seed (or added) line:
history-benchmark units, `suggest_intake_weighted_mac` (cost_basis + five legs + flags),
resolved cover `{weeks, source}`, SRP, distributor, pod_quarter. 20-line cap lifted.
Rows are **transient JSON** — no draft-session table.

**Origin:** Unit 15C CONSULT (Opus READY 2026-08-14).
**Rejected:** Case-grain single scalar as the planner; new `promo_plan_draft` table.

## D-052 · 2026-08-14 · Dirty-flag is client-owned; server stateless between Build and Create
**Locked.** Edited cells are marked dirty in the planner client. Refresh/Recompute merges
suggestions **only into non-dirty cells**. Explicit Reset-to-suggested clears one cell's
dirty flag and restores the composer value. No server-persisted dirty state.

**Origin:** Unit 15C CONSULT (Opus READY 2026-08-14).
**Rejected:** Server-authoritative recompute that clobbers edits.

## D-053 · 2026-08-14 · Create carries the full edited line set
**Locked.** `create_case_from_promo_draft` accepts `lines[]` and writes every line.
Draft `cost_basis` = operator MAC if `cost_basis` dirty, else `suggest_intake_weighted_mac`;
`cost_source` ∈ `{manual, intake_weighted}`. Composer evidence in `cost_evidence_json`.
Do **not** re-derive over the payload. **Approve/activate unchanged** — still snapshot
`suggest_cost_basis` + `detect_cost_basis_drift` FLAG-only (D-044 intact).

**Origin:** Unit 15C CONSULT (Opus READY 2026-08-14). Refines B4-01 (was snapshot-on-create).
**Rejected:** One-line create; re-deriving draft cost from `suggest_cost_basis`.

## D-054 · 2026-08-14 · Planner cover is session `cover_override` only
**Locked.** The grid displays weeks + source via `resolve_target_cover_weeks_sync`. A cover
edit sets per-line `override_weeks` for that compose only. The promo grid **never writes**
`commercial_customer_term`. Policy persist stays on `/commercial-planner` customer-term CRUD.

**Origin:** Unit 15C CONSULT (Opus READY 2026-08-14). Honors D-045.
**Rejected:** Persisting cover policy from the promo planner.

## D-055 · 2026-08-14 · Editable vs display/explain split
**Locked.** Editable: units (`estimate_qty`), MAC (`cost_basis`), SRP, cover-weeks override,
distributor, pod_quarter. Display-only / popover: Bucket A, Bucket B, planned_supply,
sellout_value, disti_cost proxy, blend formula, flags. Display legs stay display
(D-042/D-043/D-049/D-050).

**Origin:** Unit 15C CONSULT (Opus READY 2026-08-14).
**Rejected:** Editable bucket/sell-out/WAC cells.

## D-056 · 2026-08-14 · Generic column-mapped lineup export
**Locked.** Draft-lineup export columns are an ordered `[{field, header}]` list in the
**file-based** tenant profile JSON (loader generalized to nested — no table). Mirrors
`column_map_json` config principle. No OEM branding, no second export engine, parked
`promo_export/cpor_xlsx.py` is **not** the planner export. Route `/promotions` remains
the B4 owner; the grid replaces the B4 TextField panel in place.

**Origin:** Unit 15C CONSULT (Opus READY 2026-08-14).
**Rejected:** Hardcoded `TENANT_LINEUP_SHEET_HEADERS` as write order; OEM-branded columns;
new export-profile table.

## D-057 · 2026-08-20 · Support and budget are per SKU line, never case-level
**Locked.** A CPOR case is a set of lines. Support (rate, ttl_support, cap) and budget
ask live on the **SKU line**. Case-level money is a rollup only, never the grain of
terms or settlement. See `docs/CPOR_SETTLEMENT_SPEC.md` §3.
**Origin:** Warren 2026-08-20 settlement design.
**Rejected:** Case-level support % or budget as the stored term.

## D-058 · 2026-08-20 · Terms never mutate after approval; changes supersede with week-aligned windows
**Locked.** After approval, a line’s rate and window are immutable. A change **supersedes**:
the old line closes at the end of the prior week; a new line runs from the new week to the
case end date. Same pattern for adding a SKU mid-case. Weekly grain; a week straddling a
boundary is flagged, never silently pro-rated.
**Origin:** Warren 2026-08-20 settlement design. Blocked in tree until `cpor_case_line`
has effective-window columns and the unique grain can hold two living lines per SKU
(BACKLOG-137).
**Rejected:** In-place UPDATE of approved rate/window; silent pro-rata across a boundary week.

## D-059 · 2026-08-20 · Mid-case amendment re-flags for approval and notifies the customer; the case continues
**Locked.** MAC change, added SKU, or price change after approval re-flags the case for
approval **and** notifies the customer. Wayne approves re-approvals. The case **keeps
running** — no pause, no mid-case chase or settlement. PM has no authority after the
original approval.
**Origin:** Warren 2026-08-20 settlement design.
**Rejected:** Pausing the case pending re-approval; silent mid-case term edits; PM amending
an approved case.

## D-060 · 2026-08-20 · Over-cap flags and continues; nothing is chased mid-case
**Locked.** Cap is in **units**, derived from a rand→USD ceiling; FX (`roe_snapshot`) is
recorded at approval. Crossing the unit cap **flags and continues** — it does not stop
the case. Flags accrue and resolve at case end. Distinct from BACKLOG-095 money-ceiling
`needs_reapproval`, which still gates **approve/export** on the money axis.
**Origin:** Warren 2026-08-20 settlement design.
**Rejected:** Halting an active case at unit cap; settling or chasing results mid-case.

## D-061 · 2026-08-20 · Customer MAC is first DSI sell-out forward; edits are forward-only
**Locked.** Customer MAC is derived per customer × SKU, anchored on the **first DSI
sell-out** of that SKU to that customer, weighted average forward. Steward edits take
effect **from the edit forward**. Never retrospective. Never rewrite settled cases.
POD (ASUS→distributor) is **not** the customer’s cost; distributor sell-out is the
purchase event. Distinct from D-044 / D-049 planner/disti MAC legs.
**Origin:** Warren 2026-08-20 settlement design.
**Rejected:** Rewriting settled `cost_basis` from a later MAC edit; using POD as customer cost.

## D-062 · 2026-08-20 · Customer SOH report is the check on derived MAC, not the input
**Locked.** Weekly customer SOH carries actual cost and **checks** the derived MAC; it
does not replace it as the input. Evetech has no SOH file. Rebates are irrelevant — SOH
cost is what the customer paid. A week straddling a MAC/term boundary is flagged, never
silently pro-rated.
**Origin:** Warren 2026-08-20 settlement design. CST currently lands `reported_soh` /
`unit_cost` on `fact_customer_sellthrough`, not empty `fact_inventory_customer`
(BACKLOG-135).
**Rejected:** Treating retailer SOH cost as the MAC author; silent pro-rata on boundary weeks.

## D-063 · 2026-08-20 · Settlement has no negotiated middle: correct the wrong input and recompute
**Locked.** Expected = sum over lines of (units in that line’s window × that line’s rate),
with rate = approved `support_unit` (D-027 — no independent owed amount). Disagreement
means an input is wrong; correct it on the case and recompute until both sides align.
Amendments are case events; the trail is the justification. Ken compiles from the
customer report and settles; Ken does not touch MAC or terms.
**Origin:** Warren 2026-08-20 settlement design.
**Rejected:** A negotiated settlement amount distinct from recomputed `ttl_result`.

## D-064 · 2026-08-20 · The customer’s results report is stored as the HQ audit artifact
**Locked.** The file the customer returns is uploaded and **attached to the case**. It is
the HQ audit artifact, not only a parse source. `raw_source_row` on claim evidence is
necessary and not sufficient.
**Origin:** Warren 2026-08-20 settlement design.
**Rejected:** Parse-only ingest that discards the original workbook as the audit copy.

## D-065 · 2026-08-20 · CIP mints its own customer codes; ERP codes are an optional later mapping
**Locked.** Named accounts must not remain on `TMP-CUST-*` for want of an ASUS/ERP scheme.
CIP **mints** its own codes (updatable later). Promote-in-place mapping (BACKLOG-061
pruned as shipped) stays for operator-supplied codes. ERP/customer-file codes are an
**optional later mapping**, not a blocker for mint.
**Origin:** Warren 2026-08-20 settlement design. Research: `docs/design/BACKLOG-061-U2a_customer_code_mint_research.md`.
**Rejected:** Waiting on an ERP code list before promoting named accounts; mass-renaming
minted codes when a later scheme arrives.

## D-066 · 2026-09-16 · Steward and mapping resolve inside the steward workspace
**Locked.** Entity mapping and steward resolution complete inside the steward
workspace. Operator destination is `/admin/mappings?workspace=resolve` for every
entity type, including shipment (N-0027 AC4). Jumping between application pages
(Import Center job wizard, shipment-evidence, CST ops, or any other leaf) to
finish a mapping is wrong.
**Origin:** Warren 2026-09-16 (stated twice). Recorded NS20 so future nodes inherit
the rule instead of re-arguing it per node.
**Rejected:** Per-importer page-hop as the mapping completion path; building a
parallel resolver so a queue row can “finish mapping” on another application page.
**Does not change:** Per-job engines remain the resolver (N-0027 AC1). Ingest still
starts at Import Center. Programme **D-0011** (path C KEEP, 2026-09-16) supersedes
D-0006 and D-0002: `entity_mapping_queue` stays as pipeline state, not a UI to
restore or retire.

## D-067 · 2026-12-09 · A sell-through feed owns its layouts and one file produces one job

Warren supersedes the N-0111 customer-owned layout decision. A feed is a tenant's CST `source_definition`. Each current layout customer gets a fixed-customer feed and keeps every saved layout, including hidden layouts. The feed is the only owner: no layout belongs to a customer, and a customer's layouts are found through its fixed feed. A variable-customer feed maps its customer column in the same mapper. Operators select an existing feed or create one when no feed matches.

Validation resolves customer identity per staging row and makes Customers, Products and Locations available together. Fixed-customer feeds hide Customers. Apply commits all eligible facts for the file together. Unmatched customer rows stay visible and held.

Customer aliases belong to the feed. Dated article aliases and locations belong to the customer. Barcode takes precedence. When a feed explicitly shares article numbers, an exact dated alias confirmed for another customer on that feed can be ready in the resolution plan. Applying that suggestion requires a steward action.

## Programme D-0011 · 2026-09-16 · KEEP entity_mapping_queue (path C)
**Locked.** The mapping capability was never removed. The live pipeline still
writes `entity_mapping_queue` at `apps/api/app/ingestion/pipeline.py:185`
(`EntityMappingQueue` on unmatched product); that row carries resolution state
`ImportRowResult` does not. "Restore vs retire the mapping-queue UI" is a void
premise. KEEP: the queue stays. It is pipeline state. Destination remains D-066
(`/admin/mappings?workspace=resolve` for every type including shipment).
**Origin:** Warren 2026-09-16, path C. Programme ledger D-0011 accepted;
supersedes D-0006 and D-0002.
**Rejected:** Restore-vs-retire as a live choice; treating the queue as a UI to
bring back or delete.

## D-068 · 2026-12-10 · One product matcher: sell-through switches to the product resolution standard

Warren's decisions of 7 and 10 Dec 2026. `product_resolution_standard.resolve_product_by_identifiers` is CIP's single product matcher. Sell-through uses it for both layouts: separate identifier columns by slot, and the older single column (a payload Barcode/EAN/UPC column as a barcode, every other lookup token as any-identifier). DSI, shipments, SKU economics, CPOR and line-up keep their resolvers and are compared in shadow only (BACKLOG-302). `_product_token_key`, the `ProductResolutionIndex` maps and the index cache are unchanged. The matcher derives separator-free maps beside the index, keyed by the index's identity. Normalisation lives in `product_identifier_keys.py`. There is no schema change, no new alias store and no per-row query.

**The rules.**
1. **Keys.** Exact keys on both sides, with case, spaces, ".0", dashes, underscores and slashes removed. A missing key may peel one final "-"/"_" segment, accepted only on a unique full-code match (sku, part number, sales model). The ending is recorded, and there is no trailer vocabulary. Embedded model codes are read from multi-word text, with the hyphen optional. There is no fuzzy or substring matching.
2. **Barcode.** A barcode always wins. A unique barcode decides, and a disagreeing identifier is flagged `identifier_disagrees_with_barcode` (Product Master worklist) without blocking; this replaces the former part-number conflict. A barcode on several products is narrowed by the row's other identifiers.
3. **Barcode not in the catalogue.** The row is flagged `barcode_missing_in_catalogue`, and the other identifiers must agree on one product. That product resolves only if it has no catalogue barcode. If it has a different catalogue barcode, the row becomes a ready suggestion showing both barcodes. Identifiers that disagree with each other are a steward conflict.
4. **Narrowing.** Lifecycle dates (DSI eligibility) are applied as of the row date. The shipment tie-break is skipped for sell-through because it is distributor-scoped (`skipped_not_customer_scoped`). What remains goes to a steward shortlist. Lifecycle never rejects a single match; it flags `outside_lifecycle_dates`.
5. **Memory is unchanged.** Dated customer article aliases still apply. A steward ProductAlias binds non-barcode identifiers. A barcode beats both. The customer's own memory beats lifecycle narrowing and a tenant-wide steward alias. In the older single-column layout the catalogue is checked first and the customer's aliases remain the fallback, as before. The D4 shared-feed suggestion stays approval-only.
6. **Evidence.** Every row stores `product_identifier_check`. Candidate suggestions use every identifier on the row. Ignoring a candidate whose products the catalogue holds records `ignore_catalogue_has_product`, not a catalogue gap. Flags are summarised on the job (`cst_product_flags`) and listed on the Product Master gaps worklist under their own status. No separate quality worklist exists.

**Rules applied strictly where the expected outcome differed.**
- **Several products with a missing barcode.** When the row's barcode is not in the catalogue and its other identifiers name several products, the row becomes a steward shortlist, with the product current on the row date first. Lifecycle does not auto-load it, because step 5 requires agreement on exactly one product.
- **FX608JHI (job 1712).** The rows carry `2050002265141`, a GS1 in-store number that the retailer also uses on three different desktops. Product 70085 holds `4711636577038`, so step 5 made FX608JHI a ready suggestion, not a load. Warren decided on 11 Dec to treat in-store numbers as no barcode; see the addendum below. FX608JHI now loads.

**Evidence (10 Dec, rehearsal clone, read-only replay of 559,191 staged CST rows, HEAD vs new).**
- **Makro 1703:** 123 rows newly resolved (NULL-EAN product 68519). No product changed.
- **Evetech 1704:** 364 rows newly resolved (trailer peels such as `-3yrs`, `-e`, `-sn`). No product changed.
- **Computer Mania 1709:** 449 rows newly resolved (peels such as `-cm`, `_16gb`). 4 rows moved from unmatched to a shortlist. No product changed.
- **Job 1712:** 1,586 rows newly resolved: the NULL-EAN products 3811, 68519, 66918, 65109, 9020, 61573 and 55660. 2,621 rows became ready suggestions: 2972, 4516, 3033, FX608JHI 70085, and a 14-digit barcode typo naming 15121. The 90MP/90YH/90GC/90NV rows are unchanged: 874 held, 2,514 resolved by barcode. 71,321 rows the barcode already resolved now carry `identifier_disagrees_with_barcode` because their model column names another variant; these are worklist items and nothing is blocked. Rows that carry only an unknown barcode with an empty model stay held.
- **Product changes:** 460 rows changed product, all in older-layout **Makro** jobs (customer 15, jobs 965–972 and their re-uploads 1659–1665; corrected on 11 Dec, the first version of this record said Incredible Connection). The rows are E510KA-C42B1W and X515MA-C42G0W lines whose own Barcode column names a different variant than the vendor code (for example a "PINK" article whose barcode is E510KA-C42P0W), so the barcode decides and the rows are flagged.
- **cip_test:** the regression over Makro, Evetech and CM gave identical per-row product digests to HEAD. cip_test holds 161 products, so nothing resolved in either run.
- **Shadow (DSI and shipments, not switched):** see BACKLOG-302.

**Independent review (codex `exec`, given only the diff and this algorithm; a first review, four re-reviews and a final check of the fix diff).** Fixed:
- **Step 5 strict.** No in-store exception. Several products with a missing barcode go to a shortlist.
- **Customer memory in the standard** (`apply_customer_memory`, used by both layouts):
  - It never overrides a unique barcode. A disagreeing alias is recorded and flagged for the Product Master worklist instead.
  - It stays inside the products a running-change barcode and the row's other identifiers left, filtering before the agreement test.
  - Every aliased token is kept as evidence. Each disagreement is flagged once.
  - A barcode is never its own tie-breaker: an alias keyed by the row's barcode is not consulted.
  - It does not choose when the row's aliases disagree.
  - The stored check and the row's tier describe the product actually loaded.
- **One exact lookup per slot** over full-code and family fields together.
- **SKU buckets** are built from the product rows.
- **The non-flat path** stores its check, puts its flags on the job, and matches article-only rows.
- **A steward's candidate mapping** that supplies the product rewrites the stored check (tier `steward`; the matcher's own result is kept under `steward_mapping`).
- **Older layouts:** a value held under a Barcode, EAN or UPC payload header is a barcode, whichever column it was read from, so steps 3–5 apply. Every other token stays any-identifier. On the clone, 2,135 older-layout rows become barcode-differs suggestions; all were already held in HEAD.
- **Steward re-resolve** uses each row's own customer.
- **Worklist:** the products a row's conflicting identifiers or conflicting customer aliases name join the candidate's suggestions, barcode-only flags reach the worklist, and the job's flag summary is uncapped.
- **Aliases** load at most once per customer.

Kept as built after the final check:
- **Lifecycle winner with conflicting aliases.** When lifecycle picks A among barcode twins and the row's own aliases name both A and B, A still loads; the conflicting aliases are recorded (`customer_alias_disagrees`) and the products they name join the candidate's suggestions. Memory is a fallback that cannot decide here, so the catalogue's answer stands.
- **One flag per value.** The same value in two columns disagreeing with the barcode is flagged once; the worklist counts rows.
- **Older stored checks.** Rows staged before D-068 have no stored check; their candidates keep HEAD's first-hit labelling until revalidated.

Left to Warren, with the code safe as it stands (the reviewer accepted this):
- **Shipment ranking.** The customer-scoped shipment ranking (`cst_twin_picker`) orders the steward's ready suggestion and does not auto-load. Warren decided on 11 Dec not to build it now (BACKLOG-306).

**Commits.** a917d010 (code and tests; docs in the commit that adds this record).

### D-068 addendum · 2026-12-11 · A restricted-circulation number is no barcode

Warren's decisions of 11 Dec 2026:
1. **GS1 restricted-circulation numbers are no barcode.** These are EAN-13 numbers starting 020–029, 040–049 or 200–299, and the 12-digit UPC-A numbers starting 2 or 4. They are a retailer's in-store or variable-measure codes.
   - In the barcode slot such a number abstains: its outcome is `abstained` with match `restricted_circulation`, and it is kept as evidence.
   - It does not decide, narrow or set off step 5, so it raises no `barcode_missing_in_catalogue` flag and is no catalogue gap.
   - It is never looked up in customer memory.
   - It never keys a steward candidate: the row is keyed by its next identifier.
   - It is never stored as an alias. Every alias writer refuses it: the CST co-occurrence proposal, the steward's mapping memory, the article alias import (counted as `restricted_barcode_skipped`), the shipping-era derive and the catalogue-gap resolver's ProductAlias.
   - The test is `product_identifier_keys.is_restricted_circulation_barcode`.
   - The catalogue holds no such number (checked on the clone: 0 of 5,593 EANs), so only row values are affected.
2. **The lifecycle-vs-alias behaviour stays as built.**
3. **No shipment ranking for sell-through now:** BACKLOG-306, with the trigger "running change becomes a top steward reason".

**Evidence (clone `cip_cst_d67_rehearsal_20261209`, read-only replay of all 559,191 staged CST rows, D-068 code vs this addendum).**
- Exactly 1,828 rows change, all in job 1712 and all carrying a restricted number in the barcode column. No other job changes.
- 1,170 rows go from ready suggestion to resolved, each to the product that was suggested:

  | Restricted number | Sales model | Product | Rows |
  |---|---|---|---|
  | 2050002141230 | D500SD-I342B0W | 11113 | 703 |
  | 2050002141230 | ASUS D500SC-I342B1W | 2289 | 303 |
  | 2050002265141 | FX608JHII716512G0W | **70085** | 125 |
  | 2050002141230 | D500SE-I382B0W | 3492 | 39 |

  - FX608JHI (for example line 246664, week 2026-11-09) now resolves to 70085.
  - One number, 2050002141230, sits on three desktops.
- 658 rows stay unmatched. They lose the catalogue-gap flag and are keyed by their next identifier instead: article 10291265 (428 rows), "ASUSD500SCI342B1W" (104), and articles 10315895 (65), 10313483 (37) and 10313209 (24).
- By customer, the 1,828 rows are Incredible Connection 1,635, HOUSE & HOME 65, OK FURNITURE 61, HIFI 36, and 31 rows of chains without a mapped account.

**Commits.** 8d7802d6 (code, tests and docs together).

**Further decisions, 11 Dec 2026 (read-only checks on the clone, `.tmp/psu/bf2.py`, `bf4.py`, `pk1.py`–`pk4.py`).**
- **Barcodes in history files are point-in-time.** There is no per-feed "barcodes are not point-in-time" setting. The evidence:
  - The compiled history jobs are stitched from the weekly files, and every row names its source file.
  - Makro history vs original files: 409 of 409 (article, week) pairs carry the same barcode.
  - Pepkor: 136 of 138 source files cover one week. 88% of job 1712's rows come from a file whose latest week is within a week of the row.
  - Article 10301891's barcode changes at week 2025-11-10, in that week's file, and the earlier weeks keep the old barcode.
  - Treating the barcode as evidence only would load the model column's product inside its lifecycle on 209 of the 63,693 barcode-overrides-model rows, and hold 30,101.
- **The July 2024 Pepkor file is accepted as is.** It holds 46,130 rows covering 2023-01-02 to 2024-06-17, so its barcodes are as of July 2024 by construction.
- **The 507-row residual is accepted.** In week 2025-06-09, two Pepkor reports of the same week disagree on the variant for four articles: 10276805, 10274947, 10284643 and 10288445. The Combined Chain Report's barcode and model name the newer variant; the single-chain IC and HIFI files (jobs 912 and 913) name the older one. Applying the history leaves 507 facts of jobs 912 and 913 beside it:
  - IC: 346 rows, 4 units, SOH 76.
  - HIFI: 161 rows, 1 unit, SOH 28.
  - In total 5 units and 104 SOH. They stay as loaded.



### D-068 addendum · 2026-12-29 · Part number over model name, receipts before dates, and every importer but one

Warren's two decisions of 29 Dec 2026:
1. **The part number wins over the model name.** When no barcode decides, and the part number names exactly one product while the model name points to another, the row is matched on the part number. It is flagged `part_number_over_model` with both products and is never held for this reason. A link a person saved on the model name does not override the part number; it stays and still serves rows with only the model name. A link saved on the part number itself comes first. A customer's own article link that disagrees with the part number still leaves the row to a person.
2. **What the distributor received comes before the catalogue dates.** When several products are left and the row names a distributor. After that the dates decide, as before. This replaces rule 4 (Narrowing) of 10 Dec for such rows.

**How it is built.**
- The caller passes a tie-break to `resolve_product_by_identifiers`. The matcher itself knows no distributor.
- An ending may be dropped before the tie-break. The row only matches when one product is left after it.
- `decided_by` in the row's evidence says which step decided.
- **A code inside longer text** (exact rule, corrected 30 Dec 2026). Before, one brand's model pattern found it. Now the catalogue says what a code is:
  - Longer text is text of two or more words, split at spaces. Brackets, commas and other signs around a word are not part of it.
  - Each word is read as if it stood alone: the whole word, or the word without one last part after `-` or `_` when that names exactly one product. Nothing else. `M515DA-382G3W-A-B` finds nothing, with or without other words.
  - The word must be a full code of the catalogue (SKU, part number or sales model, not a family or marketing name), at least 10 letters and digits long, with both letters and digits.
  - This is not "contains this text" (decision 6): the text is never searched for a piece of a code, and a piece of a word is never looked up.
  - Two codes of different products in one text are a conflict: neither the receipts nor the dates choose between them. Only another code of the row can (a barcode, a part number). When the codes share products, only the shared ones count. An ending is taken off a single word only, never off a whole text.
  - In CPOR a word matched without its last part is a suggestion under the same condition as a code that stands alone.
  - **Stored rows on `cip` that match only by this rule:** CPOR 30 (16 of them did not match before: `RC71L-Z116512W0W (NR2301)`, 10 rows, `RC71L-Z116512W0W (NR2301)-CM`, 4 rows, and `RC71L-Z116512W0W -CM`, 2 rows; all name one product, 90NV0GY1-M000V0) and sell-through 909 (all `ASUS D500SC-I342B1W`, matched before too). Shipments, line-ups and article links: none. The 5 newly matched line-up rows match on their part number, not by this rule. No row needs a code that is joined to other text.
- An AI answer for a product is a suggestion everywhere, never a match.
- `match_note` gives the plain words the screens show.

**Which importers use it (30 Dec 2026, pushed, not deployed).** Sell-through and CPOR cases already did. Now also shipments; line-ups (file, saved rows, bulk, historical); customer claim files; costs; article links and periods; the catalogue-gap resolver; line-up plan items; forecasts; the fallback for import types without their own step; and hand-entered customer stock, which refuses an unknown SKU instead of creating a product.

**Distributor sales stays on its old matcher.** Its gate allows no row with another product, and two rows have one: lines 5602598 and 5603826 (jobs 553 and 604), stock lines with quantity 0 and code P3606CCAP-U58512G0W-E. The old matcher takes 90NX0AL1-M002N0 because the other version is marked Disabled. Distributor 21 has receipts of 90NX0AL1-M00560 in that month, so decision 2 gives that one, which is also the product stored on both rows. Whether these two are accepted is open (BACKLOG-302). 

**Which importers pass the tie-break of decision 2 (corrected after review, 30 Dec 2026).**
- **Line-ups (file, saved rows, bulk, historical) and forecasts:** yes, when the row names a distributor. The distributor is found first and its receipts are read once per file. On `cip` no line-up row changes because of it.
- **CPOR cases: no.** 46,267 of 46,564 rows name a distributor. The tie-break would match 5,956 rows that nobody chose for and that stay open now (4,309 have no product stored). But of the 1,602 rows where it names a product and a person chose one, 117 have another product, so the gate ("no row a person linked may change") fails. Most of the 117 are FA506NCG-78512B0W, UM5606WA-O93220W0W and M1505YA-O516512S1W. CPOR keeps asking a person (BACKLOG-302).
- **The others** name no distributor. Shipments are the receipts themselves.

**Also after the review.** Each row is matched on its own date, not on the first row's. The tenant of the job or request is used in every lookup. A customer's confirmed article link is never read as a link on the model name. A catalogue gap is closed only for rows whose codes together name that product, and an ignored code stays ignored. In a claim file any one product column is enough. The note "matched on the part number, the model name points to another product" now also reaches costs, SKU-only uploads, forecasts and the catalogue-gaps page of sell-through.

**After review round 2 (30 Dec 2026).**
- **Catalogue gaps.** The gap code only finds the rows; each row is decided on its own codes in their own columns. Only when those codes name no product at all is the gap code read too. So the order of the gaps matters only for a row whose own codes name nothing while two other codes on it (customer item, MPOR number) name different products. A sell-through row is decided exactly as its import decides it, with the customer's confirmed articles. A distributor line a person ignored gets no product. A shipment line that someone else resolved during the apply keeps its product and is not counted. One code gives one alias per apply.
- **A person's ignore.** The automatic re-check of a sell-through job leaves out ignored codes, also those ignored because the product was missing. A person can still close such a gap on the catalogue-gaps page.
- **A person's choices.** When a person mapped two codes of one sell-through row to different products, the row stays open. Before, the first code decided. On `cip` no row changes.
- **Line-up jobs** belong to the tenant that started them. Their parse reads the products, customers and distributors of that tenant.
- **Costs** are matched on the first day of the quarter of the file. **Claim files** keep every filled code column apart (EAN and UPC, SKU and Item).
- **An AI answer without a product** no longer replaces the explanation on a shipment line. A row matched on its part number over its model name shows as "matched" on the catalogue-gaps page, not as "unresolved".
- **Customer article against part number, counted (decision 1 of 29 Dec).** In 597,429 sell-through rows the customer's own article has a confirmed link. In 2,175 of them the part number also names one product. The two never disagree: 0 rows where a barcode decided and 0 where none did.

**Commits.** `8ce5a9fb`, `03145866`, `54fbf00e`, `a1cdd2f3`, `3207a9c9`, `1103fff2`; after the review `625fa560`, `773d87b0`, `86d11104`, `6b1c21da`, `58c5cd23`, `9798a569`; after review round 2 `5ee77a45`, `4c36fefa`, `90bb9eaf`, `0aca0cf5`, `09387edc`, `997d545e`.

### D-068 addendum · 2026-12-30 · Three decisions that finish the matcher

Warren's decisions of 30 Dec 2026:
1. **Distributor sales rows 5602598 and 5603826 may get product 90NX0AL1-M00560.** Their quantity is 0, and "what the distributor received comes before the catalogue dates" (decision 2 of 29 Dec) is already the rule. Distributor sales can go to the one matcher.
2. **CPOR cases: what the distributor received is shown as the first suggestion.** It is never chosen automatically and it never replaces a person's choice.
3. **The CSV paste on the Products page may keep creating products.** It is the catalogue page. This question is closed.

**Distributor sales on the one matcher (30 Dec 2026, branch `feat/matcher-finish-20261230`, not deployed).**
- **One place.** `dsi_product_match.DsiProductMatchContext` is built once per job and used by validate and by the re-check after import. The steps, each only among the products left: received by this distributor in the month; receipts; stock period; the same product chosen in both of the last two weekly files; catalogue dates.
- **An ignored code stays ignored,** also when the catalogue gets the product later. A row that already had a product when the code was ignored keeps it.
- **A name of several words may drop its ending** (`KW100 KEYBOARD/GN/US/80-CM`). This replaces "never off a whole text" of 29 Dec. It is tried last, and only when what is left is exactly one full code of the catalogue with at least 10 letters and digits, and no word after the last `-` is a code. When the name without its ending names several products, only the tie-break may choose. On `cip` it matters for 12 distributor rows. All other importers give the same product for every stored row as before.
- **An AI answer** is asked once per code, day, column and distributor of a file, and is only a suggestion.

**CPOR cases: what the distributor received comes first (30 Dec 2026, same branch, not deployed).**
- For an open row whose name several products share and whose case names a distributor and a start date: when that distributor's receipts, or else the stock period, point to one product, that one is the first suggestion, with the month in words. It is Medium: ticked in "Review medium", confirmed by a person, never applied by "Apply all ready".
- **What stays ahead of it:** a High (automatic) match, a person's earlier choice for the name, and the product a case in CIP already has, because another one would add a second line to that case. In the last two cases the reason says when the receipts point elsewhere.
- **No suggestion from receipts** when the product was first sent after the promotion ended, or when a person took that product off the row.
- Rows of one name with different suggestions are separate lines in the review; one answer never goes to all of them.

**After the independent review, round 1 (30 Dec 2026, same branch, not deployed).**
- **Weekly files:** only earlier files of the same distributor count, each once. A choice whose distributor is not known does not count for a row that names one.
- **Import and re-check:** both use the quantity as it is stored (four decimals), and the re-check keeps a distributor the import found by itself.
- **A saved link** that a person confirms counts as that person's choice, also when it existed before. Two links that differ only in their spaces keep their own product.
- **CPOR:** an answer for a group is refused when one of its rows got another suggestion in the meantime. "Received in" is said only of an arrival that is on record; otherwise it says "was sent". A name of several words that fits several products without its ending now shows them (2 open rows on `cip`).
- **Round 2:** a saved link decides before a barcode in a column that may hold any code, and before the row's other product column. Only weekly files count as earlier weekly files. The import reads the shipment months from the dates as each row reads them. What only other distributors received is no evidence in the resolution plan. A CPOR answer is also refused when a row lost its suggestion. Rows of one line-up sheet that a changed period or unit makes one case wait for a person instead of replacing each other. An emptied business unit is worked out again.
- **Measured again after both rounds** on `cip`, read only: no stored row of any importer gets another product because of these fixes, and the gate of distributor sales is unchanged.
- **Open, Warren decides:** the step "received in the month" also counts orders that are planned for that month and not sent yet, as it always did. See BACKLOG-302. (Decided the same day: see the next addendum.)

### D-068 addendum · 2026-12-30 (second) · Not sent is not received, and two CPOR decisions

Warren's decisions of 30 Dec 2026:
1. **An order that is not sent yet does not count as received.** In every step that asks what a distributor received, a shipment line counts only when it has a ship confirm date. This follows his rule of 28 Oct 2026: a shipment line without a ship confirm date is unshipped.
2. **A CPOR case that is already in CIP keeps its product as the first suggestion,** also when the receipts point to another one. That is how it works; the question is closed.
3. **Aged stock is stock at customers.** A Stock PP is a full cost drop and has nothing to do with aged stock. A promotion for aged stock at a customer is a Sell-Through PP.

**How decision 1 is built.** The rule is in one place, `SENT_DAY_SQL`, `SENT_LINE_SQL` and `sent_line` in `shipment_evidence_read.py`. Read from there, for distributor sales and its correction scripts: the month of the row (with the file's shipments loaded, and for one row), the receipts, the stock period and the shipments behind a product version. Line-ups, forecasts and the CPOR suggestion take the same steps through `ReceivedProducts`. The day that counts is the ship confirm date, never a planned or promised one. A product saved on an open candidate is asked again before the plan offers it, and stays only when it was received and no other product of the choice was. The rule "only one product was ever shipped under this name" of the resolution plan counts sent lines only as well (on `cip` 31 names have only open orders).
- **Not touched:** which *customer* a shipment line names. An order names its customer also before it is sent.
- **Gate** on `cip`, read only, live code against new code, 241,922 distributor rows: 0 newly held; 3 with another product, 5602598 and 5603826 (accepted) and 5958208, which gives 90NR0KS1-M00EX0. All other importers: no row changes product.

**Checked for decision 3 (30 Dec 2026, no code changed).** No screen, help text or rule of the live app ties aged stock to Stock PP. The aged-stock actions write the type saved in Settings as "Stock promote type", which is "Sell-Through PP" since 30 Dec 2026. Found: one old note, `docs/memory/CURRENT-snapshot-20261121-before-coordinator.md` ("Promote is a Stock PP draft"), which is history and is now wrong; and test data that uses "Stock PP (In-Direct)" as the saved type (`test_aged_stock_regressions_20261118.py`, `test_cpor_aged_stock_propose.py`, `test_tenant_vat_and_vocab.py`), which only shows that any saved type is written. Two points for later: the label "Stock promote type" sounds like Stock PP, and *moving* or *returning* aged stock also writes this type, although neither is a promotion.


## D-069 · 2026-12-13 · Import canonical implementations

Approved by Warren on 13 Dec 2026. The canonical implementation of each import stage is the §5 table of [`docs/architecture/IMPORT_SYSTEM_MAP.md`](architecture/IMPORT_SYSTEM_MAP.md#5-decisions-and-consolidation-order) (audit at source HEAD `b5a5db5c`), with the amendments below. Each §5 row's PROPOSAL is now the decision for that stage, and each "Ordered call-site swaps" item stays a separate review unit.

| Stage | Canonical implementation |
|---|---|
| Entry page | The Import Centre is the catalogue. Case-, customer- and permission-scoped screens are deep links with their existing context. |
| Upload and storage | One persisted-upload function around the storage backend and raw-file metadata. Direct preview can stay in memory. |
| Workbook read | **Amended (a).** One shared reader module (sheet list, header sniff, streamed rows, full read). |
| Sheet and header detection | The DSI framed-sheet selection loop, extracted, with injected scoring, sniff depth, dual-header merge and profile-row overrides. |
| Column mapping and memory | CST's signature/owner lookup as the memory interface, with importer-specific keys and explicit profile selection. |
| Parse and normalize | The pipeline handler registry dispatches normalized rows. Measure, date, currency and PO parsers stay with their handlers. |
| Staging write | DSI's buffered staging flush, extracted as a row-batch primitive. The caller supplies table, keys, checkpoint policy and row diagnostics. |
| Product resolution | D-068: `product_resolution_standard.resolve_product_by_identifiers`, with the §5 policy adapters. |
| Customer resolution | DSI's preloaded customer resolver behind a scope-aware adapter (tenant, feed/party scope, approved aliases). |
| Location resolution | CST's customer-scoped store resolver for store identity. DSI geography stays a separate typed input. |
| Distributor resolution | DSI's strict cached resolver, fed importer-specific evidence and merge redirects. |
| Candidates and suggestions | CST's candidate evidence/serialization boundary with typed suggestion providers per entity. **Amended (b).** |
| Plan compute | The CST synchronous compute wrapper with an injected domain plan builder. DSI keeps its extra progress work. |
| Plan apply | DSI's checkpointed apply orchestrator with importer-owned action executors. |
| Plan enqueue | The CST compute/apply dispatcher, factored into the shared task-slot registry. Task names and response payloads are kept. |
| Steward UI | `ImportStewardCandidateWorkspace`, with summary formatting, classification labels and confidence cells moved beside it. |
| Apply and fact write | The chunked conflict-write primitive of CPOR claim evidence. Each domain writer stays the sole owner of its table, conflict columns and transaction. |
| Supersession | DSI's prefetch/before/after sequence as a shared hook, with replacement policies chosen per figure, case and upload-scoped rows. |
| Progress and background tasks | The existing slot registry for registration, discovery and clearing. Worker units and phases stay in each adapter. |

**Amendments.**
- **(a) Workbook read.** There is ONE shared reader module. Its Excel engine is chosen by timing, python-calamine against the CPOR historical streaming openpyxl opener, on the same workbook, not assumed. The faster engine must give identical cell values.
- **(b) CPOR fuzzy party suggestions** may only be SHOWN to the steward. They are never ready and never auto-applied.
- **(c) Import-boundary guard (§6) approved.** It starts with the D-068 matcher rule. One rule is added per stage as that stage's swap lands.

**Consolidation order.**
1. Speed: shared reader, shared staging write, CPOR plan compute.
2. Steward screens.
3. Matcher: CPOR to D-068, plus the shipment/date tie-break.
4. Plan engine.
5. Entity resolution.

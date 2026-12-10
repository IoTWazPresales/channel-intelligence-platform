# Sell-through feeds and the DSI steward contract

Discovery baseline: `5d9fd5bb`, 9 December 2026. These are source observations before implementation. Live operator acceptance requires a browser run against the isolated database.

## Write paths

| Trigger | Route or UI | Task and writer | Transaction |
|---|---|---|---|
| Check a single customer's layouts | `CstBulkUploadDialog` → `cst/batch-propose` | `cst_batch_propose` → `read_in_child(preview_file)` → `inspect_files_for_customer` → `find_matching_layout` | Preview looks up the customer in a short session and opens a new session after reading. |
| Save layout and validate CST | Shared mapper → CST batch submission | `create_customer_upload_jobs` → `save_layout` → `create_cst_batch_job_sync` → `process_import_job_sync` → `process_customer_sell_through` | Job creation commits. Validation groups files by structure and carries one customer on the job. |
| Check group columns and validate file | `CstGroupUploadLayout` → `cst-group-columns` / `cst-group-review` | `preview_group_columns`, `stage_group_intake`, `_read_group_bytes` | Separate pandas reads. Group headers and mapping are stored in source JSON. Customer candidates are created first. |
| Validate assigned rows / Apply matched rows | `CstGroupJobReview` → `cst-load` | `prepare_group_children` → `finish_group_apply` → `run_cst_apply_sync` per child | prepare_group_children commits the created children together. Each child Apply then commits separately. A later failure can leave earlier customers loaded. |
| Map, ignore, preview and apply selected, refresh plan, apply all ready | `CstImportJobResolutionSection`, `CstCandidateStewardDrawer`, `cstImportSteward.engineConfig` | Candidate mutations, CST bulk preview/apply, plan compute/apply → `cst_mapping_candidates`, `cst_resolution_plan` | Steward actions change candidate decisions before fact application. Group reads fan out through child IDs. |
| Validate DSI, review tabs, apply plan | `DsiImportJobResolutionSection`, `useDsiResolutionPlan` | `process_distributor_sales_inventory`, `run_dsi_resolution_plan_compute_sync`, `run_dsi_resolution_plan_apply_orchestrator` | Validation produces job-scoped entity candidates. The plan groups approved mappings by action. |

## Group path compared with DSI

CORRECT identifies a mechanism found in the tree. MIGRATE identifies a difference that needs implementation. BLOCKED identifies missing acceptance evidence.

| Contract row | DSI reference and group observation | Classification |
|---|---|---|
| S1 Viewport shell | Both sections use the shared viewport shell. CST mounts it at `CstImportJobResolutionSection.tsx:537`. | CORRECT |
| S2 Entity tabs and counts | DSI exposes entity queues together. CST counts open candidates as both total and needs-work at line 262 and delays two queues until a second validation. | MIGRATE |
| S3 Filters | CST uses shared filter chips and 300 ms debounce. Its text search filters the fetched page at line 320. Verify search across page boundaries against DSI. | MIGRATE |
| S4 Evidence columns | CST carries units and value into the row at line 305. Customer intake only stores a row count and the product/location rows arrive later. | MIGRATE |
| S5 Drawer chrome | CST mounts `StewardDrawerChrome` in `CstCandidateStewardDrawer`, with close and pending-state handling. | CORRECT |
| S6 Drawer evidence | DSI exposes candidate-specific impact. The CST drawer uses `StewardEvidenceSummary`, but customer intake omits unit/value aggregates, and product evidence selects a job customer. | MIGRATE |
| S7 Suggestions and override | CST uses `StewardSuggestionCards` and master search. Group location validation and product evidence need the row's customer. A shared dated article suggestion requires feed opt-in and explicit approval. | MIGRATE |
| S8 Selection and bulk | CST uses shared header selection, `useStewardBulkSteward`, bulk preview and `StewardBulkSection`. Replace parent/child candidate scope throughout the mutations. | MIGRATE |
| S9 Resolution plan | CST computes an async plan and applies each ready candidate to its own target from the toolbar. `build_cst_resolution_plan_sync` expands child IDs. All entities must participate after the first Validate. | MIGRATE |
| S10 Dispatch | CST already uses registered process and Apply tasks. The group wrapper uses Apply dispatch to validate children and commits each child. | MIGRATE |
| S11 Progress | DSI polls progress by phase. Group review renders a progress label, then exposes a second validation stage. The single job needs validate/apply progress and terminal states in the bell. | MIGRATE |
| S12 Pagination | `useCstCandidatesPage` and `StewardCandidatesPagination` page candidates on the server. Keep this for all three entities. | CORRECT |
| S13 Errors | CST distinguishes candidate load failure from an empty queue and formats partial plan results. Group failure reports per-child processing after some children may have committed. | MIGRATE |
| S14 Invariants | Real candidate IDs, explicit mapping and held customer rows exist. Dated aliases, location isolation, barcode precedence and held-row visibility need one-job checks. | MIGRATE |
| D-016 toolbar placement | CST passes `onApplyAllReady` to `StewardResolutionPlanToolbar`; the shared section owns the confirmation dialog. | CORRECT |
| D-066 destination | Group review embeds its own section in Import Centre. Verify all three queues inside the mapping workspace and retain the parent job context for Apply. | MIGRATE |
| Operator verification | No isolated D1–D5 browser result exists at this baseline. | BLOCKED |

## Import parity and reader impact

* **MIGRATE — Intake and mapper.** The group dialog requires a separately typed feed, a dedicated worksheet/header review endpoint, a separate customer control and a second validation. Use one feed selector, then worksheet, batch-propose, canonical mapper and Validate. The shared reader must accept the selected sheet. Capture identifiers and configuration, close the transaction, read, then re-load the job.
* **MIGRATE — Layout ownership.** `cst_layouts.py` reads the customer key in customer counts, list, exact/closest match, name allocation, save, money review, mapping edit, preview and upload. `endpoints/imports.py` scopes list, rename and VAT display by customer. `cst_rebuild._layouts_for_job` and `cst_layout_migration.plan_source_migration` recover historical mapping. `scripts/n0111_print_layouts.py` has a direct SQL join. Preserve IDs, signatures, mapping, visibility, source provenance and historical job lookup. `import_job_delete_figures` uses layout origin job ID. The leak census counts the table.
* **MIGRATE — Staging and steward memory.** `customer_sell_through.resolve_customer_id_for_job` sets one customer before processing. `cst_mapping_candidates` uses the job customer for suggestions, alias write, location ownership and drawer evidence. `cst_resolution_plan` and candidate queries expand parent/child IDs. Resolve and scope per row; ambiguous/unmatched rows remain visible. Use deterministic/approved matches before shared AI suggestion wiring.
* **CORRECT — Fact grain.** `customer_sell_through_apply.group_cst_fact_rows` checks `resolved_customer_id` and includes the row customer in the fact identity. `apply_customer_sellthrough_staging` batches conflict updates and refreshes stock per touched customer. Keep that writer.
* **MIGRATE — Atomicity and receipts.** `cst_apply_sync.run_cst_apply_sync` calls the group orchestrator or the standard writer, then commits before final status. `customer_sell_through` and `cst_residual_recheck` derive configuration and received weeks from one customer. Compute and persist receipt and week evidence by customer for the file. Preserve delete/restore's per-customer/week lookup in `import_job_delete_figures`.
* **MIGRATE — Retry.** Old group intake stores the original file storage key in job metadata. Failed job 1711 needs an explicit action to retry that archive through the new path. Verify this on a clone without modifying its live record.

## Status on 10 Dec 2026 (branch `fix/cst-upload-async-20261206`)

Decisions D1–D5 are recorded as D-067 in `docs/STEWARD_ENGINE_DECISIONS.md`. The rows above describe the baseline; this list states where each MIGRATE row stands now.

* **Intake and mapper — done.** One feed picker (create only when nothing matches), worksheet, `cst/batch-propose`, the shared mapper with a Customer column, then one Validate. Retained metadata uses the feed's `source_id`.
* **Layout ownership — done.** Migration `20261209_0069` gives each layout customer a fixed feed and moves its layouts one for one. `customer_sellthrough_layout.customer_id` is dropped. Readers resolve a customer's layouts through its fixed feed (`customer_feed_layouts`). Rehearsal: 14 layouts in 6 feeds; layout and header fingerprints unchanged; 134 historical CST jobs gave 0 layout-match differences between the old code on `cip` (read-only) and the new code on the rehearsal clone.
* **Staging and steward memory — done.** Customer is per row (`raw_customer_token`), resolved through the feed's customer aliases. Product and location candidates are scoped to the row's customer. Mapping patches only that customer's open rows, in SQL.
* **Atomicity and receipts — done.** Apply is one job in one transaction. A failure for one customer loads nobody (`test_apply_is_all_or_nothing`). Held customer rows stay visible and never load.
* **Retry — done in code.** `POST /imports/jobs/{id}/cst-retry-archive` and **Retry workbook** on the job page. The former job is not changed. A repeat call returns the same new job.
* **S2, S4, S6, S7 — done.** Customers, Products and Locations are filled on the first Validate, with per-customer units and value on the candidate. Shared article numbers are a feed setting that produces ready, exact suggestions that a steward applies (`test_shared_article_numbers_suggest_but_never_apply`).
* **S9 — partial.** Candidates carry `ready` for every entity. The plan toolbar was not exercised on a group job.
* **S14 — partial.** Tested on one job: held customer rows, dated aliases, location isolation and per-customer mapping (`test_mapping_a_product_or_location_changes_only_that_customers_rows`). Barcode precedence is the shared resolver's and was not re-tested on a group job.
* **S8, S10 — done.** Candidate scope is the one job; dispatch uses the registered process and Apply tasks.
* **S13 — done by construction.** With no child jobs there is no partial-commit state; the one job's error is shown.
* **D-066 — done in code.** `StewardResolveWorkspace` mounts the same section. The Customers tab follows the job's mapping state, and **Continue to Apply** returns to the job. Not browser-verified.
* **S11 progress — not changed.** The single job uses the existing CST phase progress. Bell terminal states were not re-verified.
* **Operator verification — open.** No signed-in browser run of D1–D5 on this branch yet.

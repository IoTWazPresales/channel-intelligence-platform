# CPOR imports in the Import Centre: differences from the DSI flow

**Date:** 2026-12-11 · **Branch:** `feat/cpor-import-centre-20261211` (from `b5a5db5c`)
**Decision (Warren, 11 Dec):** CPOR historical cases and CPOR payment evidence become two import
types in the Import Centre (`/admin/imports`). Same flow and shared components as the other
imports: pick the type → upload → map → validate → steward → apply. The Plan templates entry and the
payment-evidence-import page stop being separate flows; the old routes redirect.

Reference: the DSI flow in `apps/web/src/app/(app)/admin/imports/page.tsx` (type card, Stepper,
`ImportFileUploadZone`, `CanonicalColumnMappingPanel`, `ImportJobValidateProgressPanel`,
`DsiImportJobResolutionSection`, Apply step) and `docs/STEWARD_EXPERIENCE_CONTRACT.md` S1–S14.

Pages compared (AS-IS at `b5a5db5c`):
- **H** = `commercial-planner/cpor-cases/historical-import/page.tsx` (`?upload=1` / `?learn=1`) +
  `CporHistoricalImportJobResolutionSection.tsx`.
- **P** = `commercial-planner/cpor-cases/payment-evidence-import/page.tsx`.

Classes: **MIGRATE** = move to the shared Import Centre flow / shared component in this unit.
**CORRECT** = the CPOR page was wrong or the decision changes it; fixed in this unit.
**BLOCKED** = needs a decision, a schema change or new backend outside this unit's limits
(no new importer, endpoint family or parser); recorded, not built.

## 1. Latest-report safety (read first, kept exactly)

Quoted from the code at `b5a5db5c`; nothing in this unit changes it.

- **Historical, validate** (`services/cpor/historical_import/validate.py` lines 94–126): a row whose
  case ID (upper-cased) equals a case with `origin == "native"` gets the flag and case blocker
  `case_code_collision_native`; `case_apply_blockers` keeps the case staged.
- **Historical, apply** (`historical_import/apply_sync.py` lines 181–183):
  `existing = db.scalar(select(CporCase).where(CporCase.case_code == case_code))`
  `if existing is not None and (existing.origin or "native") != "historical_import": raise RuntimeError("native_collision")`.
  The case is counted blocked (`apply_error:RuntimeError:native_collision`), its rows stay in
  `import_cpor_historical_staging_line`, and the existing case is not touched. Only a case that a
  historical import created (`origin = historical_import`) is updated by a later historical file.
- Planner-created cases carry `origin = proposed_by_cip` (`promo_plan_builder.py` line 1176) or
  `stock_action`; they are not `native`, so validate does **not** flag them, but apply refuses them
  (any origin other than `historical_import`). Observation: such a row reads "ready" until Apply,
  which then reports it blocked. Kept exactly as instructed; recorded as a finding (BACKLOG).
- **Payment evidence** (`payment_evidence/resolve.py` lines 32–94, `apply_sync.py`): a row whose
  case ID equals an existing `cpor_case.case_code` is linked (`linked_case_id`) and written to
  `cpor_payment_evidence` with the case id; file case status is stored as `case_status_raw` only
  ("Case status from file is evidence-only — never overwrites cpor_case.status", `apply_sync.py`
  line 3). A shell case is created only for a row the steward marked and only when no case has that
  code (`_ensure_shell_case`, lines 40–49). `record_paid_evidence` adds one `paid` ledger row per
  paid/closed evidence row; it does not change the case.

Verdict: the current code does **not** overwrite the workflow state of a case created in CIP. No STOP.

## 2. Difference table

| # | Area | CPOR AS-IS | DSI reference | Class | Closed by |
|---|------|------------|---------------|-------|-----------|
| E1 | Entry, historical | Plan templates → **Upload historical cases** (`historical-import?upload=1`) and **Learn a column map** (`?learn=1`) open an own wizard inside Promotions & Funding | Type card in Import Centre | MIGRATE | Card in Import Centre; Plan templates buttons open `/admin/imports?template=cpor_historical_cases`; `?upload=1` / `?learn=1` redirect there |
| E2 | Entry, payments | Payments lens, nav **Payments**, case panel "Payment import wizard" and unlinked overlay rows open `payment-evidence-import` | Type card | MIGRATE | Same; Payments lens and nav open `/admin/imports?template=cpor_payment_evidence`; the route redirects (keeps `?code=`) |
| E3 | Type visibility | Both templates are `hidden` + `admin_only` (`template_definitions.py`); `/imports/templates` and `/imports/sources` hide them from everyone but admins, so a planner's old page showed "No active source" | Listed for every role; steward-only types are disabled for planners (N-0086) | CORRECT | API lists both CPOR types (and their default source) as Import Centre types for every signed-in role; definitions updated for fresh databases. The stored rows on `cip` are not written |
| E4 | Access | Upload/process admit planners (`PLANNER_UPLOAD_TEMPLATES`); historical map/validate/plan/apply are **ADMIN only** (N-0038, `cpor_historical_import.py` line 60); payment writes admit steward, planner, admin | Steward/admin per type | CORRECT | Historical writes admit admin, steward and planner (Warren 11 Dec). Every other type stays steward/admin |
| E5 | Access, finance | Decision names "finance"; no finance role exists (`finance_reviewer` → viewer, `core/security.py`) | — | BLOCKED | Needs Warren: give viewers CPOR imports, or add a role (role model change). Nothing granted to viewers |
| S1 | Steps | H: four clickable chips (Upload / Validate / Resolve entities / Apply). P: no steps | `Stepper`: Import type → Data provider → Template details → Import mode → Upload → Column mapping → Validate → Apply | MIGRATE | Stepper: Import type → Template details → Upload file → Column mapping → Validate & resolve → Apply. No provider (one default source, `requires_provider=false`) and no mode (always validate first, like DSI) |
| S2 | Template details | None; H shows "Profile: … column map is profile-driven" | Required / optional / accepted files / what happens | MIGRATE | Shared Template details step with CPOR "what happens" copy |
| U1 | Upload control | H/P: plain button + hidden file input + "Upload & validate" | `ImportFileUploadZone` (drag and drop) | MIGRATE | `ImportFileUploadZone` |
| U2 | Upload processing | H: `run_sync=false` then validate. P: `run_sync=true`, so parse + stage + resolve run inside the upload request | Upload stages; validate is async with progress | MIGRATE | Both upload with `run_sync=false`; validate after mapping |
| M1 | Column mapping | None. The stored mapping profile's aliases decide columns silently | `CanonicalColumnMappingPanel`, samples, required chips, saved before validate | MIGRATE | Mapping step with the shared panel. Headers and samples read from the job file through the existing parsers' header rules; the job's choice is saved on the job and used by the existing parser on validate. Existing CPOR routers gain `mapping-state` / `field-mapping` on the job (no new family) |
| M2 | Remap after validate | — | DSI can remap and re-validate | CORRECT (limit) | Mapping is editable until the first validate; after that it shows read-only and says to upload again. Re-validating with a new map would leave the old map's staging rows (staging keys are global, not per job) |
| M3 | Sheet roles | Which sheets are read is fixed in the profile by sheet name | DSI picks sheets per file | BLOCKED | Changing sheet roles writes the tenant-wide mapping profile. Needs Warren's call; recorded |
| M4 | Remembered mapping | Profile is the memory | DSI remembers per provider | BLOCKED | A job's mapping is not written back to the profile (same reason as M3) |
| V1 | Validate, historical | Async (`imports.process_job`), progress panel, bell task `cpor_historical_import` | Same bar | MIGRATE | Same endpoint and progress, inside the Import Centre |
| V2 | Validate, payments | Synchronous in the upload request; no progress; no bell | Async + progress + bell | MIGRATE | `/imports/jobs/{id}/process` (existing, async) + `ImportJobValidateProgressPanel` + bell registration |
| V3 | Validate failure | H: generic "Validation failed… retry upload". P: a parse failure left a failed job with no message | Job error summary shown | MIGRATE | Failed state shows the job's error summary and blocking errors |
| W1 | Steward, historical | `CporHistoricalImportJobResolutionSection` already composes the shared engine (S1 shell, S2 tabs, S3 filters + 300 ms search, S4 columns, S5–S7 drawer, S8 bulk, S9 plan, S12 pagination, S13 feedback) | `DsiImportJobResolutionSection` | MIGRATE | Moved (git mv, not copied) to `admin/imports/cpor/` as the importer's one section file (contract rule 5); mounted in the Import Centre. **Corrected 28 Dec 2026: this row was wrong.** The section used the shared parts, but not the shared actions: S8 bulk was only "Map selected to", there was no way to create a distributor, to ignore a name or to bring one back, and one bad name stopped a whole batch of new customers. See "Matching actions" below |
| W2 | Steward, payments | Bare MUI tabs, flat list cut at 40 rows, inline "Map" form, no drawer, no counts, no filters, no search, no selection | Shared engine S1–S13 | MIGRATE | `CporPaymentImportJobResolutionSection` composes `StewardWorkspaceViewportShell`, `StewardEntityTabsBar` (with counts), `StewardCandidateFilters` + debounced search, `ImportStewardCandidateWorkspace`, `StewardCandidateDrawer` + `StewardEvidenceSummary` + override search, `BulkSelectionToolbar` |
| W3 | S7 ranked suggestions, payments | Payment resolve is exact name/code only; candidates carry no suggestions | Ranked cards | BLOCKED | Needs a suggestion engine for payment tokens (new resolver). Drawer shows evidence + search-any-master override **Built 29 Dec 2026: ranked suggestions, see the last section** |
| W4 | S8 bulk, payments | None | Preview → apply with per-row errors | MIGRATE | Bulk map: preview dialog lists the tokens, apply runs the existing `map-token` per token and reports per-token errors **Built 29 Dec 2026: the bulk menu of CPOR cases** |
| W5 | S9 resolution plan, payments | None | Plan compute/apply | BLOCKED | No suggestions to plan from (W3); a payment plan engine is new backend **Built 29 Dec 2026: the CPOR cases plan, on payment rows** |
| W6 | S10 async apply, payments | `POST /payment-evidence/jobs/{id}/apply` writes in the request | Async apply + progress | BLOCKED | Needs a new worker task kind. Kept synchronous; the UI shows a running state and the result **Built 29 Dec 2026: `imports.cpor_payment_apply` in the worker, with progress** |
| W7 | Unlinked cases / shell | "Unlinked cases" tab → "Mark shell"; customer map has "also mark shell cases" checkbox | — (CPOR-specific) | MIGRATE | Third entity tab "Unlinked cases"; drawer action "Create shell case on apply"; checkbox kept in the customer drawer **Built 29 Dec 2026: replaced by the Cases tab. A new case is made only for ticked codes that no case fits** |
| W8 | Case ID focus | `payment-evidence-import?code=…` shows applied evidence for that case ID and filters tokens | — | MIGRATE | `?code=` is carried to the Import Centre; the payment step shows the applied evidence for that case ID and pre-fills the steward search |
| W9 | Resolution destination (D-066) | CPOR tokens are not in `/admin/mappings?workspace=resolve` | Contract rule 7 | BLOCKED | Adding CPOR entity types to the mappings workspace is its own unit; unchanged by this one |
| A1 | Apply, historical | Inline warning + Confirm, async apply, progress, "Apply finished… origin=historical_import" | Apply step, confirm, progress, load report | MIGRATE | Apply step: confirm dialog, same endpoint, progress panel, result |
| A2 | Apply result detail | Applied / blocked counts only | Load report | CORRECT | Lists each blocked case ID with its reasons (for example `native_collision`: a case created in CIP is never overwritten) |
| A3 | Apply, payments | One click "Apply evidence", no confirm in the UI | Confirm | MIGRATE | Confirm dialog with the row, case and shell counts |
| P1 | Task manager | H registers bell tasks; P none | Bell for validate/apply | MIGRATE | Both register |
| J1 | Import jobs grid / revisit | CPOR jobs appear in the grid; `?job=` does not reopen them | `?job=` reopens DSI/CST at the right step | MIGRATE | `?job=<id>` reopens a CPOR job at mapping, steward or apply |
| X1 | Errors | `safeDisplayError` alerts | Same + dismissable feedback | MIGRATE | Shared feedback in the sections |
| X2 | Empty states | H: "Upload and validate a CPOR historical workbook…"; P: "No unresolved customer tokens." | Workspace empty copy | MIGRATE | Workspace empty copy per tab |
| X3 | Copy | P: "profile maps tenant columns onto case ID…", "Template-driven export is not built". H: "origin=historical_import", "entity tokens are stewarded" | Plain words | CORRECT | Plain copy |
| X4 | CSV payments | Template accepts `.csv`; the payment parser opens files with openpyxl only | — | BLOCKED (UI corrected) | The upload control now offers workbook types only, so nobody can pick a CSV the parser cannot read. Reading CSV is a parser change; the template row on `cip` still lists `.csv` |
| X5 | Payment apply | Every payment apply raised `UnboundLocalError` (a function-local re-import shadowed `CporPaymentEvidence`); pre-existing on `main` | Apply writes | CORRECT | Fixed; regression test on cip_test |
| X6 | Historical job note | A later successful apply left the earlier "N case(s) blocked; 0 applied" note in the jobs grid | Note matches the last apply | CORRECT | The note is written from each apply's own counts |
| X7 | Learn a column map | Plan templates had a separate **Learn a column map** button | Mapping step per job | CORRECT | Button removed; `?learn=1` redirects to the Import Centre type, where the mapping step does this job by job (see M4 for remembering it) |
| X8 | Payment amounts | Payment candidates carried no amount | Evidence shows value | CORRECT | `amount_total` per token in all three candidate branches; shown in the grid and drawer |
| W10 | Payment S14 stable IDs | Payment candidates have no persisted surrogate ID (historical has one, Unit C) | Stable row IDs | BLOCKED | Needs a table (schema change). Rows key on the token for now **Built 29 Dec 2026: payments use the same stored IDs as CPOR cases; no schema change was needed** |
| F1 | Planner case reads "ready" | Validate flags only `origin == "native"`; a planner case (`proposed_by_cip`) with the same case ID reads ready until Apply blocks it (`native_collision`) | Collision shown at validate | BLOCKED (finding) | Apply is safe (proven on cip_test: workflow unchanged). Showing it at validate changes the validate rules; recorded |
| F2 | Live configuration | The live tenant profile has no `cpor_channels` and no `profit_reservation_margins` | — | BLOCKED (config) | Historical apply reports "no CPOR channels are set up (Settings)" per case until channels are set in Settings. Not changed on `cip` |

Closed in commits `b186053f` (API), `db5ee84f` (web) and `ee437c3d` (payment apply, job note,
refresh after async runs, copy). BLOCKED rows are BACKLOG-307.

## Matching actions compared (28 Dec 2026)

Rendered on `cip_test` with the same names in a DSI, a shipment and a CPOR cases job, at 1280x800 and 390x844. "Before" is the CPOR screen at `a6680a1a`.

| Action or state | DSI | Shipments | CPOR before | Mark | CPOR now |
|---|---|---|---|---|---|
| Map one name | Drawer | Drawer | Drawer | - | Row, drawer |
| Map several to one record | Bulk menu | Bulk form | Own bar, separate mode | BUILD | Bulk menu |
| Create a customer | Drawer, bulk | Drawer, bulk | Own dialog, all or nothing | BUILD | Row, drawer, bulk |
| Create a distributor | Drawer, bulk | No | No | BUILD | Row, drawer, bulk; same name checks as DSI |
| Change the name of a new record | Bulk | Bulk | No | BUILD | Row, drawer, bulk |
| Region, channel, tier, preferred distributor, notes on a new customer | Yes | Partly | No | BUILD | Yes |
| Distributor code, confirm a placeholder name | Yes | No | No | BUILD | Yes |
| One bad name does not stop the batch | Yes | Yes | No | BUILD | Yes, with the reason per name |
| Map to the existing record from a create | No | No | No | BUILD | In the preview and in the result |
| Ignore | Drawer, bulk | Drawer, bulk | Server code only, products only, never called | BUILD | Row, drawer, bulk; all three kinds |
| See what an ignore leaves out | No | No | No | BUILD | Rows, cases, units, support, and which cases do not load |
| Bring an ignored name back | No | No | No | BUILD | One or several |
| Preview, confirm, result per name | Yes | Yes | Map only | BUILD | Every action |
| Actions stay when the form is open | No, the toolbar changes | No | No | BUILD | Yes |
| Remember a distributor name | Alias on map | Alias on map | Customers only | BUILD | Customers and distributors, only when ticked |
| Names as CSV | Yes | No | No | BUILD | Yes |
| Map only the ready rows, all or ticked | Yes | Yes | Yes | - | Unchanged |
| Review suggestions, versions per customer and period, group undo | No | No | Yes | - | Kept, CPOR only |
| Set a person's match back to open | No | No | No | BUILD | "Matched names": one or several, all three kinds (`dccc4833`) |
| Warning when several products share the name | No | No | No | BUILD | Drawer, search and Bulk map (`dccc4833`) |
| Mark Open Channel | Yes | Special category | No | NOT NEEDED | Open Channel is an ordinary customer record in CPOR; map to it |
| Special category | No | Yes | No | NOT NEEDED | Ignore with a note does this |
| Suggested region, fallback channel | Yes | No | No | NOT NEEDED | CPOR files carry no region evidence |
| Raw token override | Yes | No | No | NOT NEEDED | One CPOR row is one exact name |
| Remember a product name for every import | Yes | No | No | NOT NEEDED | Which version a name means depends on customer and dates; choices carry over to the next job |
| Duplicate and strategic customer hints | Yes | Partly | No | NOT NEEDED | The create check finds an existing name and offers it |

Nothing is BLOCKED. `matchingActionParity.test.tsx` fails when a matching screen loses an action or gains one that is not written down.

## Payments matching compared (29 Dec 2026)

Read from the code of the four screens and seen on `cip_test` at 1280x800 and 390x844. "Payments before" is the screen at `6a1a0d40`. The test `matchingActionParity.test.tsx` fails when a screen, or its drawer, lacks a map, create, new case or ignore action it should have; `CporPaymentImportJobResolutionSection.test.tsx` covers the other actions.

**One name (row and drawer)**

| Action or state | CPOR cases | DSI | Payments before | Mark | Payments now |
|---|---|---|---|---|---|
| Map to a customer or distributor | Row, drawer | Drawer | Drawer | BUILD (row) | Row, drawer |
| Map to a case | - | - | No | BUILD | Row, drawer |
| Ranked suggestions with High, Medium, Low and the reason | Yes | Yes | No | BUILD | Yes; approved names of other imports and the linked cases are evidence |
| Create a provisional customer | Row, drawer | Drawer | No | BUILD | Row, drawer |
| Create a provisional distributor | Row, drawer | Drawer | No | BUILD | Row, drawer |
| New case for a code | - | - | "Mark shell", for any code | BUILD | Only when no case fits, only for ticked codes |
| Ignore | Row, drawer | Drawer | No | BUILD | Row, drawer, also for case codes |
| Bring back | Yes | No | No | BUILD | Yes |
| Undo a match | Matched names | No | No | BUILD | Matched names |
| Both cases shown when two fit | - | - | No, no case was given | BUILD | Yes |
| What the payments of a code are about (customer, dates, amount) | - | - | No | BUILD | Row and drawer |
| Search any record | Yes | Yes | Yes | - | Yes, also cases |
| Map to a product, product versions, shared names | Yes | Product only | No | NOT NEEDED | A payment row names no product |
| Mark Open Channel | No | Drawer, bulk | No | NOT NEEDED | It is an ordinary customer record; map to it |
| Duplicate names: "same entity" and "different entity" | No | Drawer | No | NOT NEEDED | Tick the names and map them together. The create check finds a name that exists |
| Raw token override | No | Drawer (product) | No | NOT NEEDED | One payment name is one exact name |

**Several names (toolbar and menu)**

| Action or state | CPOR cases | DSI | Payments before | Mark | Payments now |
|---|---|---|---|---|---|
| Map ticked names to one record | Yes | Yes | Customer and distributor, one request per name | BUILD | One request, all three kinds |
| Create provisional records for ticked names | Yes | Yes | No | BUILD | Yes; a name that exists or is not valid is skipped with its reason |
| Ignore ticked names | Yes | Yes | No | BUILD | Yes |
| New cases for ticked codes | - | - | One by one | BUILD | Yes; asks for the channel when there are several |
| Preview, confirm, result per name | Yes | Yes | Map only | BUILD | Every action |
| Rows and amounts left out, before an ignore | Units and support | No | No | BUILD | Payments and amount per currency, and how many are in CIP already |
| Select visible ready, Apply selected ready, Apply all ready | Yes | Yes | No | BUILD | Yes |
| Review suggestions in one step | Yes | No | No | BUILD | Yes, Medium first, "Tick all Medium names" |
| Bring back and undo several | Yes | No | No | BUILD | Yes |
| Names as CSV | Yes | Products only | No | BUILD | Yes, one amount column per currency |
| Filter by plan class, search | Yes | Yes | Search on the page | BUILD | Yes; the search covers the whole tab |
| Counts per tab, progress, old list refused | Yes | Yes | Counts only | BUILD | Yes |
| Every row of the file accounted for | Yes | Load report | No | BUILD | Before and after apply, per currency |
| Apply in the background | Yes | Yes | No, in the request | BUILD | Yes |
| Names wait for a person who may create (planner) | Yes | Yes | - | BUILD | Yes: a planner matches, a steward creates |
| Region, suggested region, fallback channel | Region | Yes | No | NOT NEEDED | Payment files have no region or channel evidence. Region can be set in the create form |
| Re-run validation on the server | No | Yes | No | NOT NEEDED | Each save already refreshes suggestions and counts |
| Dependency nudge (map the distributor first) | No | Yes | No | NOT NEEDED | No payment name waits for another name |

**Case link of payments that are in CIP**

| Action or state | Payments before | Mark | Payments now |
|---|---|---|---|
| Find the case by an exact code | Only during the import of the payment | BUILD | Also later |
| Find the case by a part of a combined code | No | BUILD | Yes |
| Show payments that have a case now, per currency | No | BUILD | Payments screen, and after a historical case import |
| Link them after a preview, with one button | No | BUILD | Yes; two cases that fit wait for a choice |
| Move from a new empty case to the real one | No | BUILD | Same preview |
| Paid and owed per customer of a case | No | BUILD | Case page |
| Undo a link | No | BLOCKED | Not asked for. Each link keeps its rule, batch and previous case, so it can be built without a migration |

Nothing else is BLOCKED.

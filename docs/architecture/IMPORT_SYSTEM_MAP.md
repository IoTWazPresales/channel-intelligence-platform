# CIP import system

## 1. Stage × importer matrix

ASSERTED — source snapshot **b5a5db5c** on **fix/cst-upload-async-20261206**. File and symbol links below refer to that snapshot. Each table follows a single entry path. The JSON contains the same stages, including explicit absence assertions. A source key or an upsert alone does not establish historical supersession.

ASSERTED — refreshed the supplied 37918d4e graph in place by file ID. Of 73 app paths in the Git delta, 71 fall within the original inventory. Alembic migrations and generated next-env.d.ts fall outside it. Unchanged file inventories come from the supplied map. Graph edges and copy scores are static approximations.

### Sell-through, single customer

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | Workbook per job. Archived file can be retried. [`imports:cst_batch_create_jobs L1549`](../../apps/api/app/api/v1/endpoints/imports.py#L1549), [`cst_layouts:create_customer_upload_jobs L1021`](../../apps/api/app/services/imports/cst_layouts.py#L1021), [`imports:cst_retry_archived_workbook L1651`](../../apps/api/app/api/v1/endpoints/imports.py#L1651) |
| Workbook reader and mode | Preview in child process. Flat parser uses pandas CSV or ExcelFile with per-extension engine, object-valued sheets, bounded rows in sniff mode. [`cst_file_preview:read_in_child L129`](../../apps/api/app/services/imports/cst_file_preview.py#L129), [`customer_sell_through_flat:_read_workbook_sheets L369`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L369), [`customer_sell_through_flat:_excel_engine_for_filename L359`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L359) |
| Sheet and header selection | Preview and full parser score header rows and select sheets. [`cst_layouts:sniff_preview L395`](../../apps/api/app/services/imports/cst_layouts.py#L395), [`customer_sell_through_flat:_select_sheet_with_header L521`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L521), [`customer_sell_through_flat:_detect_header_row L344`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L344) |
| Column mapping and layout memory | Feed-owned signature and persisted field decisions. [`cst_layouts:find_matching_layout L669`](../../apps/api/app/services/imports/cst_layouts.py#L669), [`cst_layouts:save_layout L709`](../../apps/api/app/services/imports/cst_layouts.py#L709), [`customer_sell_through:_build_parse_mapping L661`](../../apps/api/app/services/imports/customer_sell_through.py#L661) |
| Parse and normalise | Dispatch by structure; flat, pivoted, multi-sheet, MTD delta and wide extract. [`customer_sell_through:process_customer_sell_through L2013`](../../apps/api/app/services/imports/customer_sell_through.py#L2013), [`customer_sell_through_flat:parse_flat_report L906`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L906), [`customer_sell_through_pivoted:parse_pivoted_report L211`](../../apps/api/app/services/imports/parsers/customer_sell_through_pivoted.py#L211), [`customer_sell_through_multi_sheet:parse_multi_sheet_report L116`](../../apps/api/app/services/imports/parsers/customer_sell_through_multi_sheet.py#L116), [`customer_sell_through_mtd_delta:parse_mtd_delta_report L105`](../../apps/api/app/services/imports/parsers/customer_sell_through_mtd_delta.py#L105), [`customer_sell_through_wide_extract:parse_wide_extract_report L70`](../../apps/api/app/services/imports/parsers/customer_sell_through_wide_extract.py#L70) |
| Staging write | Per-line ORM add in both staging loops. [`customer_sell_through:_ingest_parse_result L1155`](../../apps/api/app/services/imports/customer_sell_through.py#L1155), [`customer_sell_through:_handle_flat L1734`](../../apps/api/app/services/imports/customer_sell_through.py#L1734) |
| Product resolution | Row identifiers and older layouts use D-068 and customer memory. [`customer_sell_through:resolve_line_product L533`](../../apps/api/app/services/imports/customer_sell_through.py#L533), [`customer_sell_through:older_column_match L378`](../../apps/api/app/services/imports/customer_sell_through.py#L378), [`product_resolution_standard:resolve_product_by_identifiers L482`](../../apps/api/app/services/imports/product_resolution_standard.py#L482), [`product_resolution_standard:apply_customer_memory L674`](../../apps/api/app/services/imports/product_resolution_standard.py#L674) |
| Customer resolution | Fixed job owner. [`customer_sell_through:resolve_customer_id_for_job L216`](../../apps/api/app/services/imports/customer_sell_through.py#L216) |
| Location resolution | Customer-scoped location lookup and decision cache. [`customer_sell_through:_handle_flat L1686`](../../apps/api/app/services/imports/customer_sell_through.py#L1686), [`cst_candidate_suggestions:suggest_cst_location_token L317`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L317) |
| Candidates and suggestions | Accumulate entity candidates and enrich evidence. [`cst_mapping_candidates:upsert_cst_mapping_candidates L308`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L308), [`cst_candidate_suggestions:build_cst_suggestions_for_candidate L401`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L401) |
| Compute resolution plan | Compute wrapper and plan builder. [`cst_resolution_plan_compute_sync:run_cst_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L14), [`cst_resolution_plan:build_cst_resolution_plan_sync L74`](../../apps/api/app/services/imports/cst_resolution_plan.py#L74) |
| Apply resolution plan | Bulk orchestrator. [`cst_resolution_plan_apply_sync:run_cst_resolution_plan_apply_orchestrator L46`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L46) |
| Enqueue resolution plan | Celery or development fallback. [`cst_resolution_plan_enqueue:enqueue_cst_resolution_plan_task L62`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L62) |
| Steward UI | Product, location and customer review. [`CstImportJobResolutionSection:CstImportJobResolutionSection L202`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L202) |
| Apply and fact write | Group by source key, chunked fact upsert. [`customer_sell_through_apply:group_cst_fact_rows L244`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L244), [`customer_sell_through_apply:apply_customer_sellthrough_staging L653`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L653) |
| Supersession or replacement | Figure-level ownership and restatements. [`customer_sell_through_supersede:record_same_key_replacements L220`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L220), [`customer_sell_through_supersede:supersede_restated_rows L357`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L357) |
| Progress and background work | Background upload and apply. [`imports:_dispatch_cst_upload_job L1503`](../../apps/api/app/api/v1/endpoints/imports.py#L1503), [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`tasks:cst_apply_task L170`](../../apps/api/app/worker/tasks.py#L170) |

ASSERTED — no separate implementation located for Distributor resolution.

### Sell-through, group or ad hoc

Entry route `/admin/imports`. [`CstBulkUploadDialog:CstBulkUploadDialog L320`](../../apps/web/src/app/%28app%29/admin/imports/CstBulkUploadDialog.tsx#L320), [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Group feed selector and file upload. [`CstBulkUploadDialog:CstBulkUploadDialog L320`](../../apps/web/src/app/%28app%29/admin/imports/CstBulkUploadDialog.tsx#L320), [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | Workbook per job. Archived file can be retried. [`imports:cst_batch_create_jobs L1549`](../../apps/api/app/api/v1/endpoints/imports.py#L1549), [`cst_layouts:create_customer_upload_jobs L1021`](../../apps/api/app/services/imports/cst_layouts.py#L1021), [`imports:cst_retry_archived_workbook L1651`](../../apps/api/app/api/v1/endpoints/imports.py#L1651) |
| Workbook reader and mode | Preview in child process. Flat parser uses pandas CSV or ExcelFile with per-extension engine, object-valued sheets, bounded rows in sniff mode. [`cst_file_preview:read_in_child L129`](../../apps/api/app/services/imports/cst_file_preview.py#L129), [`customer_sell_through_flat:_read_workbook_sheets L369`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L369), [`customer_sell_through_flat:_excel_engine_for_filename L359`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L359) |
| Sheet and header selection | Preview and full parser score header rows and select sheets. [`cst_layouts:sniff_preview L395`](../../apps/api/app/services/imports/cst_layouts.py#L395), [`customer_sell_through_flat:_select_sheet_with_header L521`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L521), [`customer_sell_through_flat:_detect_header_row L344`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L344) |
| Column mapping and layout memory | Feed-owned signature and persisted field decisions. [`cst_layouts:find_matching_layout L669`](../../apps/api/app/services/imports/cst_layouts.py#L669), [`cst_layouts:save_layout L709`](../../apps/api/app/services/imports/cst_layouts.py#L709), [`customer_sell_through:_build_parse_mapping L661`](../../apps/api/app/services/imports/customer_sell_through.py#L661) |
| Parse and normalise | Flat group workbook, one job per file. [`customer_sell_through:_handle_flat L1333`](../../apps/api/app/services/imports/customer_sell_through.py#L1333), [`customer_sell_through_flat:parse_flat_report L906`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L906) |
| Staging write | Per-line ORM add after customer partitioning. [`customer_sell_through:_handle_flat L1734`](../../apps/api/app/services/imports/customer_sell_through.py#L1734) |
| Product resolution | Row identifiers and older layouts use D-068 and customer memory. [`customer_sell_through:resolve_line_product L533`](../../apps/api/app/services/imports/customer_sell_through.py#L533), [`customer_sell_through:older_column_match L378`](../../apps/api/app/services/imports/customer_sell_through.py#L378), [`product_resolution_standard:resolve_product_by_identifiers L482`](../../apps/api/app/services/imports/product_resolution_standard.py#L482), [`product_resolution_standard:apply_customer_memory L674`](../../apps/api/app/services/imports/product_resolution_standard.py#L674) |
| Customer resolution | Resolve row token by approved feed aliases; hold unassigned rows. [`customer_sell_through:_handle_flat L1427`](../../apps/api/app/services/imports/customer_sell_through.py#L1427), [`cst_feed_customers:approved_customer_ids L52`](../../apps/api/app/services/imports/cst_feed_customers.py#L52), [`cst_mapping_candidates:job_customer_decisions L627`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L627) |
| Location resolution | Customer-scoped location lookup and decision cache. [`customer_sell_through:_handle_flat L1686`](../../apps/api/app/services/imports/customer_sell_through.py#L1686), [`cst_candidate_suggestions:suggest_cst_location_token L317`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L317) |
| Candidates and suggestions | Accumulate entity candidates and enrich evidence. [`cst_mapping_candidates:upsert_cst_mapping_candidates L308`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L308), [`cst_candidate_suggestions:build_cst_suggestions_for_candidate L401`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L401) |
| Compute resolution plan | Compute wrapper and plan builder. [`cst_resolution_plan_compute_sync:run_cst_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L14), [`cst_resolution_plan:build_cst_resolution_plan_sync L74`](../../apps/api/app/services/imports/cst_resolution_plan.py#L74) |
| Apply resolution plan | Bulk orchestrator. [`cst_resolution_plan_apply_sync:run_cst_resolution_plan_apply_orchestrator L46`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L46) |
| Enqueue resolution plan | Celery or development fallback. [`cst_resolution_plan_enqueue:enqueue_cst_resolution_plan_task L62`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L62) |
| Steward UI | Product, location and customer review. [`CstImportJobResolutionSection:CstImportJobResolutionSection L202`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L202) |
| Apply and fact write | Group by source key, chunked fact upsert. [`customer_sell_through_apply:group_cst_fact_rows L244`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L244), [`customer_sell_through_apply:apply_customer_sellthrough_staging L653`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L653) |
| Supersession or replacement | Figure-level ownership and restatements. [`customer_sell_through_supersede:record_same_key_replacements L220`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L220), [`customer_sell_through_supersede:supersede_restated_rows L357`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L357) |
| Progress and background work | Background upload and apply. [`imports:_dispatch_cst_upload_job L1503`](../../apps/api/app/api/v1/endpoints/imports.py#L1503), [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`tasks:cst_apply_task L170`](../../apps/api/app/worker/tasks.py#L170) |

ASSERTED — no separate implementation located for Distributor resolution.

### Distributor sales and inventory

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | Single or batch file-backed jobs. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`dsi_batch:create_dsi_batch_job_sync L138`](../../apps/api/app/services/imports/dsi_batch.py#L138) |
| Workbook reader and mode | Pandas ExcelFile per extension or CSV; sheet frames and optional row override. [`dsi_workbook:load_dsi_workbook_sheet_frames L427`](../../apps/api/app/services/imports/dsi_workbook.py#L427), [`dsi_workbook:_excel_engine_for_filename L417`](../../apps/api/app/services/imports/dsi_workbook.py#L417) |
| Sheet and header selection | Scored header and per-sheet override. [`dsi_workbook:_detect_header_row L218`](../../apps/api/app/services/imports/dsi_workbook.py#L218), [`dsi_workbook:_framed_sheet_read_excel L371`](../../apps/api/app/services/imports/dsi_workbook.py#L371) |
| Column mapping and layout memory | Template aliases, identifier samples and saved mapping. [`dsi_mapping_workflow:build_initial_dsi_field_mapping L670`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L670), [`dsi_mapping_workflow:merge_dsi_mapping_memory L784`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L784) |
| Parse and normalise | Canonical row projection. [`distributor_sales_inventory:_build_mapped_canonical_at_index L1665`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1665) |
| Staging write | Buffered dictionaries and chunk commits. [`distributor_sales_inventory:_flush_dsi_staging_batch L1758`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1758), [`distributor_sales_inventory:_commit_dsi_validate_chunk L1836`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1836) |
| Product resolution | Cached index and shipment disambiguation. [`distributor_sales_inventory:_resolve_product L951`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L951), [`distributor_sales_inventory:_shipment_disambiguate_product_id L902`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L902) |
| Customer resolution | Cached names and aliases. [`distributor_sales_inventory:_resolve_customer_from_cache L1474`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1474) |
| Location resolution | Region/channel evidence (geography). [`dsi_geo_resolution_cache:resolve_source_geo_from_ctx_cached L175`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L175) |
| Distributor resolution | Strict and cached distributor lookup. [`distributor_sales_inventory:_resolve_distributor_strict_from_cache L1245`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1245) |
| Candidates and suggestions | Grouped candidate list and plan inputs. [`dsi_mapping_candidates_list:list_dsi_mapping_candidates_sync L104`](../../apps/api/app/services/imports/dsi_mapping_candidates_list.py#L104), [`dsi_resolution_plan_compute_sync:run_dsi_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14) |
| Compute resolution plan | Worker compute. [`dsi_resolution_plan_compute_sync:run_dsi_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14) |
| Apply resolution plan | Bulk plan orchestration. [`dsi_resolution_plan_apply_sync:run_dsi_resolution_plan_apply_orchestrator L229`](../../apps/api/app/services/imports/dsi_resolution_plan_apply_sync.py#L229) |
| Enqueue resolution plan | Separate compute and apply calls. [`dsi_resolution_plan_enqueue:enqueue_dsi_resolution_plan_compute L152`](../../apps/api/app/services/imports/dsi_resolution_plan_enqueue.py#L152), [`dsi_resolution_plan_enqueue:enqueue_dsi_resolution_plan_apply L77`](../../apps/api/app/services/imports/dsi_resolution_plan_enqueue.py#L77) |
| Steward UI | Import-centre resolution section. [`DsiImportJobResolutionSection:DsiImportJobResolutionSection L80`](../../apps/web/src/app/%28app%29/admin/imports/DsiImportJobResolutionSection.tsx#L80) |
| Apply and fact write | Staging to DSI facts. [`dsi_apply_sync:run_dsi_apply_sync L36`](../../apps/api/app/services/imports/dsi_apply_sync.py#L36), [`distributor_sales_inventory:upsert_dsi_facts_for_staging_job L3926`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L3926) |
| Supersession or replacement | Prefetch and compare prior figures by source key. [`dsi_line_supersede:before_write L83`](../../apps/api/app/services/imports/dsi_line_supersede.py#L83) |
| Progress and background work | Job progress, worker apply and validate heartbeat. [`imports:get_dsi_job_progress L1979`](../../apps/api/app/api/v1/endpoints/imports.py#L1979), [`distributor_sales_inventory:_commit_dsi_validate_heartbeat L1800`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1800), [`tasks:dsi_apply_task L446`](../../apps/api/app/worker/tasks.py#L446) |

### Shipment evidence

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | CSV dataframe or openpyxl streaming cached values to dataframe. [`shipment_evidence_import:_load_frames_for_job L1197`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1197), [`shipment_evidence_import:_load_frames_for_job L1215`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1215) |
| Sheet and header selection | Remembered sheets and per-sheet header interpretation. [`shipment_evidence_import:_openpyxl_sheet_to_dataframe L1134`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1134), [`shipment_evidence_import:selected_sheets_for_job L1188`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1188) |
| Column mapping and layout memory | Header aliases and source memory. [`shipment_field_mapping:build_initial_shipment_field_mapping L332`](../../apps/api/app/services/imports/shipment_field_mapping.py#L332), [`shipment_field_mapping:merge_shipment_mapping_memory L186`](../../apps/api/app/services/imports/shipment_field_mapping.py#L186) |
| Parse and normalise | Report type and common fields. [`shipment_evidence_report_detect:detect_report_type L28`](../../apps/api/app/services/imports/shipment_evidence_report_detect.py#L28), [`shipment_evidence_import:_extract_common L174`](../../apps/api/app/services/imports/shipment_evidence_import.py#L174) |
| Staging write | Buffered conflict-aware upsert and error fallback. [`shipment_evidence_import:_flush_shipment_line_batch L1001`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1001) |
| Product resolution | Evidence identifiers and date. [`shipment_evidence_import:resolve_product_for_evidence L389`](../../apps/api/app/services/imports/shipment_evidence_import.py#L389) |
| Customer resolution | Token and approved aliases. [`shipment_resolved_entities:resolve_shipment_customer_id_from_token L41`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L41) |
| Distributor resolution | Evidence and line resolver. [`shipment_evidence_import:resolve_distributor_for_evidence L434`](../../apps/api/app/services/imports/shipment_evidence_import.py#L434), [`shipment_resolved_entities:resolve_shipment_distributor_id_from_line L65`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L65) |
| Candidates and suggestions | Rebuild grouped customer and distributor candidates. [`shipment_evidence_import:_rebuild_shipment_customer_candidates L725`](../../apps/api/app/services/imports/shipment_evidence_import.py#L725), [`shipment_evidence_import:_rebuild_shipment_distributor_candidates L507`](../../apps/api/app/services/imports/shipment_evidence_import.py#L507), [`shipment_mapping_candidates_list:list_shipment_mapping_candidates_sync L128`](../../apps/api/app/services/imports/shipment_mapping_candidates_list.py#L128) |
| Compute resolution plan | Effective shipment plan. [`shipment_resolution_plan_compute_sync:run_shipment_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/shipment_resolution_plan_compute_sync.py#L14), [`shipment_resolution_plan:build_shipment_resolution_plan_effective_sync L476`](../../apps/api/app/services/imports/shipment_resolution_plan.py#L476) |
| Apply resolution plan | Bulk plan orchestration. [`shipment_resolution_plan_apply_sync:run_shipment_resolution_plan_apply_orchestrator L44`](../../apps/api/app/services/imports/shipment_resolution_plan_apply_sync.py#L44) |
| Enqueue resolution plan | Shipment bulk task dispatcher. [`shipment_bulk_steward_enqueue:enqueue_shipment_bulk_task L165`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L165) |
| Steward UI | Shipment resolution section. [`ShipmentImportJobResolutionSection:ShipmentImportJobResolutionSection L108`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L108) |
| Apply and fact write | Open order and shipped facts. [`shipment_apply_sync:run_shipment_apply_sync L154`](../../apps/api/app/services/imports/shipment_apply_sync.py#L154), [`shipment_inbound_facts:upsert_inbound_shipment_facts_for_job L463`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L463) |
| Supersession or replacement | Conflict updates and orphaned source-line cleanup. [`shipment_evidence_import:_purge_orphan_shipment_evidence_lines L984`](../../apps/api/app/services/imports/shipment_evidence_import.py#L984), [`shipment_inbound_facts:_upsert_shipped_chunk L319`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L319) |
| Progress and background work | Apply task and phases. [`tasks:shipment_apply_task L127`](../../apps/api/app/worker/tasks.py#L127), [`shipment_apply_sync:run_shipment_apply_sync L154`](../../apps/api/app/services/imports/shipment_apply_sync.py#L154) |

ASSERTED — no separate implementation located for Location resolution.

### Historical line-up

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV or openpyxl all sheets, header=None. [`historical_lineup:parse_historical_workbook L273`](../../apps/api/app/services/imports/historical_lineup.py#L273) |
| Sheet and header selection | Score rows and build header map. [`historical_lineup:_detect_header_row L247`](../../apps/api/app/services/imports/historical_lineup.py#L247) |
| Column mapping and layout memory | Header map and override. [`historical_lineup:_build_header_map L144`](../../apps/api/app/services/imports/historical_lineup.py#L144) |
| Parse and normalise | Extract row tokens. [`historical_lineup:_extract_row_tokens L238`](../../apps/api/app/services/imports/historical_lineup.py#L238) |
| Staging write | ORM header and line records. [`historical_lineup:process_historical_lineup_import L556`](../../apps/api/app/services/imports/historical_lineup.py#L556), [`historical_lineup:process_historical_lineup_import L806`](../../apps/api/app/services/imports/historical_lineup.py#L806) |
| Product resolution | Prefetched SKU, part and model maps. [`historical_lineup:process_historical_lineup_import L677`](../../apps/api/app/services/imports/historical_lineup.py#L677) |
| Customer resolution | Code/name index. [`historical_lineup:process_historical_lineup_import L582`](../../apps/api/app/services/imports/historical_lineup.py#L582) |
| Distributor resolution | Code/name index. [`historical_lineup:process_historical_lineup_import L631`](../../apps/api/app/services/imports/historical_lineup.py#L631) |
| Apply and fact write | History and row results. [`historical_lineup:process_historical_lineup_import L453`](../../apps/api/app/services/imports/historical_lineup.py#L453) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Location resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### Current line-up

Entry route `/commercial-planner`. [`page:CommercialPlannerPageInner L2265`](../../apps/web/src/app/%28app%29/commercial-planner/page.tsx#L2265), [`CurrentLineupSection:RetryParseDialog L2516`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2516), [`CurrentLineupSection:RetryParseDialog L2547`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2547)

| Stage | Implementation and source |
|---|---|
| Entry page | Planner case preview and apply. [`page:CommercialPlannerPageInner L2265`](../../apps/web/src/app/%28app%29/commercial-planner/page.tsx#L2265), [`CurrentLineupSection:RetryParseDialog L2516`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2516), [`CurrentLineupSection:RetryParseDialog L2547`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2547) |
| Upload and storage | Case workbook with asynchronous dispatch. [`lineup_parse_api:execute_lineup_parse_upload L24`](../../apps/api/app/services/commercial_planner/lineup_parse_api.py#L24), [`lineup_parse_dispatch:prepare_lineup_parse_import_job_sync L60`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L60) |
| Workbook reader and mode | Pandas ExcelFile on selected sheet or raw CSV header=None. [`lineup_case_parser:_load_df L144`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L144) |
| Sheet and header selection | Score header in selected frame. [`lineup_case_parser:_find_header_row L134`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L134) |
| Column mapping and layout memory | Header to row fields. [`lineup_case_parser:_parse_file_to_row_dicts L256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) |
| Parse and normalise | Extract, price and validate case lines. [`lineup_case_parser:_parse_file_to_row_dicts L256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) |
| Staging write | Per-line case staging ORM. [`lineup_case_parser:parse_current_lineup_file L736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) |
| Product resolution | Prebuilt product lookup. [`lineup_case_parser:_parse_file_to_row_dicts L322`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L322) |
| Customer resolution | Token and alias resolution. [`lineup_case_parser:_parse_file_to_row_dicts L334`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L334) |
| Distributor resolution | Prebuilt distributor map. [`lineup_case_parser:_build_distributor_map L180`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L180) |
| Candidates and suggestions | Collect tokens for workbench. [`lineup_entity_resolution:collect_entity_resolution_candidates L179`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L179) |
| Apply resolution plan | Workbench entity decisions. [`lineup_entity_resolution:apply_entity_resolutions L339`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L339) |
| Steward UI | Planner workbench. [`CurrentLineupSection:CurrentLineupSection L2928`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2928), [`commercial_planner:post_lineup_entity_resolutions_apply L2650`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L2650) |
| Apply and fact write | Persist case lines, optional sync to plan. [`lineup_case_parser:parse_current_lineup_file L504`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L504), [`commercial_planner:sync_lineup_case_to_plan L4507`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L4507) |
| Supersession or replacement | Case replacement decision. [`lineup_case_supersession:decide_replacement_supersession L117`](../../apps/api/app/services/commercial_planner/lineup_case_supersession.py#L117) |
| Progress and background work | Worker parse and slot. [`lineup_parse_dispatch:enqueue_lineup_parse_sync L97`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L97), [`tasks:commercial_planner_lineup_parse_task L768`](../../apps/api/app/worker/tasks.py#L768) |

ASSERTED — no separate implementation located for Location resolution, Compute resolution plan, Enqueue resolution plan.

### Unified line-up

Entry route `/admin/imports`. [`page:AdminImportsPageContent L3079`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3079)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre dialog. [`page:AdminImportsPageContent L3079`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3079) |
| Upload and storage | Create case and dispatch a parse. [`unified_lineup_import:dispatch_unified_lineup_import L32`](../../apps/api/app/services/commercial_planner/unified_lineup_import.py#L32) |
| Workbook reader and mode | Pandas ExcelFile on selected sheet or raw CSV header=None. [`lineup_case_parser:_load_df L144`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L144) |
| Sheet and header selection | Score header in selected frame. [`lineup_case_parser:_find_header_row L134`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L134) |
| Column mapping and layout memory | Header to row fields. [`lineup_case_parser:_parse_file_to_row_dicts L256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) |
| Parse and normalise | Extract, price and validate case lines. [`lineup_case_parser:_parse_file_to_row_dicts L256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) |
| Staging write | Per-line case staging ORM. [`lineup_case_parser:parse_current_lineup_file L736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) |
| Product resolution | Prebuilt product lookup. [`lineup_case_parser:_parse_file_to_row_dicts L322`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L322) |
| Customer resolution | Token and alias resolution. [`lineup_case_parser:_parse_file_to_row_dicts L334`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L334) |
| Distributor resolution | Prebuilt distributor map. [`lineup_case_parser:_build_distributor_map L180`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L180) |
| Candidates and suggestions | Collect tokens for workbench. [`lineup_entity_resolution:collect_entity_resolution_candidates L179`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L179) |
| Apply resolution plan | Workbench entity decisions. [`lineup_entity_resolution:apply_entity_resolutions L339`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L339) |
| Steward UI | Planner workbench. [`CurrentLineupSection:CurrentLineupSection L2928`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2928), [`commercial_planner:post_lineup_entity_resolutions_apply L2650`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L2650) |
| Apply and fact write | Persist case lines, optional sync to plan. [`lineup_case_parser:parse_current_lineup_file L504`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L504), [`commercial_planner:sync_lineup_case_to_plan L4507`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L4507) |
| Supersession or replacement | Case replacement decision. [`lineup_case_supersession:decide_replacement_supersession L117`](../../apps/api/app/services/commercial_planner/lineup_case_supersession.py#L117) |
| Progress and background work | Worker parse and slot. [`lineup_parse_dispatch:enqueue_lineup_parse_sync L97`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L97), [`tasks:commercial_planner_lineup_parse_task L768`](../../apps/api/app/worker/tasks.py#L768) |

ASSERTED — no separate implementation located for Location resolution, Compute resolution plan, Enqueue resolution plan.

### Bulk line-up backfill

Entry route `/admin/imports`. [`page:AdminImportsPageContent L3122`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3122)

| Stage | Implementation and source |
|---|---|
| Entry page | Backfill dialog. [`page:AdminImportsPageContent L3122`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3122) |
| Upload and storage | Multi-file preview session. [`commercial_planner:bulk_lineup_backfill_preview L4019`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L4019), [`lineup_bulk_backfill_apply:persist_preview_session L47`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L47) |
| Workbook reader and mode | Pandas ExcelFile on selected sheet or raw CSV header=None. [`lineup_case_parser:_load_df L144`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L144) |
| Sheet and header selection | Score header in selected frame. [`lineup_case_parser:_find_header_row L134`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L134) |
| Column mapping and layout memory | Header to row fields. [`lineup_case_parser:_parse_file_to_row_dicts L256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) |
| Parse and normalise | Extract, price and validate case lines. [`lineup_case_parser:_parse_file_to_row_dicts L256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) |
| Staging write | Per-line case staging ORM. [`lineup_case_parser:parse_current_lineup_file L736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) |
| Product resolution | Resolve products for preview slices and case parse. [`lineup_bulk_backfill_preview:_resolve_rows_products L176`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L176), [`lineup_case_parser:_parse_file_to_row_dicts L322`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L322) |
| Customer resolution | Token and alias resolution. [`lineup_case_parser:_parse_file_to_row_dicts L334`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L334) |
| Distributor resolution | Prebuilt distributor map. [`lineup_case_parser:_build_distributor_map L180`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L180) |
| Candidates and suggestions | Collect tokens for workbench. [`lineup_entity_resolution:collect_entity_resolution_candidates L179`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L179) |
| Apply resolution plan | Workbench entity decisions. [`lineup_entity_resolution:apply_entity_resolutions L339`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L339) |
| Steward UI | Planner workbench. [`CurrentLineupSection:CurrentLineupSection L2928`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2928), [`commercial_planner:post_lineup_entity_resolutions_apply L2650`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L2650) |
| Apply and fact write | Create cases and optionally parse selected winners. [`lineup_bulk_backfill_apply:apply_bulk_lineup_batch_sync L322`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L322) |
| Supersession or replacement | Detect and resolve collisions. [`lineup_bulk_backfill_preview:detect_supersession_collisions L592`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L592), [`lineup_bulk_backfill_apply:_resolve_existing_case_collisions L167`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L167) |
| Progress and background work | Worker parse and slot. [`lineup_parse_dispatch:enqueue_lineup_parse_sync L97`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L97), [`tasks:commercial_planner_lineup_parse_task L768`](../../apps/api/app/worker/tasks.py#L768) |

ASSERTED — no separate implementation located for Location resolution, Compute resolution plan, Enqueue resolution plan.

### Product Master

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | Dedicated product master job. [`imports_product_master:create_product_master_job L97`](../../apps/api/app/api/v1/endpoints/imports_product_master.py#L97) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Column decisions and mapping memory. [`product_master_workflow:suggest_mapping_decisions L428`](../../apps/api/app/services/imports/product_master_workflow.py#L428), [`product_master_workflow:save_mapping_sync L554`](../../apps/api/app/services/imports/product_master_workflow.py#L554) |
| Parse and normalise | Read dataframe, sanitize and validate. [`product_master_workflow:validate_product_master_sync L652`](../../apps/api/app/services/imports/product_master_workflow.py#L652) |
| Staging write | Bulk row results and count metadata. [`product_master_workflow:_bulk_insert_row_results L638`](../../apps/api/app/services/imports/product_master_workflow.py#L638), [`pm_staging:persist_pm_staged_row_count L76`](../../apps/api/app/services/imports/pm_staging.py#L76) |
| Product resolution | Technical SKU catalogue identity. [`pm_staging:batch_load_dim_products_by_sku L88`](../../apps/api/app/services/imports/pm_staging.py#L88) |
| Apply and fact write | Commit validated master and catalogue rows. [`product_master_workflow:commit_product_master_sync L1320`](../../apps/api/app/services/imports/product_master_workflow.py#L1320) |
| Progress and background work | Separate validate and commit jobs. [`product_master_workflow:try_enqueue_pm_validate_sync L1074`](../../apps/api/app/services/imports/product_master_workflow.py#L1074), [`product_master_workflow:try_enqueue_pm_commit_sync L220`](../../apps/api/app/services/imports/product_master_workflow.py#L220) |

ASSERTED — no separate implementation located for Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### Customer master

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Mapped row and identity normalization. [`pipeline:_process_customer_master L222`](../../apps/api/app/ingestion/pipeline.py#L222) |
| Staging write | Row outcomes in job transaction. [`pipeline:_process_customer_master L222`](../../apps/api/app/ingestion/pipeline.py#L222) |
| Customer resolution | Master key and merge handling. [`pipeline:_process_customer_master L222`](../../apps/api/app/ingestion/pipeline.py#L222) |
| Apply and fact write | Per-row dimension upsert in pipeline. [`pipeline:_process_customer_master L222`](../../apps/api/app/ingestion/pipeline.py#L222) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Product resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### Distributor master

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Mapped row and identity normalization. [`pipeline:_process_distributor_master L546`](../../apps/api/app/ingestion/pipeline.py#L546) |
| Staging write | Row outcomes in job transaction. [`pipeline:_process_distributor_master L546`](../../apps/api/app/ingestion/pipeline.py#L546) |
| Distributor resolution | Master key and merge handling. [`pipeline:_process_distributor_master L546`](../../apps/api/app/ingestion/pipeline.py#L546) |
| Apply and fact write | Per-row dimension upsert in pipeline. [`pipeline:_process_distributor_master L546`](../../apps/api/app/ingestion/pipeline.py#L546) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Product resolution, Customer resolution, Location resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### CPOR historical cases

Entry route `/commercial-planner/cpor-cases/historical-import`. [`page:CporHistoricalImportPage L418`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/page.tsx#L418)

| Stage | Implementation and source |
|---|---|
| Entry page | Dedicated upload wizard. [`page:CporHistoricalImportPage L418`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/page.tsx#L418) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | openpyxl read_only and data_only. [`parser:_load_workbook L16`](../../apps/api/app/services/cpor/historical_import/parser.py#L16) |
| Sheet and header selection | Profile-selected index and sheet. [`parser:parse_historical_workbook L129`](../../apps/api/app/services/cpor/historical_import/parser.py#L129) |
| Column mapping and layout memory | Stored profile and column indices. [`pipeline:_profile_for_job L26`](../../apps/api/app/services/cpor/historical_import/pipeline.py#L26), [`parser:_build_index L113`](../../apps/api/app/services/cpor/historical_import/parser.py#L113) |
| Parse and normalise | Normalize profile fields and source key. [`parser:parse_historical_workbook L129`](../../apps/api/app/services/cpor/historical_import/parser.py#L129) |
| Staging write | Chunked conflict upsert. [`staging:upsert_historical_staging_lines L106`](../../apps/api/app/services/cpor/historical_import/staging.py#L106) |
| Product resolution | Product suggestions and staging resolver. [`resolve:suggest_product_token L235`](../../apps/api/app/services/cpor/historical_import/resolve.py#L235), [`resolve:resolve_staging_entities L358`](../../apps/api/app/services/cpor/historical_import/resolve.py#L358) |
| Customer resolution | Resolve staging party tokens. [`resolve:resolve_staging_entities L358`](../../apps/api/app/services/cpor/historical_import/resolve.py#L358) |
| Distributor resolution | Resolve staging party tokens. [`resolve:resolve_staging_entities L358`](../../apps/api/app/services/cpor/historical_import/resolve.py#L358) |
| Candidates and suggestions | Fuzzy party suggestions and candidate enrichment. [`resolve:enrich_unresolved_candidate L281`](../../apps/api/app/services/cpor/historical_import/resolve.py#L281) |
| Compute resolution plan | Historical case plan. [`resolution_plan_compute_sync:run_cpor_historical_resolution_plan_compute_sync L14`](../../apps/api/app/services/cpor/historical_import/resolution_plan_compute_sync.py#L14) |
| Apply resolution plan | Bulk orchestrator. [`resolution_plan_apply_sync:run_cpor_historical_resolution_plan_apply_orchestrator L34`](../../apps/api/app/services/cpor/historical_import/resolution_plan_apply_sync.py#L34) |
| Enqueue resolution plan | Compute and apply dispatcher. [`resolution_plan_enqueue:enqueue_cpor_resolution_plan_task L67`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L67) |
| Steward UI | Entity decisions. [`CporHistoricalImportJobResolutionSection:CporHistoricalImportJobResolutionSection L191`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L191) |
| Apply and fact write | Case and line writer. [`apply_sync:run_cpor_historical_apply_sync L51`](../../apps/api/app/services/cpor/historical_import/apply_sync.py#L51) |
| Progress and background work | Pipeline and asynchronous apply. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`cpor_historical_import:_dispatch_cpor_historical_apply L172`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L172) |

ASSERTED — no separate implementation located for Location resolution, Supersession or replacement.

### CPOR payment evidence

Entry route `/commercial-planner/cpor-cases/payment-evidence-import`. [`page:CporPaymentEvidenceImportPage L431`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/payment-evidence-import/page.tsx#L431)

| Stage | Implementation and source |
|---|---|
| Entry page | Dedicated upload wizard. [`page:CporPaymentEvidenceImportPage L431`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/payment-evidence-import/page.tsx#L431) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | openpyxl read_only and data_only. [`parser:parse_payment_workbook L97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97) |
| Sheet and header selection | Profile-selected index and sheet. [`parser:parse_payment_workbook L97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97) |
| Column mapping and layout memory | Stored profile and column indices. [`pipeline:_profile_for_job L123`](../../apps/api/app/services/cpor/payment_evidence/pipeline.py#L123), [`parser:_build_index L62`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L62) |
| Parse and normalise | Normalize profile fields and source key. [`parser:parse_payment_workbook L97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97) |
| Staging write | Chunked conflict upsert. [`staging:upsert_payment_staging_lines L40`](../../apps/api/app/services/cpor/payment_evidence/staging.py#L40) |
| Customer resolution | Resolve staging party tokens. [`resolve:resolve_payment_staging L20`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L20) |
| Distributor resolution | Resolve staging party tokens. [`resolve:resolve_payment_staging L20`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L20) |
| Candidates and suggestions | Unresolved parties and shell-case decisions. [`resolve:payment_job_summary L240`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L240), [`resolve:mark_shell_case_for_code L223`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L223) |
| Steward UI | Entity decisions. [`page:CporPaymentEvidenceImportPage L431`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/payment-evidence-import/page.tsx#L431) |
| Apply and fact write | Case and line writer. [`apply_sync:run_cpor_payment_apply_sync L90`](../../apps/api/app/services/cpor/payment_evidence/apply_sync.py#L90) |
| Progress and background work | Validate through pipeline, synchronous apply endpoint. [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700), [`cpor_payment_evidence:apply_job L217`](../../apps/api/app/api/v1/endpoints/cpor_payment_evidence.py#L217) |

ASSERTED — no separate implementation located for Product resolution, Location resolution, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Supersession or replacement.

### CPOR claim evidence

Entry route `/commercial-planner/cpor-cases/[id]`. [`page:CporCaseDetailPage L16`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/[id]/page.tsx#L16)

| Stage | Implementation and source |
|---|---|
| Entry page | Settlement desk. [`page:CporCaseDetailPage L16`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/[id]/page.tsx#L16) |
| Upload and storage | Case attachment. [`cpor_cases:import_claim_evidence L2300`](../../apps/api/app/api/v1/endpoints/cpor_cases.py#L2300) |
| Workbook reader and mode | Pandas CSV or openpyxl dataframe. [`claim_evidence_apply:load_claim_evidence_frames L127`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L127) |
| Sheet and header selection | Dataframe headers. [`claim_evidence_apply:_map_headers L44`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L44) |
| Column mapping and layout memory | Alias dictionary. [`claim_evidence_apply:_map_headers L44`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L44) |
| Parse and normalise | Date, quantity and source identity. [`claim_evidence_apply:parse_claim_evidence_dataframe L86`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L86) |
| Product resolution | Evidence product resolver. [`claim_evidence:resolve_claim_product_id L28`](../../apps/api/app/services/cpor/claim_evidence.py#L28) |
| Apply and fact write | Bulk evidence conflict upsert. [`claim_evidence_apply:apply_claim_evidence_to_case L230`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L230) |
| Supersession or replacement | Deterministic source key drives updates. [`claim_evidence:claim_evidence_source_key L13`](../../apps/api/app/services/cpor/claim_evidence.py#L13), [`claim_evidence_apply:apply_claim_evidence_to_case L231`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L231) |
| Progress and background work | Request-scoped apply. [`cpor_cases:import_claim_evidence L2300`](../../apps/api/app/api/v1/endpoints/cpor_cases.py#L2300) |

ASSERTED — no separate implementation located for Staging write, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI.

### SKU economics / cost

Entry route `/costs`. [`page:CostsPage L14`](../../apps/web/src/app/%28app%29/costs/page.tsx#L14)

| Stage | Implementation and source |
|---|---|
| Entry page | Cost assumptions. [`page:CostsPage L14`](../../apps/web/src/app/%28app%29/costs/page.tsx#L14) |
| Upload and storage | Preview and apply accept file bytes. [`commercial_planner:sku_economics_import_preview L1702`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L1702), [`commercial_planner:sku_economics_import_apply L1710`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L1710) |
| Workbook reader and mode | CSV text in memory. [`sku_economics_import:decode_csv_rows L139`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L139) |
| Sheet and header selection | CSV keys and forbidden fields. [`sku_economics_import:decode_csv_rows L139`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L139) |
| Column mapping and layout memory | Normalized header aliases. [`sku_economics_import:_norm_header L86`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L86) |
| Parse and normalise | Currency, rates and amounts. [`sku_economics_import:preview_sku_economics_import L245`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L245) |
| Product resolution | In-memory product index. [`sku_economics_import:build_product_index L200`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L200), [`sku_economics_import:resolve_product_id L215`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L215) |
| Apply and fact write | Preview again then apply assumptions. [`sku_economics_import:apply_sku_economics_import L403`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L403) |
| Progress and background work | Request-scoped apply. [`commercial_planner:sku_economics_import_apply L1710`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L1710) |

ASSERTED — no separate implementation located for Staging write, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### Customer calendar

Entry route `/promotions/timeline`. [`page:CustomerPromotionTimelinePage L4`](../../apps/web/src/app/%28app%29/promotions/timeline/page.tsx#L4), [`CalendarUploadPanel:CalendarUploadPanel L22`](../../apps/web/src/features/promotions-funding/timeline/CalendarUploadPanel.tsx#L22)

| Stage | Implementation and source |
|---|---|
| Entry page | Customer timeline. [`page:CustomerPromotionTimelinePage L4`](../../apps/web/src/app/%28app%29/promotions/timeline/page.tsx#L4), [`CalendarUploadPanel:CalendarUploadPanel L22`](../../apps/web/src/features/promotions-funding/timeline/CalendarUploadPanel.tsx#L22) |
| Upload and storage | Read bounded request bytes. [`cpor_customer_calendar:_read_upload L91`](../../apps/api/app/api/v1/endpoints/cpor_customer_calendar.py#L91) |
| Workbook reader and mode | CSV or streaming openpyxl cached values. [`parser:parse_calendar_file L241`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L241), [`parser:parse_calendar_workbook L218`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L218) |
| Sheet and header selection | Profile-driven header index. [`parser:parse_calendar_grid L82`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L82) |
| Column mapping and layout memory | Saved or default profile. [`pipeline:resolve_profile L174`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L174) |
| Parse and normalise | Normalize event types and dates. [`parser:parse_calendar_grid L82`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L82) |
| Customer resolution | Resolve token set within tenant. [`pipeline:resolve_customer_tokens L212`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L212) |
| Apply and fact write | Apply preview plan. [`pipeline:apply_upload L409`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L409) |
| Supersession or replacement | Upload-scoped replacement. [`pipeline:apply_upload L409`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L409) |
| Progress and background work | Request scoped. [`cpor_customer_calendar:apply_calendar_upload L201`](../../apps/api/app/api/v1/endpoints/cpor_customer_calendar.py#L201) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI.

### CST article aliases

Entry route `/admin/cst-steward`. [`page:CstStewardPage L283`](../../apps/web/src/app/%28app%29/admin/cst-steward/page.tsx#L283)

| Stage | Implementation and source |
|---|---|
| Entry page | Article aliases tab. [`page:CstStewardPage L283`](../../apps/web/src/app/%28app%29/admin/cst-steward/page.tsx#L283) |
| Upload and storage | File bytes on steward endpoint. [`cst_steward:import_article_aliases L423`](../../apps/api/app/api/v1/endpoints/cst_steward.py#L423) |
| Workbook reader and mode | openpyxl read_only and data_only. [`cst_article_alias_import:parse_article_alias_workbook L98`](../../apps/api/app/services/imports/cst_article_alias_import.py#L98) |
| Sheet and header selection | Worksheet columns. [`cst_article_alias_import:parse_article_alias_workbook L94`](../../apps/api/app/services/imports/cst_article_alias_import.py#L94) |
| Column mapping and layout memory | Fold headers and pick aliases. [`cst_article_alias_import:_pick_columns L80`](../../apps/api/app/services/imports/cst_article_alias_import.py#L80) |
| Parse and normalise | Group customer/article/model identities. [`cst_article_alias_import:import_article_alias_rows L197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197) |
| Product resolution | Single model plus shipment twin evidence. [`cst_article_alias_import:import_article_alias_rows L271`](../../apps/api/app/services/imports/cst_article_alias_import.py#L271) |
| Customer resolution | Local cache and customer resolution. [`cst_article_alias_import:_resolve_customer_id L130`](../../apps/api/app/services/imports/cst_article_alias_import.py#L130) |
| Candidates and suggestions | Proposed aliases and collisions. [`cst_article_alias_import:import_article_alias_rows L197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197) |
| Steward UI | Confirm or reject alias proposals. [`CstArticleAliasesSection:CstArticleAliasesSection L176`](../../apps/web/src/app/%28app%29/admin/cst-steward/CstArticleAliasesSection.tsx#L176) |
| Apply and fact write | Per-alias ORM writes and explicit confirmation. [`cst_article_alias_import:import_article_alias_rows L197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197), [`cst_article_alias_import:confirm_scm_unique_proposed L345`](../../apps/api/app/services/imports/cst_article_alias_import.py#L345) |
| Progress and background work | Request scoped. [`cst_steward:import_article_aliases L423`](../../apps/api/app/api/v1/endpoints/cst_steward.py#L423) |

ASSERTED — no separate implementation located for Staging write, Location resolution, Distributor resolution, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Supersession or replacement.

### Listing registry CSV

Entry route `/listing-capture, /competition`. [`MarketSurface:MarketSurface L573`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L573), [`page:ListingCapturePage L6`](../../apps/web/src/app/%28app%29/listing-capture/page.tsx#L6), [`page:CompetitionPage L6`](../../apps/web/src/app/%28app%29/competition/page.tsx#L6)

| Stage | Implementation and source |
|---|---|
| Entry page | Market surface CSV upload. [`MarketSurface:MarketSurface L573`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L573), [`page:ListingCapturePage L6`](../../apps/web/src/app/%28app%29/listing-capture/page.tsx#L6), [`page:CompetitionPage L6`](../../apps/web/src/app/%28app%29/competition/page.tsx#L6) |
| Upload and storage | Decode UTF-8 with BOM support. [`listing_capture:post_import_csv L523`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L523) |
| Workbook reader and mode | CSV DictReader. [`registry:import_listings_csv L126`](../../apps/api/app/services/listing_capture/registry.py#L126) |
| Sheet and header selection | CSV keys. [`registry:import_listings_csv L126`](../../apps/api/app/services/listing_capture/registry.py#L126) |
| Column mapping and layout memory | Fixed fields. [`registry:import_listings_csv L126`](../../apps/api/app/services/listing_capture/registry.py#L126) |
| Parse and normalise | Read listing identifiers and URL. [`registry:import_listings_csv L126`](../../apps/api/app/services/listing_capture/registry.py#L126) |
| Apply and fact write | Create listings in loop, commit request. [`registry:create_listing L66`](../../apps/api/app/services/listing_capture/registry.py#L66), [`listing_capture:post_import_csv L527`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L527) |
| Progress and background work | Request scoped. [`listing_capture:post_import_csv L518`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L518) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### customer_channel_mapping (scaffold)

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Generic inferred schema only. [`template_definitions:<module> L404`](../../apps/api/app/services/imports/template_definitions.py#L404), [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Apply and fact write | Stub handler. [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### customer_inventory_sales (scaffold)

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Generic inferred schema only. [`template_definitions:<module> L421`](../../apps/api/app/services/imports/template_definitions.py#L421), [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Apply and fact write | Stub handler. [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### pricing_support (scaffold)

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Generic inferred schema only. [`template_definitions:<module> L746`](../../apps/api/app/services/imports/template_definitions.py#L746), [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Apply and fact write | Stub handler. [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### lineup_plan (scaffold)

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Generic inferred schema only. [`template_definitions:<module> L759`](../../apps/api/app/services/imports/template_definitions.py#L759), [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Apply and fact write | Stub handler. [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### promotion_plan (scaffold)

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Generic inferred schema only. [`template_definitions:<module> L772`](../../apps/api/app/services/imports/template_definitions.py#L772), [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Apply and fact write | Stub handler. [`pipeline:_process_stub L201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Staging write, Product resolution, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.

### Legacy inventory SKU gate

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | File-backed job. [`imports:create_job L701`](../../apps/api/app/api/v1/endpoints/imports.py#L701), [`local:save L13`](../../apps/api/app/storage/local.py#L13) |
| Workbook reader and mode | Pandas CSV, openpyxl XLSX or xlrd XLS, materialized dataframe. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Sheet and header selection | Default dataframe column labels. [`infer:read_tabular L11`](../../apps/api/app/ingestion/infer.py#L11) |
| Column mapping and layout memory | Map inferred columns against source template. [`pipeline:default_field_mapping L59`](../../apps/api/app/ingestion/pipeline.py#L59) |
| Parse and normalise | Validate row SKU. [`pipeline:_process_inventory_sku_gate L141`](../../apps/api/app/ingestion/pipeline.py#L141) |
| Product resolution | SKU gate. [`pipeline:_process_inventory_sku_gate L141`](../../apps/api/app/ingestion/pipeline.py#L141) |
| Apply and fact write | Record row outcomes. [`pipeline:_process_inventory_sku_gate L141`](../../apps/api/app/ingestion/pipeline.py#L141) |
| Progress and background work | Import worker and job metadata. [`tasks:process_import_job_task L94`](../../apps/api/app/worker/tasks.py#L94), [`pipeline:process_import_job_sync L700`](../../apps/api/app/ingestion/pipeline.py#L700) |

ASSERTED — no separate implementation located for Staging write, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.


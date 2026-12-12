# CIP import system

## 1. Stage × importer matrix

ASSERTED — source snapshot **b5a5db5c** on **fix/cst-upload-async-20261206**. File and symbol links below refer to that snapshot. Each table follows a single entry path. The JSON contains the same stages, including explicit absence assertions. A source key or an upsert alone does not establish historical supersession.

ASSERTED — refreshed the supplied 37918d4e graph in place by file ID. All 73 changed app files are represented, including migration 0069 and next-env.d.ts. The baseline file IDs are stable. Unchanged file inventories come from the supplied map. Graph edges and copy scores are static approximations.

### Sell-through, single customer

Entry route `/admin/imports`. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Import centre. [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | Workbook per job. Archived file can be retried. [`cst_batch:create_cst_batch_job_sync L267`](../../apps/api/app/services/imports/cst_batch.py#L267), [`imports:cst_batch_create_jobs L1549`](../../apps/api/app/api/v1/endpoints/imports.py#L1549), [`cst_layouts:create_customer_upload_jobs L1021`](../../apps/api/app/services/imports/cst_layouts.py#L1021), [`imports:cst_retry_archived_workbook L1651`](../../apps/api/app/api/v1/endpoints/imports.py#L1651) |
| Workbook reader and mode | Preview in child process. Flat parser uses pandas CSV or ExcelFile with openpyxl for XLSX/XLSM and xlrd for XLS, object-valued sheets, bounded rows in sniff mode. [`cst_file_preview:read_in_child L129`](../../apps/api/app/services/imports/cst_file_preview.py#L129), [`customer_sell_through_flat:_read_workbook_sheets L369`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L369), [`customer_sell_through_flat:_excel_engine_for_filename L359`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L359) |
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
| Upload and storage | Workbook per job. Archived file can be retried. [`cst_batch:create_cst_batch_job_sync L267`](../../apps/api/app/services/imports/cst_batch.py#L267), [`imports:cst_batch_create_jobs L1549`](../../apps/api/app/api/v1/endpoints/imports.py#L1549), [`cst_layouts:create_customer_upload_jobs L1021`](../../apps/api/app/services/imports/cst_layouts.py#L1021), [`imports:cst_retry_archived_workbook L1651`](../../apps/api/app/api/v1/endpoints/imports.py#L1651) |
| Workbook reader and mode | Preview in child process. Flat parser uses pandas CSV or ExcelFile with openpyxl for XLSX/XLSM and xlrd for XLS, object-valued sheets, bounded rows in sniff mode. [`cst_file_preview:read_in_child L129`](../../apps/api/app/services/imports/cst_file_preview.py#L129), [`customer_sell_through_flat:_read_workbook_sheets L369`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L369), [`customer_sell_through_flat:_excel_engine_for_filename L359`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L359) |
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
| Workbook reader and mode | Pandas ExcelFile with openpyxl for XLSX/XLSM and xlrd for XLS or CSV; sheet frames and optional row override. [`dsi_workbook:load_dsi_workbook_sheet_frames L427`](../../apps/api/app/services/imports/dsi_workbook.py#L427), [`dsi_workbook:_excel_engine_for_filename L417`](../../apps/api/app/services/imports/dsi_workbook.py#L417) |
| Sheet and header selection | Scored header and per-sheet override. [`dsi_workbook:_detect_header_row L218`](../../apps/api/app/services/imports/dsi_workbook.py#L218), [`dsi_workbook:_framed_sheet_read_excel L371`](../../apps/api/app/services/imports/dsi_workbook.py#L371) |
| Column mapping and layout memory | Template aliases, identifier samples and saved mapping. [`dsi_mapping_workflow:build_initial_dsi_field_mapping L670`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L670), [`dsi_mapping_workflow:merge_dsi_mapping_memory L784`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L784) |
| Parse and normalise | Canonical row projection. [`distributor_sales_inventory:_build_mapped_canonical_at_index L1665`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1665) |
| Staging write | Buffered dictionaries and chunk commits. [`distributor_sales_inventory:_flush_dsi_staging_batch L1758`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1758), [`distributor_sales_inventory:_commit_dsi_validate_chunk L1836`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1836) |
| Product resolution | Cached index and shipment disambiguation. [`distributor_sales_inventory:_resolve_product L951`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L951), [`distributor_sales_inventory:_shipment_disambiguate_product_id L902`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L902) |
| Customer resolution | Cached names and aliases. [`distributor_sales_inventory:_resolve_customer_from_cache L1474`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1474) |
| Location resolution | Region/channel evidence (geography). [`dsi_geo_resolution_cache:resolve_source_geo_from_ctx_cached L175`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L175) |
| Distributor resolution | Strict and cached distributor lookup. [`distributor_sales_inventory:_resolve_distributor_strict_from_cache L1245`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1245) |
| Candidates and suggestions | Grouped candidate list, running-change evidence and candidate plan. [`distributor_sales_inventory:process_distributor_sales_inventory L3240`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L3240), [`dsi_resolution_plan:plan_dsi_candidate_sync L491`](../../apps/api/app/services/imports/dsi_resolution_plan.py#L491), [`dsi_mapping_candidates_list:list_dsi_mapping_candidates_sync L104`](../../apps/api/app/services/imports/dsi_mapping_candidates_list.py#L104), [`dsi_resolution_plan_compute_sync:run_dsi_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14) |
| Compute resolution plan | Worker and effective plan builder. [`dsi_resolution_plan_compute_sync:run_dsi_resolution_plan_compute_sync L14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14), [`dsi_resolution_plan:build_dsi_resolution_plan_effective_sync L1581`](../../apps/api/app/services/imports/dsi_resolution_plan.py#L1581) |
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

### Shipment evidence by mailbox

Entry route `Mailbox poller, then /admin/imports for review`. [`mailbox_ingest_runner:_default_fetch L51`](../../apps/api/app/services/mailbox_ingest_runner.py#L51), [`mailbox_ingest_runner:run_mailbox_ingest_once L82`](../../apps/api/app/services/mailbox_ingest_runner.py#L82), [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565)

| Stage | Implementation and source |
|---|---|
| Entry page | Graph or IMAP attachment intake, manual review via import centre. [`mailbox_ingest_runner:_default_fetch L51`](../../apps/api/app/services/mailbox_ingest_runner.py#L51), [`mailbox_ingest_runner:run_mailbox_ingest_once L82`](../../apps/api/app/services/mailbox_ingest_runner.py#L82), [`page:AdminImportsPageContent L565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) |
| Upload and storage | Message ID and checksum duplicate gate, raw attachment, job and mail metadata. [`shipment_intake:ingest_mailbox_attachment L179`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L179), [`shipment_intake:create_shipment_job_from_attachment L68`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L68) |
| Workbook reader and mode | CSV dataframe or openpyxl streaming cached values to dataframe. [`shipment_evidence_import:_load_frames_for_job L1197`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1197), [`shipment_evidence_import:_load_frames_for_job L1215`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1215) |
| Sheet and header selection | Remembered sheets and per-sheet header interpretation. [`shipment_evidence_import:_openpyxl_sheet_to_dataframe L1134`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1134), [`shipment_evidence_import:selected_sheets_for_job L1188`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1188) |
| Column mapping and layout memory | Infer after job commit and stop for incomplete mappings. [`shipment_intake:create_shipment_job_from_attachment L121`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L121), [`shipment_intake:ingest_mailbox_attachment L200`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L200), [`shipment_field_mapping:infer_shipment_import_job_sync L584`](../../apps/api/app/services/imports/shipment_field_mapping.py#L584) |
| Parse and normalise | Report type and common fields. [`shipment_evidence_report_detect:detect_report_type L28`](../../apps/api/app/services/imports/shipment_evidence_report_detect.py#L28), [`shipment_evidence_import:_extract_common L174`](../../apps/api/app/services/imports/shipment_evidence_import.py#L174) |
| Staging write | Buffered conflict-aware upsert and error fallback. [`shipment_evidence_import:_flush_shipment_line_batch L1001`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1001) |
| Product resolution | Evidence identifiers and date. [`shipment_evidence_import:resolve_product_for_evidence L389`](../../apps/api/app/services/imports/shipment_evidence_import.py#L389) |
| Customer resolution | Token and approved aliases. [`shipment_resolved_entities:resolve_shipment_customer_id_from_token L41`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L41) |
| Distributor resolution | Evidence and line resolver. [`shipment_evidence_import:resolve_distributor_for_evidence L434`](../../apps/api/app/services/imports/shipment_evidence_import.py#L434), [`shipment_resolved_entities:resolve_shipment_distributor_id_from_line L65`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L65) |
| Candidates and suggestions | Rebuild grouped customer and distributor candidates. [`shipment_evidence_import:_rebuild_shipment_customer_candidates L725`](../../apps/api/app/services/imports/shipment_evidence_import.py#L725), [`shipment_evidence_import:_rebuild_shipment_distributor_candidates L507`](../../apps/api/app/services/imports/shipment_evidence_import.py#L507), [`shipment_mapping_candidates_list:list_shipment_mapping_candidates_sync L128`](../../apps/api/app/services/imports/shipment_mapping_candidates_list.py#L128) |
| Compute resolution plan | Build effective plan for review candidates only. [`shipment_intake:apply_unattended_provisionals L145`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L145), [`shipment_resolution_plan:build_shipment_resolution_plan_effective_sync L476`](../../apps/api/app/services/imports/shipment_resolution_plan.py#L476) |
| Apply resolution plan | Restrict unattended decisions to ready provisional actions. [`shipment_intake:apply_unattended_provisionals L140`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L140), [`shipment_intake:apply_unattended_provisionals L155`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L155) |
| Enqueue resolution plan | Inline plan call within the poller. [`shipment_intake:run_known_layout_pipeline L174`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L174) |
| Steward UI | Shipment resolution section. [`ShipmentImportJobResolutionSection:ShipmentImportJobResolutionSection L108`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L108) |
| Apply and fact write | Require validated job then apply synchronously. [`shipment_intake:run_known_layout_pipeline L175`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L175), [`shipment_apply_sync:run_shipment_apply_sync L154`](../../apps/api/app/services/imports/shipment_apply_sync.py#L154), [`shipment_inbound_facts:upsert_inbound_shipment_facts_for_job L463`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L463) |
| Supersession or replacement | Conflict updates and orphaned source-line cleanup. [`shipment_evidence_import:_purge_orphan_shipment_evidence_lines L984`](../../apps/api/app/services/imports/shipment_evidence_import.py#L984), [`shipment_inbound_facts:_upsert_shipped_chunk L319`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L319) |
| Progress and background work | Poll and persist flagged failures. [`mailbox_ingest_runner:spawn_mailbox_ingest_poller L157`](../../apps/api/app/services/mailbox_ingest_runner.py#L157), [`shipment_intake:ingest_mailbox_attachment L216`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L216) |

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
| Staging write | Replace case lines then add ORM objects individually. [`lineup_case_parser:parse_current_lineup_file L676`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L676), [`lineup_case_parser:parse_current_lineup_file L736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) |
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
| Staging write | Replace case lines then add ORM objects individually. [`lineup_case_parser:parse_current_lineup_file L676`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L676), [`lineup_case_parser:parse_current_lineup_file L736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) |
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
| Staging write | Replace case lines then add ORM objects individually. [`lineup_case_parser:parse_current_lineup_file L676`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L676), [`lineup_case_parser:parse_current_lineup_file L736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) |
| Product resolution | Resolve products for preview slices and case parse. [`lineup_bulk_backfill_preview:_resolve_rows_products L176`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L176), [`lineup_case_parser:_parse_file_to_row_dicts L322`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L322) |
| Customer resolution | Token and alias resolution. [`lineup_case_parser:_parse_file_to_row_dicts L334`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L334) |
| Distributor resolution | Prebuilt distributor map. [`lineup_case_parser:_build_distributor_map L180`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L180) |
| Candidates and suggestions | Collect tokens for workbench. [`lineup_entity_resolution:collect_entity_resolution_candidates L179`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L179) |
| Apply resolution plan | Workbench entity decisions. [`lineup_entity_resolution:apply_entity_resolutions L339`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L339) |
| Steward UI | Planner workbench. [`CurrentLineupSection:CurrentLineupSection L2928`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2928), [`commercial_planner:post_lineup_entity_resolutions_apply L2650`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L2650) |
| Apply and fact write | Create cases and optionally parse selected winners. [`lineup_bulk_backfill_apply:apply_bulk_lineup_batch_sync L322`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L322) |
| Supersession or replacement | Detect and resolve collisions. [`lineup_bulk_backfill_preview:detect_supersession_collisions L592`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L592), [`lineup_bulk_backfill_apply:_resolve_existing_case_collisions L167`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L167) |
| Progress and background work | In-process batch apply with task ledger and job slot. Individual cases have separate parse work. [`lineup_bulk_backfill_api:execute_bulk_lineup_apply L70`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_api.py#L70), [`lineup_bulk_backfill_api:execute_bulk_lineup_apply L119`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_api.py#L119), [`lineup_bulk_backfill_apply:_create_case_and_maybe_parse L236`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L236) |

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
| Apply and fact write | Set-based SKU merge of validated master and catalogue rows. [`product_master_workflow:commit_product_master_sync L1370`](../../apps/api/app/services/imports/product_master_workflow.py#L1370), [`product_import_sync:sync_bulk_upsert_products_from_rows L261`](../../apps/api/app/services/catalog/product_import_sync.py#L261) |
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
| Staging write | Per-row ORM job outcomes. [`pipeline:_process_customer_master L222`](../../apps/api/app/ingestion/pipeline.py#L222) |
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
| Staging write | Per-row ORM job outcomes. [`pipeline:_process_distributor_master L546`](../../apps/api/app/ingestion/pipeline.py#L546) |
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
| Apply and fact write | Preview again, write ORM assumptions per row and commit. [`sku_economics_import:apply_sku_economics_import L432`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L432), [`sku_economics_import:apply_sku_economics_import L446`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L446), [`sku_economics_import:apply_sku_economics_import L403`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L403) |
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

### Competitor prices (JSON)

Entry route `/competition, /listing-capture`. [`MarketSurface:MarketSurface L637`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L637), [`page:CompetitionPage L6`](../../apps/web/src/app/%28app%29/competition/page.tsx#L6), [`page:ListingCapturePage L6`](../../apps/web/src/app/%28app%29/listing-capture/page.tsx#L6)

| Stage | Implementation and source |
|---|---|
| Entry page | Market surface price import. [`MarketSurface:MarketSurface L637`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L637), [`page:CompetitionPage L6`](../../apps/web/src/app/%28app%29/competition/page.tsx#L6), [`page:ListingCapturePage L6`](../../apps/web/src/app/%28app%29/listing-capture/page.tsx#L6) |
| Upload and storage | Array of price observations posted in request. [`MarketSurface:MarketSurface L637`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L637) |
| Workbook reader and mode | In-memory JSON array. [`MarketSurface:MarketSurface L629`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L629) |
| Column mapping and layout memory | Typed competitor SKU, price, date and channel fields. [`competition:<module> L26`](../../apps/api/app/api/v1/endpoints/competition.py#L26) |
| Parse and normalise | Reject empty or oversized batch and normalize timestamps. [`competition:import_comp_prices L166`](../../apps/api/app/api/v1/endpoints/competition.py#L166) |
| Product resolution | Exact competitor SKU lookup in competitor catalogue. [`competition:import_comp_prices L183`](../../apps/api/app/api/v1/endpoints/competition.py#L183) |
| Apply and fact write | Append one ORM observation per known SKU, one commit for the request. [`competition:import_comp_prices L190`](../../apps/api/app/api/v1/endpoints/competition.py#L190) |
| Progress and background work | Synchronous result counts created and skipped rows. [`competition:import_comp_prices L166`](../../apps/api/app/api/v1/endpoints/competition.py#L166) |

ASSERTED — no separate implementation located for Sheet and header selection, Staging write, Customer resolution, Location resolution, Distributor resolution, Candidates and suggestions, Compute resolution plan, Apply resolution plan, Enqueue resolution plan, Steward UI, Supersession or replacement.


## 2. Duplicate implementations by stage

ASSERTED — the first table in each stage inverts the matrix. A row is a source implementation or a call site when a larger function owns several stages. Call sites in one function may therefore appear more than once. Counts below are distinct mapped comparison groups assigned to a primary stage. Counts include repeated evidence for the same members under different graph rules. Forwarding functions and same-name matches merit review even when they implement different semantics. Group numbers refer to the refreshed JSON dups array. Both endpoint groups concern query/report reads outside the import path. Group 291 compares the three profile schemas. A score of 1 after normalization permits changed identifiers and literals.

| Primary stage | Mapped comparison groups |
|---|---:|
| Steward UI | 23 |
| Parse and normalise | 10 |
| Column mapping and layout memory | 10 |
| Progress and background work | 9 |
| Compute resolution plan | 7 |
| Candidates and suggestions | 7 |
| Apply resolution plan | 6 |
| Enqueue resolution plan | 5 |
| Location resolution | 5 |
| Customer resolution | 5 |
| Upload and storage | 4 |
| Workbook reader and mode | 2 |
| Sheet and header selection | 2 |
| Entry page | 2 |
| Supersession or replacement | 1 |

### Entry page

| Implementation | Importers on this path |
|---|---|
| [`mailbox_ingest_runner.py · _default_fetch @51`](../../apps/api/app/services/mailbox_ingest_runner.py#L51) | Shipment evidence by mailbox |
| [`mailbox_ingest_runner.py · run_mailbox_ingest_once @82`](../../apps/api/app/services/mailbox_ingest_runner.py#L82) | Shipment evidence by mailbox |
| [`page.tsx · CstStewardPage @283`](../../apps/web/src/app/%28app%29/admin/cst-steward/page.tsx#L283) | CST article aliases |
| [`CstBulkUploadDialog.tsx · CstBulkUploadDialog @320`](../../apps/web/src/app/%28app%29/admin/imports/CstBulkUploadDialog.tsx#L320) | Sell-through, group or ad hoc |
| [`page.tsx · AdminImportsPageContent @565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565) | Customer master, Distributor master, Distributor sales and inventory, Historical line-up, Legacy inventory SKU gate, Product Master, Sell-through, group or ad hoc, Sell-through, single customer, Shipment evidence, Shipment evidence by mailbox, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`page.tsx · AdminImportsPageContent @3079`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3079) | Unified line-up |
| [`page.tsx · AdminImportsPageContent @3122`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3122) | Bulk line-up backfill |
| [`page.tsx · CporCaseDetailPage @16`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/[id]/page.tsx#L16) | CPOR claim evidence |
| [`page.tsx · CporHistoricalImportPage @418`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/page.tsx#L418) | CPOR historical cases |
| [`page.tsx · CporPaymentEvidenceImportPage @431`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/payment-evidence-import/page.tsx#L431) | CPOR payment evidence |
| [`page.tsx · CommercialPlannerPageInner @2265`](../../apps/web/src/app/%28app%29/commercial-planner/page.tsx#L2265) | Current line-up |
| [`page.tsx · CompetitionPage @6`](../../apps/web/src/app/%28app%29/competition/page.tsx#L6) | Competitor prices (JSON), Listing registry CSV |
| [`page.tsx · CostsPage @14`](../../apps/web/src/app/%28app%29/costs/page.tsx#L14) | SKU economics / cost |
| [`page.tsx · ListingCapturePage @6`](../../apps/web/src/app/%28app%29/listing-capture/page.tsx#L6) | Competitor prices (JSON), Listing registry CSV |
| [`page.tsx · CustomerPromotionTimelinePage @4`](../../apps/web/src/app/%28app%29/promotions/timeline/page.tsx#L4) | Customer calendar |
| [`CurrentLineupSection.tsx · RetryParseDialog @2516`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2516) | Current line-up |
| [`CurrentLineupSection.tsx · RetryParseDialog @2547`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2547) | Current line-up |
| [`MarketSurface.tsx · MarketSurface @573`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L573) | Listing registry CSV |
| [`MarketSurface.tsx · MarketSurface @637`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L637) | Competitor prices (JSON) |
| [`CalendarUploadPanel.tsx · CalendarUploadPanel @22`](../../apps/web/src/features/promotions-funding/timeline/CalendarUploadPanel.tsx#L22) | Customer calendar |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 60 | same-job, similarity 0.78 | DSI, Shipment | [`dsiImportWizardRouting.ts · dsiWizardActiveStepFromServer @19`](../../apps/web/src/app/%28app%29/admin/imports/dsi/dsiImportWizardRouting.ts#L19), [`shipmentImportWizardRouting.ts · shipmentWizardActiveStepFromServer @29`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentImportWizardRouting.ts#L29) |
| 170 | same-job, same name | DSI, Sell-through | [`CstStockGapSection.tsx · periodLabel @100`](../../apps/web/src/app/%28app%29/admin/cst-steward/CstStockGapSection.tsx#L100), [`DsiFileReviewStrip.tsx · periodLabel @77`](../../apps/web/src/app/%28app%29/admin/imports/DsiFileReviewStrip.tsx#L77) |

### Upload and storage

| Implementation | Importers on this path |
|---|---|
| [`commercial_planner.py · bulk_lineup_backfill_preview @4019`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L4019) | Bulk line-up backfill |
| [`commercial_planner.py · sku_economics_import_apply @1710`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L1710) | SKU economics / cost |
| [`commercial_planner.py · sku_economics_import_preview @1702`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L1702) | SKU economics / cost |
| [`cpor_cases.py · import_claim_evidence @2300`](../../apps/api/app/api/v1/endpoints/cpor_cases.py#L2300) | CPOR claim evidence |
| [`cpor_customer_calendar.py · _read_upload @91`](../../apps/api/app/api/v1/endpoints/cpor_customer_calendar.py#L91) | Customer calendar |
| [`cst_steward.py · import_article_aliases @423`](../../apps/api/app/api/v1/endpoints/cst_steward.py#L423) | CST article aliases |
| [`imports.py · create_job @701`](../../apps/api/app/api/v1/endpoints/imports.py#L701) | CPOR historical cases, CPOR payment evidence, Customer master, Distributor master, Distributor sales and inventory, Historical line-up, Legacy inventory SKU gate, Shipment evidence, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`imports.py · cst_batch_create_jobs @1549`](../../apps/api/app/api/v1/endpoints/imports.py#L1549) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`imports.py · cst_retry_archived_workbook @1651`](../../apps/api/app/api/v1/endpoints/imports.py#L1651) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`imports_product_master.py · create_product_master_job @97`](../../apps/api/app/api/v1/endpoints/imports_product_master.py#L97) | Product Master |
| [`listing_capture.py · post_import_csv @523`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L523) | Listing registry CSV |
| [`lineup_bulk_backfill_apply.py · persist_preview_session @47`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L47) | Bulk line-up backfill |
| [`lineup_parse_api.py · execute_lineup_parse_upload @24`](../../apps/api/app/services/commercial_planner/lineup_parse_api.py#L24) | Current line-up |
| [`lineup_parse_dispatch.py · prepare_lineup_parse_import_job_sync @60`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L60) | Current line-up |
| [`unified_lineup_import.py · dispatch_unified_lineup_import @32`](../../apps/api/app/services/commercial_planner/unified_lineup_import.py#L32) | Unified line-up |
| [`cst_batch.py · create_cst_batch_job_sync @267`](../../apps/api/app/services/imports/cst_batch.py#L267) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`cst_layouts.py · create_customer_upload_jobs @1021`](../../apps/api/app/services/imports/cst_layouts.py#L1021) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_batch.py · create_dsi_batch_job_sync @138`](../../apps/api/app/services/imports/dsi_batch.py#L138) | Distributor sales and inventory |
| [`shipment_intake.py · create_shipment_job_from_attachment @68`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L68) | Shipment evidence by mailbox |
| [`shipment_intake.py · ingest_mailbox_attachment @179`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L179) | Shipment evidence by mailbox |
| [`local.py · save @13`](../../apps/api/app/storage/local.py#L13) | CPOR historical cases, CPOR payment evidence, Customer master, Distributor master, Historical line-up, Legacy inventory SKU gate, Shipment evidence, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`MarketSurface.tsx · MarketSurface @637`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L637) | Competitor prices (JSON) |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 24 | copy-paste, similarity 1.0 | DSI, Sell-through | [`dsi_batch.py · _batch_job_display_name @128`](../../apps/api/app/services/imports/dsi_batch.py#L128), [`cst_batch.py · _batch_job_display_name @164`](../../apps/api/app/services/imports/cst_batch.py#L164) |
| 241 | same-job, same name | DSI, Sell-through | [`dsi_batch.py · _batch_job_display_name @128`](../../apps/api/app/services/imports/dsi_batch.py#L128), [`cst_batch.py · _batch_job_display_name @164`](../../apps/api/app/services/imports/cst_batch.py#L164) |
| 242 | same-job, same name | DSI, Sell-through | [`dsi_batch.py · batch_groups_preview_to_dict @206`](../../apps/api/app/services/imports/dsi_batch.py#L206), [`cst_batch.py · batch_groups_preview_to_dict @290`](../../apps/api/app/services/imports/cst_batch.py#L290) |
| 243 | same-job, same name | DSI, Sell-through | [`dsi_batch.py · list_raw_files_for_job @226`](../../apps/api/app/services/imports/dsi_batch.py#L226), [`cst_batch.py · list_raw_files_for_job @314`](../../apps/api/app/services/imports/cst_batch.py#L314) |

### Workbook reader and mode

| Implementation | Importers on this path |
|---|---|
| [`infer.py · read_tabular @11`](../../apps/api/app/ingestion/infer.py#L11) | Customer master, Distributor master, Legacy inventory SKU gate, Product Master, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`lineup_case_parser.py · _load_df @144`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L144) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`sku_economics_import.py · decode_csv_rows @139`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L139) | SKU economics / cost |
| [`claim_evidence_apply.py · load_claim_evidence_frames @127`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L127) | CPOR claim evidence |
| [`parser.py · parse_calendar_file @241`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L241) | Customer calendar |
| [`parser.py · parse_calendar_workbook @218`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L218) | Customer calendar |
| [`parser.py · _load_workbook @16`](../../apps/api/app/services/cpor/historical_import/parser.py#L16) | CPOR historical cases |
| [`parser.py · parse_payment_workbook @97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97) | CPOR payment evidence |
| [`cst_article_alias_import.py · parse_article_alias_workbook @98`](../../apps/api/app/services/imports/cst_article_alias_import.py#L98) | CST article aliases |
| [`cst_file_preview.py · read_in_child @129`](../../apps/api/app/services/imports/cst_file_preview.py#L129) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_workbook.py · _excel_engine_for_filename @417`](../../apps/api/app/services/imports/dsi_workbook.py#L417) | Distributor sales and inventory |
| [`dsi_workbook.py · load_dsi_workbook_sheet_frames @427`](../../apps/api/app/services/imports/dsi_workbook.py#L427) | Distributor sales and inventory |
| [`historical_lineup.py · parse_historical_workbook @273`](../../apps/api/app/services/imports/historical_lineup.py#L273) | Historical line-up |
| [`customer_sell_through_flat.py · _excel_engine_for_filename @359`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L359) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through_flat.py · _read_workbook_sheets @369`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L369) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`shipment_evidence_import.py · _load_frames_for_job @1197`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1197) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_evidence_import.py · _load_frames_for_job @1215`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1215) | Shipment evidence, Shipment evidence by mailbox |
| [`registry.py · import_listings_csv @126`](../../apps/api/app/services/listing_capture/registry.py#L126) | Listing registry CSV |
| [`MarketSurface.tsx · MarketSurface @629`](../../apps/web/src/features/market-listings/MarketSurface.tsx#L629) | Competitor prices (JSON) |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 230 | same-job, same name | CPOR historical, Historical line-up | [`parser.py · parse_historical_workbook @129`](../../apps/api/app/services/cpor/historical_import/parser.py#L129), [`historical_lineup.py · parse_historical_workbook @273`](../../apps/api/app/services/imports/historical_lineup.py#L273) |
| 253 | same-job, same name | DSI, Sell-through | [`dsi_workbook.py · _excel_engine_for_filename @417`](../../apps/api/app/services/imports/dsi_workbook.py#L417), [`customer_sell_through_flat.py · _excel_engine_for_filename @359`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L359) |

### Sheet and header selection

| Implementation | Importers on this path |
|---|---|
| [`infer.py · read_tabular @11`](../../apps/api/app/ingestion/infer.py#L11) | Customer master, Distributor master, Legacy inventory SKU gate, Product Master, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`lineup_case_parser.py · _find_header_row @134`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L134) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`sku_economics_import.py · decode_csv_rows @139`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L139) | SKU economics / cost |
| [`claim_evidence_apply.py · _map_headers @44`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L44) | CPOR claim evidence |
| [`parser.py · parse_calendar_grid @82`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L82) | Customer calendar |
| [`parser.py · parse_historical_workbook @129`](../../apps/api/app/services/cpor/historical_import/parser.py#L129) | CPOR historical cases |
| [`parser.py · parse_payment_workbook @97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97) | CPOR payment evidence |
| [`cst_article_alias_import.py · parse_article_alias_workbook @94`](../../apps/api/app/services/imports/cst_article_alias_import.py#L94) | CST article aliases |
| [`cst_layouts.py · sniff_preview @395`](../../apps/api/app/services/imports/cst_layouts.py#L395) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_workbook.py · _detect_header_row @218`](../../apps/api/app/services/imports/dsi_workbook.py#L218) | Distributor sales and inventory |
| [`dsi_workbook.py · _framed_sheet_read_excel @371`](../../apps/api/app/services/imports/dsi_workbook.py#L371) | Distributor sales and inventory |
| [`historical_lineup.py · _detect_header_row @247`](../../apps/api/app/services/imports/historical_lineup.py#L247) | Historical line-up |
| [`customer_sell_through_flat.py · _detect_header_row @344`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L344) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through_flat.py · _select_sheet_with_header @521`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L521) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`shipment_evidence_import.py · _openpyxl_sheet_to_dataframe @1134`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1134) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_evidence_import.py · selected_sheets_for_job @1188`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1188) | Shipment evidence, Shipment evidence by mailbox |
| [`registry.py · import_listings_csv @126`](../../apps/api/app/services/listing_capture/registry.py#L126) | Listing registry CSV |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 156 | same-job, same name | CPOR historical, CPOR payment, Calendar | [`profile_defaults.py · normalize_header @96`](../../apps/api/app/services/cpor/historical_import/profile_defaults.py#L96), [`profile_defaults.py · normalize_header @131`](../../apps/api/app/services/cpor/payment_evidence/profile_defaults.py#L131), [`profiles.py · normalize_header @50`](../../apps/api/app/services/cpor/customer_calendar/profiles.py#L50) |
| 161 | same-job, same name | DSI, Historical line-up, Sell-through | [`historical_lineup.py · _detect_header_row @247`](../../apps/api/app/services/imports/historical_lineup.py#L247), [`dsi_workbook.py · _detect_header_row @218`](../../apps/api/app/services/imports/dsi_workbook.py#L218), [`customer_sell_through_flat.py · _detect_header_row @344`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L344) |

### Column mapping and layout memory

| Implementation | Importers on this path |
|---|---|
| [`competition.py · <module> @26`](../../apps/api/app/api/v1/endpoints/competition.py#L26) | Competitor prices (JSON) |
| [`pipeline.py · default_field_mapping @59`](../../apps/api/app/ingestion/pipeline.py#L59) | Customer master, Distributor master, Legacy inventory SKU gate, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`lineup_case_parser.py · _parse_file_to_row_dicts @256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`sku_economics_import.py · _norm_header @86`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L86) | SKU economics / cost |
| [`claim_evidence_apply.py · _map_headers @44`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L44) | CPOR claim evidence |
| [`pipeline.py · resolve_profile @174`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L174) | Customer calendar |
| [`parser.py · _build_index @113`](../../apps/api/app/services/cpor/historical_import/parser.py#L113) | CPOR historical cases |
| [`pipeline.py · _profile_for_job @26`](../../apps/api/app/services/cpor/historical_import/pipeline.py#L26) | CPOR historical cases |
| [`parser.py · _build_index @62`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L62) | CPOR payment evidence |
| [`pipeline.py · _profile_for_job @123`](../../apps/api/app/services/cpor/payment_evidence/pipeline.py#L123) | CPOR payment evidence |
| [`cst_article_alias_import.py · _pick_columns @80`](../../apps/api/app/services/imports/cst_article_alias_import.py#L80) | CST article aliases |
| [`cst_layouts.py · find_matching_layout @669`](../../apps/api/app/services/imports/cst_layouts.py#L669) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`cst_layouts.py · save_layout @709`](../../apps/api/app/services/imports/cst_layouts.py#L709) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through.py · _build_parse_mapping @661`](../../apps/api/app/services/imports/customer_sell_through.py#L661) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_mapping_workflow.py · build_initial_dsi_field_mapping @670`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L670) | Distributor sales and inventory |
| [`dsi_mapping_workflow.py · merge_dsi_mapping_memory @784`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L784) | Distributor sales and inventory |
| [`historical_lineup.py · _build_header_map @144`](../../apps/api/app/services/imports/historical_lineup.py#L144) | Historical line-up |
| [`product_master_workflow.py · save_mapping_sync @554`](../../apps/api/app/services/imports/product_master_workflow.py#L554) | Product Master |
| [`product_master_workflow.py · suggest_mapping_decisions @428`](../../apps/api/app/services/imports/product_master_workflow.py#L428) | Product Master |
| [`shipment_field_mapping.py · build_initial_shipment_field_mapping @332`](../../apps/api/app/services/imports/shipment_field_mapping.py#L332) | Shipment evidence |
| [`shipment_field_mapping.py · infer_shipment_import_job_sync @584`](../../apps/api/app/services/imports/shipment_field_mapping.py#L584) | Shipment evidence by mailbox |
| [`shipment_field_mapping.py · merge_shipment_mapping_memory @186`](../../apps/api/app/services/imports/shipment_field_mapping.py#L186) | Shipment evidence |
| [`registry.py · import_listings_csv @126`](../../apps/api/app/services/listing_capture/registry.py#L126) | Listing registry CSV |
| [`shipment_intake.py · create_shipment_job_from_attachment @121`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L121) | Shipment evidence by mailbox |
| [`shipment_intake.py · ingest_mailbox_attachment @200`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L200) | Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 4 | copy-paste, similarity 1.0 | DSI | [`DsiFileReviewStrip.tsx · stampReason @67`](../../apps/web/src/app/%28app%29/admin/imports/DsiFileReviewStrip.tsx#L67), [`DsiFileReviewStrip.tsx · periodReason @85`](../../apps/web/src/app/%28app%29/admin/imports/DsiFileReviewStrip.tsx#L85) |
| 104 | same-job, similarity 0.59 | CPOR historical, CPOR payment | [`pipeline.py · ensure_default_mapping_profile @59`](../../apps/api/app/services/cpor/historical_import/pipeline.py#L59), [`pipeline.py · ensure_default_payment_profile @85`](../../apps/api/app/services/cpor/payment_evidence/pipeline.py#L85) |
| 108 | copy-paste, similarity 0.88 | Shipment | [`shipment_field_mapping.py · _effective_mapping_template @19`](../../apps/api/app/services/imports/shipment_field_mapping.py#L19), [`pipeline.py · effective_mapping_template @38`](../../apps/api/app/ingestion/pipeline.py#L38) |
| 113 | same-job, similarity 0.56 | DSI, Shipment | [`dsi_mapping_workflow.py · merge_dsi_mapping_memory @784`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L784), [`shipment_field_mapping.py · merge_shipment_mapping_memory @186`](../../apps/api/app/services/imports/shipment_field_mapping.py#L186) |
| 122 | same-job, similarity 0.52 | DSI | [`dsi_file_snapshot.py · apply_file_snapshot_stamps_to_dataframe @226`](../../apps/api/app/services/imports/dsi_file_snapshot.py#L226), [`dsi_file_distributor.py · apply_file_distributor_stamps_to_dataframe @178`](../../apps/api/app/services/imports/dsi_file_distributor.py#L178) |
| 129 | same-job, similarity 0.5 | CPOR historical, CPOR payment | [`pipeline.py · _profile_for_job @26`](../../apps/api/app/services/cpor/historical_import/pipeline.py#L26), [`pipeline.py · _profile_for_job @123`](../../apps/api/app/services/cpor/payment_evidence/pipeline.py#L123) |
| 157 | same-job, same name | CPOR historical, CPOR payment, Calendar | [`parser.py · _build_index @113`](../../apps/api/app/services/cpor/historical_import/parser.py#L113), [`parser.py · _build_index @62`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L62), [`parser.py · _build_index @27`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L27) |
| 234 | same-job, same name | CPOR historical, CPOR payment | [`pipeline.py · _profile_for_job @26`](../../apps/api/app/services/cpor/historical_import/pipeline.py#L26), [`pipeline.py · _profile_for_job @123`](../../apps/api/app/services/cpor/payment_evidence/pipeline.py#L123) |
| 259 | same-job, same name | Shipment | [`shipment_field_mapping.py · _effective_mapping_template @19`](../../apps/api/app/services/imports/shipment_field_mapping.py#L19), [`pipeline.py · effective_mapping_template @38`](../../apps/api/app/ingestion/pipeline.py#L38) |
| 291 | table, similarity 1.0 | CPOR, Calendar | [`cpor_historical.py · CporHistoricalMappingProfile @26`](../../apps/api/app/models/cpor_historical.py#L26), [`cpor_payment.py · CporPaymentMappingProfile @29`](../../apps/api/app/models/cpor_payment.py#L29), [`customer_calendar.py · CustomerCalendarMappingProfile @30`](../../apps/api/app/models/customer_calendar.py#L30) |

### Parse and normalise

| Implementation | Importers on this path |
|---|---|
| [`competition.py · import_comp_prices @166`](../../apps/api/app/api/v1/endpoints/competition.py#L166) | Competitor prices (JSON) |
| [`pipeline.py · _process_customer_master @222`](../../apps/api/app/ingestion/pipeline.py#L222) | Customer master |
| [`pipeline.py · _process_distributor_master @546`](../../apps/api/app/ingestion/pipeline.py#L546) | Distributor master |
| [`pipeline.py · _process_inventory_sku_gate @141`](../../apps/api/app/ingestion/pipeline.py#L141) | Legacy inventory SKU gate |
| [`pipeline.py · _process_stub @201`](../../apps/api/app/ingestion/pipeline.py#L201) | customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`lineup_case_parser.py · _parse_file_to_row_dicts @256`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L256) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`sku_economics_import.py · preview_sku_economics_import @245`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L245) | SKU economics / cost |
| [`claim_evidence_apply.py · parse_claim_evidence_dataframe @86`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L86) | CPOR claim evidence |
| [`parser.py · parse_calendar_grid @82`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L82) | Customer calendar |
| [`parser.py · parse_historical_workbook @129`](../../apps/api/app/services/cpor/historical_import/parser.py#L129) | CPOR historical cases |
| [`parser.py · parse_payment_workbook @97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97) | CPOR payment evidence |
| [`cst_article_alias_import.py · import_article_alias_rows @197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197) | CST article aliases |
| [`customer_sell_through.py · _handle_flat @1333`](../../apps/api/app/services/imports/customer_sell_through.py#L1333) | Sell-through, group or ad hoc |
| [`customer_sell_through.py · process_customer_sell_through @2013`](../../apps/api/app/services/imports/customer_sell_through.py#L2013) | Sell-through, single customer |
| [`distributor_sales_inventory.py · _build_mapped_canonical_at_index @1665`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1665) | Distributor sales and inventory |
| [`historical_lineup.py · _extract_row_tokens @238`](../../apps/api/app/services/imports/historical_lineup.py#L238) | Historical line-up |
| [`customer_sell_through_flat.py · parse_flat_report @906`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L906) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through_mtd_delta.py · parse_mtd_delta_report @105`](../../apps/api/app/services/imports/parsers/customer_sell_through_mtd_delta.py#L105) | Sell-through, single customer |
| [`customer_sell_through_multi_sheet.py · parse_multi_sheet_report @116`](../../apps/api/app/services/imports/parsers/customer_sell_through_multi_sheet.py#L116) | Sell-through, single customer |
| [`customer_sell_through_pivoted.py · parse_pivoted_report @211`](../../apps/api/app/services/imports/parsers/customer_sell_through_pivoted.py#L211) | Sell-through, single customer |
| [`customer_sell_through_wide_extract.py · parse_wide_extract_report @70`](../../apps/api/app/services/imports/parsers/customer_sell_through_wide_extract.py#L70) | Sell-through, single customer |
| [`product_master_workflow.py · validate_product_master_sync @652`](../../apps/api/app/services/imports/product_master_workflow.py#L652) | Product Master |
| [`shipment_evidence_import.py · _extract_common @174`](../../apps/api/app/services/imports/shipment_evidence_import.py#L174) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_evidence_report_detect.py · detect_report_type @28`](../../apps/api/app/services/imports/shipment_evidence_report_detect.py#L28) | Shipment evidence, Shipment evidence by mailbox |
| [`template_definitions.py · <module> @404`](../../apps/api/app/services/imports/template_definitions.py#L404) | customer_channel_mapping (scaffold) |
| [`template_definitions.py · <module> @421`](../../apps/api/app/services/imports/template_definitions.py#L421) | customer_inventory_sales (scaffold) |
| [`template_definitions.py · <module> @746`](../../apps/api/app/services/imports/template_definitions.py#L746) | pricing_support (scaffold) |
| [`template_definitions.py · <module> @759`](../../apps/api/app/services/imports/template_definitions.py#L759) | lineup_plan (scaffold) |
| [`template_definitions.py · <module> @772`](../../apps/api/app/services/imports/template_definitions.py#L772) | promotion_plan (scaffold) |
| [`registry.py · import_listings_csv @126`](../../apps/api/app/services/listing_capture/registry.py#L126) | Listing registry CSV |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 28 | copy-paste, similarity 0.9 | Shipment | [`shipment_evidence_text_normalize.py · unwrap_excel_double_quoted_literal @21`](../../apps/api/app/services/imports/shipment_evidence_text_normalize.py#L21), [`shipment_evidence_text_normalize.py · unwrap_excel_single_quoted_literal @36`](../../apps/api/app/services/imports/shipment_evidence_text_normalize.py#L36) |
| 137 | same-job, same name | CPOR historical, Line-up | [`StockHealthPanel.tsx · num @54`](../../apps/web/src/features/overview/StockHealthPanel.tsx#L54), [`parser.py · _num @57`](../../apps/api/app/services/cpor/historical_import/parser.py#L57), [`apply_sync.py · _num @42`](../../apps/api/app/services/cpor/historical_import/apply_sync.py#L42), [`lineup_customer_export.py · _num @51`](../../apps/api/app/services/commercial_planner/lineup_customer_export.py#L51) |
| 142 | same-job, same name | CPOR payment, Sell-through, Shipment | [`parser.py · _as_date @28`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L28), [`shipment_open_book.py · _as_date @473`](../../apps/api/app/services/imports/shipment_open_book.py#L473), [`customer_sell_through_grain.py · _as_date @277`](../../apps/api/app/services/imports/parsers/customer_sell_through_grain.py#L277), [`calendar_grain.py · as_date @150`](../../apps/api/app/query/calendar_grain.py#L150) |
| 155 | same-job, same name | CPOR claim, DSI, Shipment | [`claim_evidence_apply.py · _parse_date @56`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L56), [`shipment_evidence_import.py · _parse_date @106`](../../apps/api/app/services/imports/shipment_evidence_import.py#L106), [`distributor_sales_inventory.py · _parse_date @291`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L291) |
| 160 | same-job, same name | DSI, Historical line-up, Sell-through | [`historical_lineup.py · _parse_decimal @119`](../../apps/api/app/services/imports/historical_lineup.py#L119), [`distributor_sales_inventory.py · _parse_decimal @361`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L361), [`customer_sell_through_flat.py · _parse_decimal @201`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L201) |
| 218 | same-job, same name | CPOR historical | [`product_import_sync.py · _excel_serial_to_date @79`](../../apps/api/app/services/catalog/product_import_sync.py#L79), [`parser.py · _excel_serial_to_date @31`](../../apps/api/app/services/cpor/historical_import/parser.py#L31) |
| 235 | same-job, same name | CPOR payment, Shipment | [`parser.py · _cell_str @17`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L17), [`shipment_evidence_import.py · _cell_str @95`](../../apps/api/app/services/imports/shipment_evidence_import.py#L95) |
| 246 | same-job, same name | DSI, Historical line-up | [`historical_lineup.py · _clean_str @110`](../../apps/api/app/services/imports/historical_lineup.py#L110), [`distributor_sales_inventory.py · _clean_str @252`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L252) |
| 302 | same-job, same-job | Historical line-up, Product Master | [`historical_lineup.py · _norm_token @103`](../../apps/api/app/services/imports/historical_lineup.py#L103), [`product_master_gap_resolve.py · _norm_token @41`](../../apps/api/app/services/imports/product_master_gap_resolve.py#L41) |
| 303 | same-job, same-job | Sell-through, Shipment | [`customer_sell_through_flat.py · _row_dict @899`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L899), [`shipment_evidence_import.py · _row_dict @152`](../../apps/api/app/services/imports/shipment_evidence_import.py#L152) |

### Staging write

| Implementation | Importers on this path |
|---|---|
| [`pipeline.py · _process_customer_master @222`](../../apps/api/app/ingestion/pipeline.py#L222) | Customer master |
| [`pipeline.py · _process_distributor_master @546`](../../apps/api/app/ingestion/pipeline.py#L546) | Distributor master |
| [`lineup_case_parser.py · parse_current_lineup_file @676`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L676) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`lineup_case_parser.py · parse_current_lineup_file @736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`staging.py · upsert_historical_staging_lines @106`](../../apps/api/app/services/cpor/historical_import/staging.py#L106) | CPOR historical cases |
| [`staging.py · upsert_payment_staging_lines @40`](../../apps/api/app/services/cpor/payment_evidence/staging.py#L40) | CPOR payment evidence |
| [`customer_sell_through.py · _handle_flat @1734`](../../apps/api/app/services/imports/customer_sell_through.py#L1734) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through.py · _ingest_parse_result @1155`](../../apps/api/app/services/imports/customer_sell_through.py#L1155) | Sell-through, single customer |
| [`distributor_sales_inventory.py · _commit_dsi_validate_chunk @1836`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1836) | Distributor sales and inventory |
| [`distributor_sales_inventory.py · _flush_dsi_staging_batch @1758`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1758) | Distributor sales and inventory |
| [`historical_lineup.py · process_historical_lineup_import @556`](../../apps/api/app/services/imports/historical_lineup.py#L556) | Historical line-up |
| [`historical_lineup.py · process_historical_lineup_import @806`](../../apps/api/app/services/imports/historical_lineup.py#L806) | Historical line-up |
| [`pm_staging.py · persist_pm_staged_row_count @76`](../../apps/api/app/services/imports/pm_staging.py#L76) | Product Master |
| [`product_master_workflow.py · _bulk_insert_row_results @638`](../../apps/api/app/services/imports/product_master_workflow.py#L638) | Product Master |
| [`shipment_evidence_import.py · _flush_shipment_line_batch @1001`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1001) | Shipment evidence, Shipment evidence by mailbox |

ASSERTED — the scoped graph filter returned no duplicate group for this stage.

### Product resolution

| Implementation | Importers on this path |
|---|---|
| [`competition.py · import_comp_prices @183`](../../apps/api/app/api/v1/endpoints/competition.py#L183) | Competitor prices (JSON) |
| [`pipeline.py · _process_inventory_sku_gate @141`](../../apps/api/app/ingestion/pipeline.py#L141) | Legacy inventory SKU gate |
| [`lineup_bulk_backfill_preview.py · _resolve_rows_products @176`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L176) | Bulk line-up backfill |
| [`lineup_case_parser.py · _parse_file_to_row_dicts @322`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L322) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`sku_economics_import.py · build_product_index @200`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L200) | SKU economics / cost |
| [`sku_economics_import.py · resolve_product_id @215`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L215) | SKU economics / cost |
| [`claim_evidence.py · resolve_claim_product_id @28`](../../apps/api/app/services/cpor/claim_evidence.py#L28) | CPOR claim evidence |
| [`resolve.py · resolve_staging_entities @358`](../../apps/api/app/services/cpor/historical_import/resolve.py#L358) | CPOR historical cases |
| [`resolve.py · suggest_product_token @235`](../../apps/api/app/services/cpor/historical_import/resolve.py#L235) | CPOR historical cases |
| [`cst_article_alias_import.py · import_article_alias_rows @271`](../../apps/api/app/services/imports/cst_article_alias_import.py#L271) | CST article aliases |
| [`customer_sell_through.py · older_column_match @378`](../../apps/api/app/services/imports/customer_sell_through.py#L378) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through.py · resolve_line_product @533`](../../apps/api/app/services/imports/customer_sell_through.py#L533) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`distributor_sales_inventory.py · _resolve_product @951`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L951) | Distributor sales and inventory |
| [`distributor_sales_inventory.py · _shipment_disambiguate_product_id @902`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L902) | Distributor sales and inventory |
| [`historical_lineup.py · process_historical_lineup_import @677`](../../apps/api/app/services/imports/historical_lineup.py#L677) | Historical line-up |
| [`pm_staging.py · batch_load_dim_products_by_sku @88`](../../apps/api/app/services/imports/pm_staging.py#L88) | Product Master |
| [`product_resolution_standard.py · apply_customer_memory @674`](../../apps/api/app/services/imports/product_resolution_standard.py#L674) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`product_resolution_standard.py · resolve_product_by_identifiers @482`](../../apps/api/app/services/imports/product_resolution_standard.py#L482) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`shipment_evidence_import.py · resolve_product_for_evidence @389`](../../apps/api/app/services/imports/shipment_evidence_import.py#L389) | Shipment evidence, Shipment evidence by mailbox |

ASSERTED — the scoped graph filter returned no duplicate group for this stage.

### Customer resolution

| Implementation | Importers on this path |
|---|---|
| [`pipeline.py · _process_customer_master @222`](../../apps/api/app/ingestion/pipeline.py#L222) | Customer master |
| [`lineup_case_parser.py · _parse_file_to_row_dicts @334`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L334) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`pipeline.py · resolve_customer_tokens @212`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L212) | Customer calendar |
| [`resolve.py · resolve_staging_entities @358`](../../apps/api/app/services/cpor/historical_import/resolve.py#L358) | CPOR historical cases |
| [`resolve.py · resolve_payment_staging @20`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L20) | CPOR payment evidence |
| [`cst_article_alias_import.py · _resolve_customer_id @130`](../../apps/api/app/services/imports/cst_article_alias_import.py#L130) | CST article aliases |
| [`cst_feed_customers.py · approved_customer_ids @52`](../../apps/api/app/services/imports/cst_feed_customers.py#L52) | Sell-through, group or ad hoc |
| [`cst_mapping_candidates.py · job_customer_decisions @627`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L627) | Sell-through, group or ad hoc |
| [`customer_sell_through.py · _handle_flat @1427`](../../apps/api/app/services/imports/customer_sell_through.py#L1427) | Sell-through, group or ad hoc |
| [`customer_sell_through.py · resolve_customer_id_for_job @216`](../../apps/api/app/services/imports/customer_sell_through.py#L216) | Sell-through, single customer |
| [`distributor_sales_inventory.py · _resolve_customer_from_cache @1474`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1474) | Distributor sales and inventory |
| [`historical_lineup.py · process_historical_lineup_import @582`](../../apps/api/app/services/imports/historical_lineup.py#L582) | Historical line-up |
| [`shipment_resolved_entities.py · resolve_shipment_customer_id_from_token @41`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L41) | Shipment evidence, Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 151 | same-job, same name | Sell-through | [`facts_upsert.py · resolve_customer_id @61`](../../apps/api/app/services/facts_upsert.py#L61), [`cst_article_alias_import.py · _resolve_customer_id @130`](../../apps/api/app/services/imports/cst_article_alias_import.py#L130), [`forecasts.py · _resolve_customer_id @74`](../../apps/api/app/api/v1/endpoints/forecasts.py#L74) |
| 158 | same-job, same name | DSI, Shipment | [`shipment_evidence_customer_token_naming.py · _norm_key @23`](../../apps/api/app/services/imports/shipment_evidence_customer_token_naming.py#L23), [`distributor_sales_inventory.py · _norm_key @186`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L186), [`dsi_customer_intelligence.py · _norm_key @25`](../../apps/api/app/services/imports/dsi_customer_intelligence.py#L25) |
| 221 | same-job, same name | Line-up, Sell-through | [`new_customer_proposal.py · list_reporting_customers @271`](../../apps/api/app/services/lineup/new_customer_proposal.py#L271), [`cst_layouts.py · list_reporting_customers @534`](../../apps/api/app/services/imports/cst_layouts.py#L534) |
| 240 | same-job, same name | Shipment | [`shipment_customer_alias_scope.py · _source_tokens_from_context @23`](../../apps/api/app/services/imports/shipment_customer_alias_scope.py#L23), [`shipment_evidence_steward_ops.py · _source_tokens_from_context @76`](../../apps/api/app/services/imports/shipment_evidence_steward_ops.py#L76) |
| 257 | same-job, same name | DSI | [`dsi_steward_candidate_ops.py · generate_tmp_customer_code @576`](../../apps/api/app/services/imports/dsi_steward_candidate_ops.py#L576), [`customers.py · _generate_tmp_customer_code @227`](../../apps/api/app/api/v1/endpoints/customers.py#L227) |

### Location resolution

| Implementation | Importers on this path |
|---|---|
| [`cst_candidate_suggestions.py · suggest_cst_location_token @317`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L317) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through.py · _handle_flat @1686`](../../apps/api/app/services/imports/customer_sell_through.py#L1686) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_geo_resolution_cache.py · resolve_source_geo_from_ctx_cached @175`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L175) | Distributor sales and inventory |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 26 | copy-paste, similarity 0.92 | DSI | [`dsi_geo_resolution_cache.py · _alias_channel_id_from_rows @24`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L24), [`dsi_geo_resolution_cache.py · _alias_region_id_from_rows @35`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L35) |
| 35 | copy-paste, similarity 0.86 | DSI | [`distributor_sales_inventory.py · _channel_raw_for_dsi @201`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L201), [`distributor_sales_inventory.py · _region_raw_for_dsi @239`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L239) |
| 98 | same-job, similarity 0.61 | DSI | [`dsi_plan_build_context.py · resolve_source_geo_from_ctx_cached @287`](../../apps/api/app/services/imports/dsi_plan_build_context.py#L287), [`dsi_resolution_plan.py · _resolve_source_geo_from_ctx @255`](../../apps/api/app/services/imports/dsi_resolution_plan.py#L255), [`dsi_geo_resolution_cache.py · resolve_source_geo_from_ctx_cached @175`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L175) |
| 245 | same-job, same name | DSI | [`dsi_plan_build_context.py · resolve_source_geo_from_ctx_cached @287`](../../apps/api/app/services/imports/dsi_plan_build_context.py#L287), [`dsi_geo_resolution_cache.py · resolve_source_geo_from_ctx_cached @175`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L175) |
| 300 | same-job, same-job | Sell-through | [`cst_candidate_suggestions.py · _location_token_key @45`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L45), [`cst_mapping_candidates.py · _location_token_key @110`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L110) |

### Distributor resolution

| Implementation | Importers on this path |
|---|---|
| [`pipeline.py · _process_distributor_master @546`](../../apps/api/app/ingestion/pipeline.py#L546) | Distributor master |
| [`lineup_case_parser.py · _build_distributor_map @180`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L180) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`resolve.py · resolve_staging_entities @358`](../../apps/api/app/services/cpor/historical_import/resolve.py#L358) | CPOR historical cases |
| [`resolve.py · resolve_payment_staging @20`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L20) | CPOR payment evidence |
| [`distributor_sales_inventory.py · _resolve_distributor_strict_from_cache @1245`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1245) | Distributor sales and inventory |
| [`historical_lineup.py · process_historical_lineup_import @631`](../../apps/api/app/services/imports/historical_lineup.py#L631) | Historical line-up |
| [`shipment_evidence_import.py · resolve_distributor_for_evidence @434`](../../apps/api/app/services/imports/shipment_evidence_import.py#L434) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_resolved_entities.py · resolve_shipment_distributor_id_from_line @65`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L65) | Shipment evidence, Shipment evidence by mailbox |

ASSERTED — the scoped graph filter returned no duplicate group for this stage.

### Candidates and suggestions

| Implementation | Importers on this path |
|---|---|
| [`lineup_entity_resolution.py · collect_entity_resolution_candidates @179`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L179) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`resolve.py · enrich_unresolved_candidate @281`](../../apps/api/app/services/cpor/historical_import/resolve.py#L281) | CPOR historical cases |
| [`resolve.py · mark_shell_case_for_code @223`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L223) | CPOR payment evidence |
| [`resolve.py · payment_job_summary @240`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L240) | CPOR payment evidence |
| [`cst_article_alias_import.py · import_article_alias_rows @197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197) | CST article aliases |
| [`cst_candidate_suggestions.py · build_cst_suggestions_for_candidate @401`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L401) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`cst_mapping_candidates.py · upsert_cst_mapping_candidates @308`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L308) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`distributor_sales_inventory.py · process_distributor_sales_inventory @3240`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L3240) | Distributor sales and inventory |
| [`dsi_mapping_candidates_list.py · list_dsi_mapping_candidates_sync @104`](../../apps/api/app/services/imports/dsi_mapping_candidates_list.py#L104) | Distributor sales and inventory |
| [`dsi_resolution_plan.py · plan_dsi_candidate_sync @491`](../../apps/api/app/services/imports/dsi_resolution_plan.py#L491) | Distributor sales and inventory |
| [`dsi_resolution_plan_compute_sync.py · run_dsi_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14) | Distributor sales and inventory |
| [`shipment_evidence_import.py · _rebuild_shipment_customer_candidates @725`](../../apps/api/app/services/imports/shipment_evidence_import.py#L725) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_evidence_import.py · _rebuild_shipment_distributor_candidates @507`](../../apps/api/app/services/imports/shipment_evidence_import.py#L507) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_mapping_candidates_list.py · list_shipment_mapping_candidates_sync @128`](../../apps/api/app/services/imports/shipment_mapping_candidates_list.py#L128) | Shipment evidence, Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 30 | copy-paste, similarity 1.0 | CPOR historical, Sell-through | [`resolve.py · _product_label @88`](../../apps/api/app/services/cpor/historical_import/resolve.py#L88), [`cst_candidate_suggestions.py · _product_label @172`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L172) |
| 159 | same-job, same name | DSI, Shipment | [`shipment_customer_alias_scope.py · _first_sample_raw @34`](../../apps/api/app/services/imports/shipment_customer_alias_scope.py#L34), [`shipment_evidence_steward_ops.py · _first_sample_raw @65`](../../apps/api/app/services/imports/shipment_evidence_steward_ops.py#L65), [`dsi_steward_candidate_ops.py · _first_sample_raw @70`](../../apps/api/app/services/imports/dsi_steward_candidate_ops.py#L70) |
| 231 | same-job, same name | CPOR historical, Sell-through | [`resolve.py · _product_label @88`](../../apps/api/app/services/cpor/historical_import/resolve.py#L88), [`cst_candidate_suggestions.py · _product_label @172`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L172) |
| 232 | same-job, same name | CPOR historical, Sell-through | [`resolve.py · _suggestion @100`](../../apps/api/app/services/cpor/historical_import/resolve.py#L100), [`cst_candidate_suggestions.py · _suggestion @61`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L61) |
| 233 | same-job, same name | CPOR historical, Sell-through | [`resolution_plan.py · _plan_row_from_candidate @32`](../../apps/api/app/services/cpor/historical_import/resolution_plan.py#L32), [`cst_resolution_plan.py · _plan_row_from_candidate @49`](../../apps/api/app/services/imports/cst_resolution_plan.py#L49) |
| 238 | same-job, same name | DSI, Shipment | [`shipment_mapping_candidates_list.py · _serialize_candidate @46`](../../apps/api/app/services/imports/shipment_mapping_candidates_list.py#L46), [`dsi_mapping_candidates_list.py · _serialize_candidate @27`](../../apps/api/app/services/imports/dsi_mapping_candidates_list.py#L27) |
| 239 | same-job, same name | DSI, Shipment | [`shipment_mapping_candidates_list.py · _apply_list_filters @82`](../../apps/api/app/services/imports/shipment_mapping_candidates_list.py#L82), [`dsi_mapping_candidates_list.py · _apply_list_filters @49`](../../apps/api/app/services/imports/dsi_mapping_candidates_list.py#L49) |

### Compute resolution plan

| Implementation | Importers on this path |
|---|---|
| [`resolution_plan_compute_sync.py · run_cpor_historical_resolution_plan_compute_sync @14`](../../apps/api/app/services/cpor/historical_import/resolution_plan_compute_sync.py#L14) | CPOR historical cases |
| [`cst_resolution_plan.py · build_cst_resolution_plan_sync @74`](../../apps/api/app/services/imports/cst_resolution_plan.py#L74) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`cst_resolution_plan_compute_sync.py · run_cst_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L14) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_resolution_plan.py · build_dsi_resolution_plan_effective_sync @1581`](../../apps/api/app/services/imports/dsi_resolution_plan.py#L1581) | Distributor sales and inventory |
| [`dsi_resolution_plan_compute_sync.py · run_dsi_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14) | Distributor sales and inventory |
| [`shipment_resolution_plan.py · build_shipment_resolution_plan_effective_sync @476`](../../apps/api/app/services/imports/shipment_resolution_plan.py#L476) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_resolution_plan_compute_sync.py · run_shipment_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/shipment_resolution_plan_compute_sync.py#L14) | Shipment evidence |
| [`shipment_intake.py · apply_unattended_provisionals @145`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L145) | Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 15 | copy-paste, similarity 1.0 | Sell-through, Shipment | [`shipment_resolution_plan_compute_sync.py @1`](../../apps/api/app/services/imports/shipment_resolution_plan_compute_sync.py#L1), [`cst_resolution_plan_compute_sync.py @1`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L1) |
| 111 | same-job, similarity 0.56 | CPOR historical, Sell-through, Shipment | [`resolution_plan_compute_sync.py · run_cpor_historical_resolution_plan_compute_sync @14`](../../apps/api/app/services/cpor/historical_import/resolution_plan_compute_sync.py#L14), [`shipment_resolution_plan_compute_sync.py · run_shipment_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/shipment_resolution_plan_compute_sync.py#L14), [`cst_resolution_plan_compute_sync.py · run_cst_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L14) |
| 118 | copy-paste, similarity 0.987 | CPOR historical | [`imports.py · cst_resolution_plan_compute_async @3095`](../../apps/api/app/api/v1/endpoints/imports.py#L3095), [`cpor_historical_import.py · historical_resolution_plan_compute_async @606`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L606) |
| 228 | same-job, same name | CPOR historical | [`resolution_plan_enqueue.py · run_cpor_historical_resolution_plan_compute_sync @49`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L49), [`resolution_plan_compute_sync.py · run_cpor_historical_resolution_plan_compute_sync @14`](../../apps/api/app/services/cpor/historical_import/resolution_plan_compute_sync.py#L14) |
| 236 | same-job, same name | Sell-through | [`cst_resolution_plan_enqueue.py · run_cst_resolution_plan_compute_sync @44`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L44), [`cst_resolution_plan_compute_sync.py · run_cst_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L14) |
| 248 | same-job, same name | Shipment | [`shipment_bulk_steward_enqueue.py · run_shipment_resolution_plan_compute_sync @136`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L136), [`shipment_resolution_plan_compute_sync.py · run_shipment_resolution_plan_compute_sync @14`](../../apps/api/app/services/imports/shipment_resolution_plan_compute_sync.py#L14) |
| 252 | same-job, same name | DSI, Shipment | [`dsi_resolution_plan.py · _plan_common @476`](../../apps/api/app/services/imports/dsi_resolution_plan.py#L476), [`shipment_resolution_plan.py · _plan_common @53`](../../apps/api/app/services/imports/shipment_resolution_plan.py#L53) |

### Apply resolution plan

| Implementation | Importers on this path |
|---|---|
| [`lineup_entity_resolution.py · apply_entity_resolutions @339`](../../apps/api/app/services/commercial_planner/lineup_entity_resolution.py#L339) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`resolution_plan_apply_sync.py · run_cpor_historical_resolution_plan_apply_orchestrator @34`](../../apps/api/app/services/cpor/historical_import/resolution_plan_apply_sync.py#L34) | CPOR historical cases |
| [`cst_resolution_plan_apply_sync.py · run_cst_resolution_plan_apply_orchestrator @46`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L46) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_resolution_plan_apply_sync.py · run_dsi_resolution_plan_apply_orchestrator @229`](../../apps/api/app/services/imports/dsi_resolution_plan_apply_sync.py#L229) | Distributor sales and inventory |
| [`shipment_resolution_plan_apply_sync.py · run_shipment_resolution_plan_apply_orchestrator @44`](../../apps/api/app/services/imports/shipment_resolution_plan_apply_sync.py#L44) | Shipment evidence |
| [`shipment_intake.py · apply_unattended_provisionals @140`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L140) | Shipment evidence by mailbox |
| [`shipment_intake.py · apply_unattended_provisionals @155`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L155) | Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 92 | copy-paste, similarity 1.0 | CPOR historical, Sell-through | [`resolution_plan_apply_sync.py · run_cpor_historical_resolution_plan_apply_sync @94`](../../apps/api/app/services/cpor/historical_import/resolution_plan_apply_sync.py#L94), [`cst_resolution_plan_apply_sync.py · run_cst_resolution_plan_apply_sync @110`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L110) |
| 141 | same-job, same name | CPOR historical, DSI, Sell-through, Shipment | [`resolution_plan_apply_sync.py · _empty_combined @24`](../../apps/api/app/services/cpor/historical_import/resolution_plan_apply_sync.py#L24), [`dsi_resolution_plan_apply_sync.py · _empty_combined @92`](../../apps/api/app/services/imports/dsi_resolution_plan_apply_sync.py#L92), [`shipment_resolution_plan_apply_sync.py · _empty_combined @33`](../../apps/api/app/services/imports/shipment_resolution_plan_apply_sync.py#L33), [`cst_resolution_plan_apply_sync.py · _empty_combined @24`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L24) |
| 229 | same-job, same name | CPOR historical | [`resolution_plan_enqueue.py · run_cpor_historical_resolution_plan_apply_sync @58`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L58), [`resolution_plan_apply_sync.py · run_cpor_historical_resolution_plan_apply_sync @94`](../../apps/api/app/services/cpor/historical_import/resolution_plan_apply_sync.py#L94) |
| 237 | same-job, same name | Sell-through | [`cst_resolution_plan_enqueue.py · run_cst_resolution_plan_apply_sync @53`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L53), [`cst_resolution_plan_apply_sync.py · run_cst_resolution_plan_apply_sync @110`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L110) |
| 247 | same-job, same name | Shipment | [`shipment_bulk_steward_enqueue.py · run_shipment_bulk_ignore_sync @119`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L119), [`shipment_bulk_ignore_sync.py · run_shipment_bulk_ignore_sync @17`](../../apps/api/app/services/imports/shipment_bulk_ignore_sync.py#L17) |
| 249 | same-job, same name | Shipment | [`shipment_bulk_steward_enqueue.py · run_shipment_resolution_plan_apply_sync @149`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L149), [`shipment_resolution_plan_apply_sync.py · run_shipment_resolution_plan_apply_sync @248`](../../apps/api/app/services/imports/shipment_resolution_plan_apply_sync.py#L248) |

### Enqueue resolution plan

| Implementation | Importers on this path |
|---|---|
| [`resolution_plan_enqueue.py · enqueue_cpor_resolution_plan_task @67`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L67) | CPOR historical cases |
| [`cst_resolution_plan_enqueue.py · enqueue_cst_resolution_plan_task @62`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L62) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_resolution_plan_enqueue.py · enqueue_dsi_resolution_plan_apply @77`](../../apps/api/app/services/imports/dsi_resolution_plan_enqueue.py#L77) | Distributor sales and inventory |
| [`dsi_resolution_plan_enqueue.py · enqueue_dsi_resolution_plan_compute @152`](../../apps/api/app/services/imports/dsi_resolution_plan_enqueue.py#L152) | Distributor sales and inventory |
| [`shipment_bulk_steward_enqueue.py · enqueue_shipment_bulk_task @165`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L165) | Shipment evidence |
| [`shipment_intake.py · run_known_layout_pipeline @174`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L174) | Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 48 | copy-paste, similarity 0.8 | CPOR historical, Sell-through | [`resolution_plan_enqueue.py · enqueue_cpor_resolution_plan_task @67`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L67), [`cst_resolution_plan_enqueue.py · enqueue_cst_resolution_plan_task @62`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L62) |
| 49 | copy-paste, similarity 0.829 | CPOR historical | [`imports.py · _assert_cst_resolution_plan_dispatch_allowed @3022`](../../apps/api/app/api/v1/endpoints/imports.py#L3022), [`cpor_historical_import.py · _assert_cpor_resolution_plan_dispatch_allowed @119`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L119) |
| 70 | same-job, similarity 0.73 | CPOR historical, Sell-through, Shipment | [`resolution_plan_enqueue.py · enqueue_cpor_resolution_plan_task @67`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L67), [`cst_resolution_plan_enqueue.py · enqueue_cst_resolution_plan_task @62`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L62), [`shipment_bulk_steward_enqueue.py · enqueue_shipment_bulk_task @165`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L165), [`cst_steward_bulk_enqueue.py · enqueue_cst_bulk_task @49`](../../apps/api/app/services/imports/cst_steward_bulk_enqueue.py#L49) |
| 250 | same-job, same name | DSI | [`dsi_resolution_plan_enqueue.py · enqueue_dsi_resolution_plan_apply @77`](../../apps/api/app/services/imports/dsi_resolution_plan_enqueue.py#L77), [`mappings.py · _enqueue_dsi_resolution_plan_apply @1442`](../../apps/api/app/api/v1/endpoints/mappings.py#L1442) |
| 251 | same-job, same name | DSI | [`dsi_resolution_plan_enqueue.py · enqueue_dsi_resolution_plan_compute @152`](../../apps/api/app/services/imports/dsi_resolution_plan_enqueue.py#L152), [`mappings.py · _enqueue_dsi_resolution_plan_compute @1316`](../../apps/api/app/api/v1/endpoints/mappings.py#L1316) |

### Steward UI

| Implementation | Importers on this path |
|---|---|
| [`commercial_planner.py · post_lineup_entity_resolutions_apply @2650`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L2650) | Bulk line-up backfill, Current line-up, Unified line-up |
| [`CstArticleAliasesSection.tsx · CstArticleAliasesSection @176`](../../apps/web/src/app/%28app%29/admin/cst-steward/CstArticleAliasesSection.tsx#L176) | CST article aliases |
| [`CstImportJobResolutionSection.tsx · CstImportJobResolutionSection @202`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L202) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`DsiImportJobResolutionSection.tsx · DsiImportJobResolutionSection @80`](../../apps/web/src/app/%28app%29/admin/imports/DsiImportJobResolutionSection.tsx#L80) | Distributor sales and inventory |
| [`ShipmentImportJobResolutionSection.tsx · ShipmentImportJobResolutionSection @108`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L108) | Shipment evidence, Shipment evidence by mailbox |
| [`CporHistoricalImportJobResolutionSection.tsx · CporHistoricalImportJobResolutionSection @191`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L191) | CPOR historical cases |
| [`page.tsx · CporPaymentEvidenceImportPage @431`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/payment-evidence-import/page.tsx#L431) | CPOR payment evidence |
| [`CurrentLineupSection.tsx · CurrentLineupSection @2928`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L2928) | Bulk line-up backfill, Current line-up, Unified line-up |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 2 | copy-paste, similarity 0.884 | CPOR historical, Sell-through, Shipment | [`CstImportJobResolutionSection.tsx · cstPlanSummaryChips @121`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L121), [`ShipmentImportJobResolutionSection.tsx · shipmentSummaryChips @87`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L87), [`CporHistoricalImportJobResolutionSection.tsx · cporPlanSummaryChips @141`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L141) |
| 5 | copy-paste, similarity 1.0 | CPOR historical, Sell-through | [`cstImportSteward.config.ts · formatCstEntityTabLabel @109`](../../apps/web/src/app/%28app%29/admin/imports/cstImportSteward.config.ts#L109), [`cporHistoricalSteward.config.ts · formatCporEntityTabLabel @17`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/cporHistoricalSteward.config.ts#L17) |
| 18 | copy-paste, similarity 1.0 | CPOR historical, Sell-through, Shipment | [`CstImportJobResolutionSection.tsx · formatCstPlanApplySummary @102`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L102), [`ShipmentImportJobResolutionSection.tsx · formatShipmentPlanApplySummary @68`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L68), [`CporHistoricalImportJobResolutionSection.tsx · formatCporPlanApplySummary @122`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L122) |
| 20 | copy-paste, similarity 0.98 | DSI | [`DsiDuplicateSameEntityDialog.tsx · fileChannelLabel @43`](../../apps/web/src/app/%28app%29/admin/imports/dsi/DsiDuplicateSameEntityDialog.tsx#L43), [`dsiPlanFileGeoDisplay.ts · formatDsiPlanFileChannelLabel @14`](../../apps/web/src/app/%28app%29/admin/imports/dsi/dsiPlanFileGeoDisplay.ts#L14) |
| 23 | copy-paste, similarity 0.94 | DSI, Shipment | [`dsiEntityTabs.ts · dsiStewardFiltersMatchTabDefault @66`](../../apps/web/src/app/%28app%29/admin/imports/dsi/dsiEntityTabs.ts#L66), [`shipmentEntityTabs.ts · shipmentStewardFiltersMatchTabDefault @39`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityTabs.ts#L39) |
| 25 | copy-paste, similarity 0.92 | CPOR historical, Sell-through | [`cstBulkStewardTaskPoll.ts · pollCstBulkStewardTask @36`](../../apps/web/src/app/%28app%29/admin/imports/cstBulkStewardTaskPoll.ts#L36), [`cstResolutionPlanTaskPoll.ts · pollCstResolutionPlanTask @34`](../../apps/web/src/app/%28app%29/admin/imports/cstResolutionPlanTaskPoll.ts#L34), [`cporResolutionPlanTaskPoll.ts · pollCporResolutionPlanTask @38`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/cporResolutionPlanTaskPoll.ts#L38) |
| 39 | copy-paste, similarity 0.85 | Line-up, Shared steward UI | [`CurrentLineupSection.tsx · lineupCaseStatusLabel @738`](../../apps/web/src/features/commercial-planner/CurrentLineupSection.tsx#L738), [`plannerPageFormatters.ts · fmtFlag @46`](../../apps/web/src/features/commercial-planner/plannerPageFormatters.ts#L46), [`stewardResolutionPlanDisplay.tsx · formatPlanActionLabel @124`](../../apps/web/src/features/import-steward/stewardResolutionPlanDisplay.tsx#L124) |
| 53 | copy-paste, similarity 0.967 | CPOR historical, Sell-through, Shipment | [`cstImportSteward.config.ts · formatCstEntityTabLabel @109`](../../apps/web/src/app/%28app%29/admin/imports/cstImportSteward.config.ts#L109), [`shipmentEntityTabs.ts · formatShipmentEntityTabLabel @59`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityTabs.ts#L59), [`cporHistoricalSteward.config.ts · formatCporEntityTabLabel @17`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/cporHistoricalSteward.config.ts#L17) |
| 63 | same-job, similarity 0.77 | CPOR historical, DSI, Sell-through, Shipment | [`cstBulkStewardTaskPoll.ts · pollCstBulkStewardTask @36`](../../apps/web/src/app/%28app%29/admin/imports/cstBulkStewardTaskPoll.ts#L36), [`cstResolutionPlanTaskPoll.ts · pollCstResolutionPlanTask @34`](../../apps/web/src/app/%28app%29/admin/imports/cstResolutionPlanTaskPoll.ts#L34), [`dsiBulkProvisionalPoll.ts · pollDsiBulkProvisionalTask @13`](../../apps/web/src/app/%28app%29/admin/imports/dsi/dsiBulkProvisionalPoll.ts#L13), [`shipmentBulkTaskPoll.ts · pollShipmentBulkTask @23`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentBulkTaskPoll.ts#L23), [`cporResolutionPlanTaskPoll.ts · pollCporResolutionPlanTask @38`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/cporResolutionPlanTaskPoll.ts#L38) |
| 66 | same-job, similarity 0.76 | DSI, Shipment | [`dsiAsyncPipelineRun.ts · notifyDsiAsyncPipelineStarted @8`](../../apps/web/src/app/%28app%29/admin/imports/dsi/dsiAsyncPipelineRun.ts#L8), [`shipmentSteward.engineConfig.ts · notifyShipmentAsyncPipelineStarted @31`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentSteward.engineConfig.ts#L31) |
| 78 | copy-paste, similarity 0.986 | CPOR historical, Sell-through, Shipment | [`CstImportJobResolutionSection.tsx · ConfidenceBandCell @177`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L177), [`shipmentResolutionWorkspaceTableProps.tsx · ShipmentPlanConfidenceBandCell @31`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentResolutionWorkspaceTableProps.tsx#L31), [`CporHistoricalImportJobResolutionSection.tsx · ConfidenceBandCell @161`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L161) |
| 87 | same-job, similarity 0.66 | DSI, Shipment | [`useDsiCandidatesPage.ts · useDsiCandidatesPage @22`](../../apps/web/src/app/%28app%29/admin/imports/dsi/useDsiCandidatesPage.ts#L22), [`useShipmentCandidatesPage.ts · useShipmentCandidatesPage @19`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/useShipmentCandidatesPage.ts#L19) |
| 91 | same-job, similarity 0.64 | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · matchesParty @100`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L100), [`stewardCandidateFilterLogic.ts · matchesParty @162`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L162) |
| 119 | same-job, similarity 0.53 | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · matchesQueue @83`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L83), [`PoAutoLinkProposalsSection.tsx · matchesBucket @147`](../../apps/web/src/features/commercial-planner/PoAutoLinkProposalsSection.tsx#L147), [`stewardCandidateFilterLogic.ts · matchesQueue @136`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L136) |
| 121 | same-job, similarity 0.52 | DSI, Shipment | [`useDsiEntityTabCounts.ts · useDsiEntityTabCounts @32`](../../apps/web/src/app/%28app%29/admin/imports/dsi/useDsiEntityTabCounts.ts#L32), [`useShipmentEntityTabCounts.ts · useShipmentEntityTabCounts @18`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/useShipmentEntityTabCounts.ts#L18) |
| 149 | same-job, same name | CPOR historical, DSI, Sell-through | [`CstImportJobResolutionSection.tsx · emptyCounts @77`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L77), [`useDsiEntityTabCounts.ts · emptyCounts @25`](../../apps/web/src/app/%28app%29/admin/imports/dsi/useDsiEntityTabCounts.ts#L25), [`CporHistoricalImportJobResolutionSection.tsx · emptyCounts @75`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L75) |
| 172 | same-job, same name | CPOR historical, Sell-through | [`CstImportJobResolutionSection.tsx · ConfidenceBandCell @177`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L177), [`CporHistoricalImportJobResolutionSection.tsx · ConfidenceBandCell @161`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L161) |
| 174 | same-job, same name | DSI, Shipment | [`dsiStewardCandidateFilterLogic.ts · contextPossibleDuplicateOf @120`](../../apps/web/src/app/%28app%29/admin/imports/dsi/dsiStewardCandidateFilterLogic.ts#L120), [`shipmentEntityStewardFilters.ts · contextPossibleDuplicateOf @46`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L46) |
| 175 | same-job, same name | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · defaultStewardCandidateFilterState @27`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L27), [`stewardCandidateFilterLogic.ts · defaultStewardCandidateFilterState @32`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L32) |
| 176 | same-job, same name | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · matchesQueue @83`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L83), [`stewardCandidateFilterLogic.ts · matchesQueue @136`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L136) |
| 177 | same-job, same name | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · matchesEntity @92`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L92), [`stewardCandidateFilterLogic.ts · matchesEntity @150`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L150) |
| 178 | same-job, same name | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · matchesParty @100`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L100), [`stewardCandidateFilterLogic.ts · matchesParty @162`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L162) |
| 179 | same-job, same name | Shared steward UI, Shipment | [`shipmentEntityStewardFilters.ts · matchesToggles @109`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/shipmentEntityStewardFilters.ts#L109), [`stewardCandidateFilterLogic.ts · matchesToggles @179`](../../apps/web/src/features/import-steward/stewardCandidateFilterLogic.ts#L179) |

### Apply and fact write

| Implementation | Importers on this path |
|---|---|
| [`commercial_planner.py · sync_lineup_case_to_plan @4507`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L4507) | Current line-up, Unified line-up |
| [`competition.py · import_comp_prices @190`](../../apps/api/app/api/v1/endpoints/competition.py#L190) | Competitor prices (JSON) |
| [`listing_capture.py · post_import_csv @527`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L527) | Listing registry CSV |
| [`pipeline.py · _process_customer_master @222`](../../apps/api/app/ingestion/pipeline.py#L222) | Customer master |
| [`pipeline.py · _process_distributor_master @546`](../../apps/api/app/ingestion/pipeline.py#L546) | Distributor master |
| [`pipeline.py · _process_inventory_sku_gate @141`](../../apps/api/app/ingestion/pipeline.py#L141) | Legacy inventory SKU gate |
| [`pipeline.py · _process_stub @201`](../../apps/api/app/ingestion/pipeline.py#L201) | customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`product_import_sync.py · sync_bulk_upsert_products_from_rows @261`](../../apps/api/app/services/catalog/product_import_sync.py#L261) | Product Master |
| [`lineup_bulk_backfill_apply.py · apply_bulk_lineup_batch_sync @322`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L322) | Bulk line-up backfill |
| [`lineup_case_parser.py · parse_current_lineup_file @504`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L504) | Current line-up, Unified line-up |
| [`sku_economics_import.py · apply_sku_economics_import @403`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L403) | SKU economics / cost |
| [`sku_economics_import.py · apply_sku_economics_import @432`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L432) | SKU economics / cost |
| [`sku_economics_import.py · apply_sku_economics_import @446`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L446) | SKU economics / cost |
| [`claim_evidence_apply.py · apply_claim_evidence_to_case @230`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L230) | CPOR claim evidence |
| [`pipeline.py · apply_upload @409`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L409) | Customer calendar |
| [`apply_sync.py · run_cpor_historical_apply_sync @51`](../../apps/api/app/services/cpor/historical_import/apply_sync.py#L51) | CPOR historical cases |
| [`apply_sync.py · run_cpor_payment_apply_sync @90`](../../apps/api/app/services/cpor/payment_evidence/apply_sync.py#L90) | CPOR payment evidence |
| [`cst_article_alias_import.py · confirm_scm_unique_proposed @345`](../../apps/api/app/services/imports/cst_article_alias_import.py#L345) | CST article aliases |
| [`cst_article_alias_import.py · import_article_alias_rows @197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197) | CST article aliases |
| [`customer_sell_through_apply.py · apply_customer_sellthrough_staging @653`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L653) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through_apply.py · group_cst_fact_rows @244`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L244) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`distributor_sales_inventory.py · upsert_dsi_facts_for_staging_job @3926`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L3926) | Distributor sales and inventory |
| [`dsi_apply_sync.py · run_dsi_apply_sync @36`](../../apps/api/app/services/imports/dsi_apply_sync.py#L36) | Distributor sales and inventory |
| [`historical_lineup.py · process_historical_lineup_import @453`](../../apps/api/app/services/imports/historical_lineup.py#L453) | Historical line-up |
| [`product_master_workflow.py · commit_product_master_sync @1370`](../../apps/api/app/services/imports/product_master_workflow.py#L1370) | Product Master |
| [`shipment_apply_sync.py · run_shipment_apply_sync @154`](../../apps/api/app/services/imports/shipment_apply_sync.py#L154) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_inbound_facts.py · upsert_inbound_shipment_facts_for_job @463`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L463) | Shipment evidence, Shipment evidence by mailbox |
| [`registry.py · create_listing @66`](../../apps/api/app/services/listing_capture/registry.py#L66) | Listing registry CSV |
| [`shipment_intake.py · run_known_layout_pipeline @175`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L175) | Shipment evidence by mailbox |

ASSERTED — the scoped graph filter returned no duplicate group for this stage.

### Supersession or replacement

| Implementation | Importers on this path |
|---|---|
| [`lineup_bulk_backfill_apply.py · _resolve_existing_case_collisions @167`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L167) | Bulk line-up backfill |
| [`lineup_bulk_backfill_preview.py · detect_supersession_collisions @592`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L592) | Bulk line-up backfill |
| [`lineup_case_supersession.py · decide_replacement_supersession @117`](../../apps/api/app/services/commercial_planner/lineup_case_supersession.py#L117) | Current line-up, Unified line-up |
| [`claim_evidence.py · claim_evidence_source_key @13`](../../apps/api/app/services/cpor/claim_evidence.py#L13) | CPOR claim evidence |
| [`claim_evidence_apply.py · apply_claim_evidence_to_case @231`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L231) | CPOR claim evidence |
| [`pipeline.py · apply_upload @409`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L409) | Customer calendar |
| [`customer_sell_through_supersede.py · record_same_key_replacements @220`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L220) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`customer_sell_through_supersede.py · supersede_restated_rows @357`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L357) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`dsi_line_supersede.py · before_write @83`](../../apps/api/app/services/imports/dsi_line_supersede.py#L83) | Distributor sales and inventory |
| [`shipment_evidence_import.py · _purge_orphan_shipment_evidence_lines @984`](../../apps/api/app/services/imports/shipment_evidence_import.py#L984) | Shipment evidence, Shipment evidence by mailbox |
| [`shipment_inbound_facts.py · _upsert_shipped_chunk @319`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L319) | Shipment evidence, Shipment evidence by mailbox |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 256 | same-job, same name | DSI, Sell-through | [`dsi_line_supersede.py · source_identity @178`](../../apps/api/app/services/imports/dsi_line_supersede.py#L178), [`customer_sell_through_apply.py · _source_identity @111`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L111) |

### Progress and background work

| Implementation | Importers on this path |
|---|---|
| [`commercial_planner.py · sku_economics_import_apply @1710`](../../apps/api/app/api/v1/endpoints/commercial_planner.py#L1710) | SKU economics / cost |
| [`competition.py · import_comp_prices @166`](../../apps/api/app/api/v1/endpoints/competition.py#L166) | Competitor prices (JSON) |
| [`cpor_cases.py · import_claim_evidence @2300`](../../apps/api/app/api/v1/endpoints/cpor_cases.py#L2300) | CPOR claim evidence |
| [`cpor_customer_calendar.py · apply_calendar_upload @201`](../../apps/api/app/api/v1/endpoints/cpor_customer_calendar.py#L201) | Customer calendar |
| [`cpor_historical_import.py · _dispatch_cpor_historical_apply @172`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L172) | CPOR historical cases |
| [`cpor_payment_evidence.py · apply_job @217`](../../apps/api/app/api/v1/endpoints/cpor_payment_evidence.py#L217) | CPOR payment evidence |
| [`cst_steward.py · import_article_aliases @423`](../../apps/api/app/api/v1/endpoints/cst_steward.py#L423) | CST article aliases |
| [`imports.py · _dispatch_cst_upload_job @1503`](../../apps/api/app/api/v1/endpoints/imports.py#L1503) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`imports.py · get_dsi_job_progress @1979`](../../apps/api/app/api/v1/endpoints/imports.py#L1979) | Distributor sales and inventory |
| [`listing_capture.py · post_import_csv @518`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L518) | Listing registry CSV |
| [`pipeline.py · process_import_job_sync @700`](../../apps/api/app/ingestion/pipeline.py#L700) | CPOR payment evidence, Customer master, Distributor master, Historical line-up, Legacy inventory SKU gate, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`lineup_bulk_backfill_api.py · execute_bulk_lineup_apply @70`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_api.py#L70) | Bulk line-up backfill |
| [`lineup_bulk_backfill_api.py · execute_bulk_lineup_apply @119`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_api.py#L119) | Bulk line-up backfill |
| [`lineup_bulk_backfill_apply.py · _create_case_and_maybe_parse @236`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_apply.py#L236) | Bulk line-up backfill |
| [`lineup_parse_dispatch.py · enqueue_lineup_parse_sync @97`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L97) | Current line-up, Unified line-up |
| [`distributor_sales_inventory.py · _commit_dsi_validate_heartbeat @1800`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1800) | Distributor sales and inventory |
| [`product_master_workflow.py · try_enqueue_pm_commit_sync @220`](../../apps/api/app/services/imports/product_master_workflow.py#L220) | Product Master |
| [`product_master_workflow.py · try_enqueue_pm_validate_sync @1074`](../../apps/api/app/services/imports/product_master_workflow.py#L1074) | Product Master |
| [`shipment_apply_sync.py · run_shipment_apply_sync @154`](../../apps/api/app/services/imports/shipment_apply_sync.py#L154) | Shipment evidence |
| [`shipment_intake.py · ingest_mailbox_attachment @216`](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L216) | Shipment evidence by mailbox |
| [`mailbox_ingest_runner.py · spawn_mailbox_ingest_poller @157`](../../apps/api/app/services/mailbox_ingest_runner.py#L157) | Shipment evidence by mailbox |
| [`tasks.py · commercial_planner_lineup_parse_task @768`](../../apps/api/app/worker/tasks.py#L768) | Current line-up, Unified line-up |
| [`tasks.py · cst_apply_task @170`](../../apps/api/app/worker/tasks.py#L170) | Sell-through, group or ad hoc, Sell-through, single customer |
| [`tasks.py · dsi_apply_task @446`](../../apps/api/app/worker/tasks.py#L446) | Distributor sales and inventory |
| [`tasks.py · process_import_job_task @94`](../../apps/api/app/worker/tasks.py#L94) | CPOR historical cases, Customer master, Distributor master, Historical line-up, Legacy inventory SKU gate, Sell-through, group or ad hoc, Sell-through, single customer, customer_channel_mapping (scaffold), customer_inventory_sales (scaffold), lineup_plan (scaffold), pricing_support (scaffold), promotion_plan (scaffold) |
| [`tasks.py · shipment_apply_task @127`](../../apps/api/app/worker/tasks.py#L127) | Shipment evidence |

| Graph group (zero-based) | Evidence | Family | Members |
|---|---|---|---|
| 34 | copy-paste, similarity 0.87 | DSI | [`dsi_forecasting_enqueue.py · enqueue_dsi_forecasting @39`](../../apps/api/app/services/imports/dsi_forecasting_enqueue.py#L39), [`dsi_velocity_enqueue.py · enqueue_dsi_velocity_compute @38`](../../apps/api/app/services/imports/dsi_velocity_enqueue.py#L38) |
| 52 | same-job, similarity 0.82 | DSI | [`dsi_forecasting_enqueue.py · enqueue_dsi_forecasting @39`](../../apps/api/app/services/imports/dsi_forecasting_enqueue.py#L39), [`dsi_soh_reconciliation_enqueue.py · enqueue_dsi_soh_reconciliation @39`](../../apps/api/app/services/imports/dsi_soh_reconciliation_enqueue.py#L39), [`dsi_velocity_enqueue.py · enqueue_dsi_velocity_compute @38`](../../apps/api/app/services/imports/dsi_velocity_enqueue.py#L38) |
| 90 | copy-paste, similarity 0.907 | CPOR historical | [`imports.py · cst_resolution_plan_task_status @3159`](../../apps/api/app/api/v1/endpoints/imports.py#L3159), [`cpor_historical_import.py · historical_resolution_plan_task_status @667`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L667) |
| 110 | same-job, similarity 0.57 | DSI | [`dsi_steward_task_dispatch.py · read_dsi_bulk_celery_state @26`](../../apps/api/app/services/imports/dsi_steward_task_dispatch.py#L26), [`import_job_background_metadata.py · read_main_celery_state @42`](../../apps/api/app/services/imports/import_job_background_metadata.py#L42) |
| 117 | same-job, similarity 0.706 | CPOR historical | [`imports.py · _dispatch_dsi_apply @193`](../../apps/api/app/api/v1/endpoints/imports.py#L193), [`cpor_historical_import.py · _dispatch_cpor_historical_apply @172`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L172) |
| 173 | same-job, same name | Shared steward UI | [`PmImportProgressPanel.tsx · formatElapsed @62`](../../apps/web/src/app/%28app%29/admin/imports/PmImportProgressPanel.tsx#L62), [`ImportJobValidateProgressPanel.tsx · formatElapsed @51`](../../apps/web/src/features/import-steward/ImportJobValidateProgressPanel.tsx#L51) |
| 244 | same-job, same name | Shipment | [`shipment_evidence_import.py · _log_shipment_stage @1257`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1257), [`shipment_apply_sync.py · _log_shipment_stage @83`](../../apps/api/app/services/imports/shipment_apply_sync.py#L83) |
| 254 | same-job, same name | Shared | [`import_dispatch.py · enqueue_import_worker_task @19`](../../apps/api/app/services/imports/import_dispatch.py#L19), [`imports.py · _enqueue_import_worker_task @131`](../../apps/api/app/api/v1/endpoints/imports.py#L131) |
| 298 | same-job, same-job | Shared | [`imports.py · _in_process @239`](../../apps/api/app/api/v1/endpoints/imports.py#L239), [`import_dispatch.py · _in_process @80`](../../apps/api/app/services/imports/import_dispatch.py#L80) |

ASSERTED — baseline group 2 marked the three summary-chip helpers as identical after normalization. Its group 18 scored the three apply-summary helpers at 0.99. The delta pass uses a different token comparator, so a score change alone cannot establish a code change. Baseline group 163 is the header trio, renumbered 161 in the refreshed map. The shipment and CST compute wrappers are identical after normalization (group 15). In the refreshed map the CST, shipment and CPOR apply-summary helpers also score 1 (group 18). Their summary chips and confidence cells have high, lower-than-one scores (groups 2 and 78). The three header detectors are grouped by name without a similarity score (group 161). Their search bounds and scoring policies must be compared before a swap. See the linked group members above.


## 3. Speed from saved jobs

ASSERTED — read-only observation from local `cip` on 2026-12-11. The identity query returned `cip` and the session reported `transaction_read_only = on`. The sample takes up to three highest job IDs per path, including failures. A read-only follow-up on 12 December split shipment by the mail marker. All three latest mail records failed before a start time was recorded, so the table also shows all three completed mail jobs. Of the 56 shipment records, 42 have the marker. [Mail metadata](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L97). Population counts include all saved statuses. A variable customer mapping or the older group-intake metadata identifies the group flow. [Job timestamps](../../apps/api/app/models/ingestion.py#L84), [group discriminator](../../apps/api/app/services/imports/customer_sell_through.py#L1345).

ASSERTED — seconds are completed_at minus started_at. Rates divide the specified row counter by that interval. It can span review, queuing or a retry. Stage timestamps outside that interval are retained as landmarks only. Current case-line counts can change on reparse. [Case ownership](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L878), [case lines](../../apps/api/app/models/commercial_lineup.py#L63), [PM timestamp begins during inference](../../apps/api/app/services/imports/product_master_workflow.py#L542).

| Importer (population) | Job | Status | Rows and counter | Start (local SAST) | Seconds | Rows/s | Recorded stage landmarks or durations |
|---|---:|---|---|---|---:|---:|---|
| bulk_lineup_backfill (61) | 794 | completed | 120 · `lineup_parse_options.bu_report.per_tier.product.total_rows` | 2026-08-05 12:54:57 | 5.10 | 23.54 | No interval in job metadata |
| bulk_lineup_backfill (61) | 792 | completed | 185 · `lineup_parse_options.bu_report.per_tier.product.total_rows` | 2026-08-04 16:55:46 | 5.42 | 34.13 | No interval in job metadata |
| bulk_lineup_backfill (61) | 790 | completed | 289 · `lineup_parse_options.bu_report.per_tier.product.total_rows` | 2026-08-03 17:07:17 | 3.48 | 82.96 | No interval in job metadata |
| cpor_historical_cases (5) | 978 | completed_with_errors | 18,302 · `cpor_historical.row_count` | 2026-08-13 10:26:31 | 651.24 | 28.10 | cpor_historical.apply.completed_at 2026-08-13 08:37:22+0000 |
| cpor_historical_cases (5) | 560 | completed_with_errors | 17,256 · `cpor_historical.row_count` | 2026-07-23 14:07:26 | 722,454.71 | 0.02 | cpor_historical.apply.completed_at 2026-07-31 20:48:21+0000 |
| cpor_historical_cases (5) | 559 | completed | 17,256 · `cpor_historical.row_count` | 2026-07-22 16:48:32 | 102.89 | 167.72 | No interval in job metadata |
| cpor_payment_evidence (2) | 977 | completed | 3,375 · `cpor_payment_evidence.staged_rows` | 2026-08-12 12:28:25 | 239.99 | 14.06 | pipeline_started_at 2026-08-12 10:28:25+0000 |
| cpor_payment_evidence (2) | 976 | failed | unrecorded | unrecorded | unrecorded | — | No interval in job metadata |
| CST group (4) | 1713 | completed | 385,589 · `customer_sellthrough_flat.total_rows` | 2026-12-10 16:53:20 | 546.85 | 705.11 | No interval in job metadata |
| CST group (4) | 1712 | completed | 385,589 · `customer_sellthrough_flat.total_rows` | 2026-12-10 17:10:53 | 557.24 | 691.97 | No interval in job metadata |
| CST group (4) | 1711 | failed | unrecorded | 2026-12-09 19:20:12 | 1,070.03 | — | No interval in job metadata |
| CST single (132) | 1709 | completed | 10,807 · `customer_sellthrough_flat.total_rows` | 2026-12-09 11:08:51 | 198.63 | 54.41 | No interval in job metadata |
| CST single (132) | 1708 | completed_with_errors | 8 · `inferred_schema.row_count` | 2026-12-09 10:55:39 | 4.24 | 1.89 | No interval in job metadata |
| CST single (132) | 1707 | completed_with_errors | 8 · `inferred_schema.row_count` | 2026-12-09 10:55:08 | 5.82 | 1.38 | No interval in job metadata |
| current_lineup (10) | 789 | completed | 2 · `linked case lines (current)` | 2026-08-03 14:42:23 | 3.14 | 0.64 | No interval in job metadata |
| current_lineup (10) | 788 | completed | 63 · `linked case lines (current)` | 2026-08-03 14:42:20 | 3.09 | 20.41 | No interval in job metadata |
| current_lineup (10) | 787 | completed | 63 · `linked case lines (current)` | 2026-08-03 14:39:56 | 2.91 | 21.67 | No interval in job metadata |
| distributor_inventory (71) | 1670 | completed | 36,275 · `dsi_validate_rows_committed` | 2026-10-18 21:08:04 | 251.43 | 144.28 | distributor_si.applied_at 2026-10-18 19:15:01+0000<br>dsi_validate_checkpoint_at 2026-10-18 19:12:15+0000<br>dsi_post_validate_auto_apply.queued_at 2026-10-18 11:51:42+0000 |
| distributor_inventory (71) | 1668 | completed_with_errors | 36,276 · `inferred_schema.row_count` | 2026-10-16 16:59:32 | 11.67 | 3,107.96 | No interval in job metadata |
| distributor_inventory (71) | 604 | completed_with_errors | 513 · `dsi_validate_rows_committed` | 2026-07-30 17:52:28 | 9.46 | 54.24 | dsi_validate_checkpoint_at 2026-07-30 15:52:37+0000 |
| Shipment without mail marker (14) | 1697 | completed | 8,071 · `shipment_evidence.total_lines_written_estimate` | 2026-10-29 14:06:51 | 8,499.53 | 0.95 | shipment_evidence.processed_at 2026-11-02 07:19:14+0000 |
| Shipment without mail marker (14) | 1696 | completed | 8,068 · `shipment_evidence.total_lines_written_estimate` | 2026-10-29 13:09:30 | 2,292.18 | 3.52 | shipment_evidence.processed_at 2026-10-29 11:15:06+0000 |
| Shipment without mail marker (14) | 1695 | completed | 7,935 · `shipment_evidence.total_lines_written_estimate` | 2026-10-29 12:05:21 | 3,088.30 | 2.57 | shipment_evidence.processed_at 2026-10-29 10:18:39+0000 |
| Shipment mailbox (42) | 1345 | failed | unrecorded | unrecorded | unrecorded | — | No start time or row count |
| Shipment mailbox (42) | 1344 | failed | unrecorded | unrecorded | unrecorded | — | No start time or row count |
| Shipment mailbox (42) | 1343 | failed | unrecorded | unrecorded | unrecorded | — | No start time or row count |
| Shipment mailbox (42) | 1339 | completed | 7,800 · `shipment_evidence.total_lines_written_estimate` | 2026-09-14 09:38:58 | 348.18 | 22.40 | processed_at 2026-09-14 07:44:06 UTC |
| Shipment mailbox (42) | 1326 | completed | 7,702 · `shipment_evidence.total_lines_written_estimate` | 2026-09-02 17:12:46 | 560.32 | 13.75 | processed_at 2026-09-02 15:21:09 UTC |
| Shipment mailbox (42) | 1159 | completed | 7,480 · `shipment_evidence.total_lines_written_estimate` | 2026-08-18 11:54:06 | 131.47 | 56.90 | processed_at 2026-08-18 09:55:57 UTC |
| product_master (6) | 95 | completed | 978 · `pm_staged_row_count` | 2026-06-18 21:58:57 | 533.34 | 1.83 | No interval in job metadata |
| product_master (6) | 88 | completed | 17,591 · `pm_staged_row_count` | 2026-06-15 18:02:59 | 997.66 | 17.63 | No interval in job metadata |
| product_master (6) | 31 | completed | 17,136 · `pm_staged_row_count` | 2026-05-31 21:52:59 | 39,975.82 | 0.43 | No interval in job metadata |
| unified_lineup (9) | 299 | completed | 104 · `lineup_bu_resolution.per_tier.product.total_rows` | 2026-07-03 15:46:19 | 14.34 | 7.25 | No interval in job metadata |
| unified_lineup (9) | 298 | completed | 104 · `lineup_bu_resolution.per_tier.product.total_rows` | 2026-07-03 10:44:40 | 14.50 | 7.17 | No interval in job metadata |
| unified_lineup (9) | 222 | completed | 159 · `linked case lines (current)` | 2026-06-28 21:20:34 | 3.34 | 47.68 | No interval in job metadata |

ASSERTED — the query returned no job population for historical line-up, customer master, distributor master, CPOR claim evidence, SKU economics, customer calendar, CST article aliases, listing CSV, competitor prices, the five scaffold slugs or the legacy fallback. Direct-request flows in §1 have no comparable job-clock measurement in this sample. Missing counters stay blank even when a file exists.

ASSERTED — the displayed landmarks do not supply paired parser, resolver, steward and writer times. Shipment emits stage durations to logs, and DSI can profile its row loop and insert time in-process. Neither establishes a timing series on these sampled job records. [Shipment logger](../../apps/api/app/services/imports/shipment_evidence_import.py#L1259), [DSI insert timer](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1881), [DSI loop timer](../../apps/api/app/services/imports/distributor_sales_inventory.py#L3100).


### Task timings for the same jobs

ASSERTED — on 12 December, a read-only query to `cip` matched `task_run.entity_type = import_job` and `entity_id = import_job.id`. Times are seconds from started_at to finished_at, grouped by task, state and job across all attempts. The paired column excludes missing or reversed intervals. Multiple runs can overlap or occur after the saved job end. A successful task can return a failed import result. Never sum these rows as a job duration. [Task ledger](../../apps/api/app/models/task_run.py#L13), [job clock](../../apps/api/app/models/ingestion.py#L84).

| Job | Task | State | Paired / attempts | Min s | Median s | Max s |
|---:|---|---|---:|---:|---:|---:|
| 1713 | `imports.cst_resolution_plan_compute` | succeeded | 2 / 2 | 0.006 | 0.031 | 0.056 |
| 1713 | `imports.flush_deferred_dsi_post_validate_auto_apply` | succeeded | 1 / 1 | 0.005 | 0.005 | 0.005 |
| 1713 | `imports.process_job` | succeeded | 1 / 1 | 547.222 | 547.222 | 547.222 |
| 1712 | `imports.cst_bulk_ignore` | succeeded | 5 / 5 | 0.096 | 0.366 | 0.975 |
| 1712 | `imports.cst_resolution_plan_compute` | succeeded | 24 / 24 | 0.009 | 0.016 | 0.159 |
| 1712 | `imports.process_job` | succeeded | 2 / 2 | 504.101 | 530.820 | 557.539 |
| 1711 | `imports.process_job` | succeeded | 2 / 2 | 1.370 | 217.198 | 433.025 |
| 1709 | `imports.cst_apply` | succeeded | 1 / 1 | 4.551 | 4.551 | 4.551 |
| 1709 | `imports.cst_bulk_ignore` | succeeded | 1 / 1 | 0.224 | 0.224 | 0.224 |
| 1709 | `imports.cst_resolution_plan_apply` | succeeded | 1 / 1 | 38.003 | 38.003 | 38.003 |
| 1709 | `imports.cst_resolution_plan_compute` | succeeded | 4 / 4 | 0.009 | 0.015 | 0.016 |
| 1709 | `imports.flush_deferred_dsi_post_validate_auto_apply` | succeeded | 1 / 1 | 0.012 | 0.012 | 0.012 |
| 1709 | `imports.process_job` | succeeded | 1 / 1 | 45.721 | 45.721 | 45.721 |
| 1708 | `imports.process_job` | succeeded | 1 / 1 | 4.265 | 4.265 | 4.265 |
| 1707 | `imports.process_job` | succeeded | 1 / 1 | 5.834 | 5.834 | 5.834 |
| 1697 | `imports.process_job` | succeeded | 1 / 1 | 452.952 | 452.952 | 452.952 |
| 1697 | `imports.shipment_apply` | succeeded | 1 / 1 | 262.668 | 262.668 | 262.668 |
| 1697 | `imports.shipment_resolution_plan_apply` | succeeded | 2 / 2 | 5.527 | 112.840 | 220.154 |
| 1697 | `imports.shipment_resolution_plan_compute` | succeeded | 52 / 52 | 0.285 | 0.822 | 10.538 |
| 1696 | `imports.process_job` | succeeded | 1 / 1 | 336.069 | 336.069 | 336.069 |
| 1696 | `imports.shipment_apply` | succeeded | 1 / 1 | 215.305 | 215.305 | 215.305 |
| 1696 | `imports.shipment_bulk_ignore` | succeeded | 1 / 1 | 0.162 | 0.162 | 0.162 |
| 1696 | `imports.shipment_resolution_plan_apply` | succeeded | 3 / 3 | 2.685 | 30.130 | 225.031 |
| 1696 | `imports.shipment_resolution_plan_compute` | succeeded | 64 / 64 | 0.225 | 0.522 | 6.206 |
| 1695 | `imports.flush_deferred_dsi_post_validate_auto_apply` | succeeded | 1 / 1 | 0.014 | 0.014 | 0.014 |
| 1695 | `imports.process_job` | succeeded | 1 / 1 | 798.846 | 798.846 | 798.846 |
| 1695 | `imports.shipment_apply` | succeeded | 1 / 1 | 212.088 | 212.088 | 212.088 |
| 1695 | `imports.shipment_bulk_ignore` | succeeded | 1 / 1 | 0.103 | 0.103 | 0.103 |
| 1695 | `imports.shipment_resolution_plan_apply` | succeeded | 5 / 5 | 0.923 | 1.821 | 187.988 |
| 1695 | `imports.shipment_resolution_plan_compute` | succeeded | 55 / 55 | 0.216 | 0.515 | 4.456 |
| 1670 | `imports.dsi_apply` | running | 0 / 2 | — | — | — |
| 1670 | `imports.dsi_apply` | succeeded | 4 / 4 | 0.070 | 54.158 | 217.428 |
| 1670 | `imports.dsi_bulk_ignore` | succeeded | 4 / 4 | 0.078 | 0.589 | 3.631 |
| 1670 | `imports.dsi_forecasting` | succeeded | 1 / 1 | 172.269 | 172.269 | 172.269 |
| 1670 | `imports.dsi_resolution_plan_apply` | succeeded | 6 / 6 | 6.352 | 8.860 | 32.102 |
| 1670 | `imports.dsi_resolution_plan_compute` | succeeded | 32 / 32 | 5.197 | 7.245 | 20.111 |
| 1670 | `imports.dsi_soh_reconciliation` | succeeded | 1 / 1 | 43.781 | 43.781 | 43.781 |
| 1670 | `imports.dsi_velocity_compute` | succeeded | 1 / 1 | 38.153 | 38.153 | 38.153 |
| 1670 | `imports.flush_deferred_dsi_post_validate_auto_apply` | succeeded | 1 / 1 | 0.031 | 0.031 | 0.031 |
| 1670 | `imports.process_job` | succeeded | 10 / 10 | 249.311 | 271.702 | 647.883 |
| 1668 | `imports.process_job` | succeeded | 1 / 1 | 11.967 | 11.967 | 11.967 |
| 1159 | `imports.shipment_resolution_plan_compute` | succeeded | 1 / 1 | 1.063 | 1.063 | 1.063 |
| 978 | `imports.flush_deferred_dsi_post_validate_auto_apply` | succeeded | 1 / 1 | 0.017 | 0.017 | 0.017 |
| 794 | `commercial_planner.parse_lineup_case` | succeeded | 1 / 1 | 5.423 | 5.423 | 5.423 |
| 792 | `commercial_planner.parse_lineup_case` | succeeded | 1 / 1 | 5.744 | 5.744 | 5.744 |
| 790 | `commercial_planner.parse_lineup_case` | succeeded | 1 / 1 | 6.292 | 6.292 | 6.292 |
| 604 | `imports.dsi_resolution_plan_compute` | succeeded | 2 / 2 | 2.588 | 2.808 | 3.029 |
| 604 | `imports.process_job` | succeeded | 1 / 1 | 10.059 | 10.059 | 10.059 |
| 560 | `imports.process_job` | succeeded | 0 / 1 | — | — | — |
| 559 | `imports.process_job` | succeeded | 1 / 1 | 103.353 | 103.353 | 103.353 |
| 299 | `commercial_planner.parse_lineup_case` | succeeded | 1 / 1 | 15.153 | 15.153 | 15.153 |
| 299 | `imports.flush_deferred_dsi_post_validate_auto_apply` | succeeded | 1 / 1 | 0.006 | 0.006 | 0.006 |
| 298 | `commercial_planner.parse_lineup_case` | succeeded | 1 / 1 | 15.560 | 15.560 | 15.560 |
| 222 | `commercial_planner.parse_lineup_case` | succeeded | 1 / 1 | 3.547 | 3.547 | 3.547 |

ASSERTED — no linked task rows for jobs 31, 88, 95, 787–789, 976–977, 1326, 1339 or 1343–1345. Job 560 has no paired process timestamps. Job 978 has only a deferred-work flush. The ledger measures whole task executions. It gives no independent time for opening the workbook, header inference, staging SQL or product matching inside a process task.

ASSERTED — on CST job 1709 the process task took 45.721 s, resolution-plan apply took 38.003 s and fact apply took 4.551 s. On shipment job 1697 the corresponding process and fact-apply tasks took 452.952 s and 262.668 s. The median plan computation was 0.015 s on job 1709, 0.822 s on 1697 and 7.245 s on DSI 1670. Their candidate counts and policies differ, so these observations cannot establish a faster algorithm.

## 4. Quality and trade-offs

| Implementation | Capability worth preserving | Constraint on reuse | Source |
|---|---|---|
| CST matcher, both feed modes | Combines named identifiers, gives a deciding barcode precedence, narrows ambiguous products by row date, and returns evidence flags. Restricted-circulation barcodes abstain. Customer memory is a separate decision. | The caller must preserve slot type, effective date and scoped memory. | [`product_resolution_standard.py:482`](../../apps/api/app/services/imports/product_resolution_standard.py#L482), [`product_resolution_standard.py:445`](../../apps/api/app/services/imports/product_resolution_standard.py#L445), [`product_resolution_standard.py:674`](../../apps/api/app/services/imports/product_resolution_standard.py#L674), [`product_identifier_keys.py:31`](../../apps/api/app/services/imports/product_identifier_keys.py#L31) |
| CST workbook and staging | Snapshots job options and commits before expensive workbook parsing. The group path reuses approved customers, aliases and locations within a run. | The staging loops add ORM objects individually. Fact write already groups source keys and upserts in chunks. Swapping staging requires preserving candidate evidence and scope. | [`customer_sell_through.py:1310`](../../apps/api/app/services/imports/customer_sell_through.py#L1310), [`customer_sell_through.py:1408`](../../apps/api/app/services/imports/customer_sell_through.py#L1408), [`customer_sell_through.py:1427`](../../apps/api/app/services/imports/customer_sell_through.py#L1427), [`customer_sell_through.py:1626`](../../apps/api/app/services/imports/customer_sell_through.py#L1626), [`customer_sell_through.py:1734`](../../apps/api/app/services/imports/customer_sell_through.py#L1734), [`customer_sell_through_apply.py:653`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L653) |
| DSI matcher | Preloads party and product resolution caches. Product eligibility can depend on evidence date and historical mode. Distributor/month shipment evidence can distinguish otherwise eligible twins. | The adapter must retain provenance, ambiguity and historical eligibility. A previously approved alias can currently decide before automatic SKU tiers. | [`distributor_sales_inventory.py:749`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L749), [`distributor_sales_inventory.py:951`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L951), [`distributor_sales_inventory.py:902`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L902), [`dsi_product_shipment_tiebreak.py:183`](../../apps/api/app/services/imports/dsi_product_shipment_tiebreak.py#L183) |
| DSI staging and apply | Buffers staging dictionaries, commits progress/checkpoints and records figure changes around fact writes. Plan apply can use bulk target groups and checkpoints. | Each commit boundary is observable to resume/progress code. A shared writer must preserve checkpoint meaning. | [`distributor_sales_inventory.py:1836`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1836), [`dsi_line_supersede.py:83`](../../apps/api/app/services/imports/dsi_line_supersede.py#L83), [`dsi_resolution_plan_apply_sync.py:229`](../../apps/api/app/services/imports/dsi_resolution_plan_apply_sync.py#L229) |
| Shipment mailbox | Detects duplicate attachments and stops unknown mappings for review. | Only ready provisional decisions can run unattended. Preserve that restriction when consolidating dispatch. | [shipment_intake.py:179](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L179), [shipment_intake.py:140](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L140) |
| Shipment | Streams cached workbook cells, distinguishes report types, resolves against evidence dates and selects conflict sets for open versus shipped facts. | Reading a worksheet into a dataframe still materializes rows. Open orders and shipped events use different identities. | [`shipment_evidence_import.py:1215`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1215), [`shipment_evidence_import.py:1134`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1134), [`shipment_evidence_report_detect.py:28`](../../apps/api/app/services/imports/shipment_evidence_report_detect.py#L28), [`shipment_evidence_import.py:389`](../../apps/api/app/services/imports/shipment_evidence_import.py#L389), [`shipment_inbound_facts.py:240`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L240), [`shipment_inbound_facts.py:319`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L319) |
| Historical line-up | Scores sheets and indexes SKU, part number and models plus customer/distributor tokens before iterating. | Historical row facts and row refusal results belong to this importer. Product tiers are embedded inside its transaction. | [`historical_lineup.py:247`](../../apps/api/app/services/imports/historical_lineup.py#L247), [`historical_lineup.py:490`](../../apps/api/app/services/imports/historical_lineup.py#L490), [`historical_lineup.py:677`](../../apps/api/app/services/imports/historical_lineup.py#L677), [`historical_lineup.py:806`](../../apps/api/app/services/imports/historical_lineup.py#L806) |
| Current, unified and bulk line-up | Share case parsing and per-case lines. Bulk preview slices by business unit and checks both same-batch and existing-case collisions. | A bulk preview can independently resolve product identity before the actual parse. Both paths must agree about eligibility before a case can supersede another. | [`lineup_case_parser.py:322`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L322), [`lineup_case_parser.py:736`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L736), [`lineup_bulk_backfill_preview.py:415`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L415), [`lineup_bulk_backfill_preview.py:649`](../../apps/api/app/services/commercial_planner/lineup_bulk_backfill_preview.py#L649), [`lineup_case_supersession.py:117`](../../apps/api/app/services/commercial_planner/lineup_case_supersession.py#L117) |
| Product Master | Remembers column dispositions, batches existing SKU lookups, inserts validation outcomes in bulk and merges dimension fields with a set-based SKU-keyed writer. | Catalogue creation is allowed here. An evidence matcher that abstains on new products cannot replace the writer. | [`pm_mapping_memory.py:77`](../../apps/api/app/services/imports/pm_mapping_memory.py#L77), [`pm_staging.py:88`](../../apps/api/app/services/imports/pm_staging.py#L88), [`product_master_workflow.py:638`](../../apps/api/app/services/imports/product_master_workflow.py#L638), [`product_import_sync.py:261`](../../apps/api/app/services/catalog/product_import_sync.py#L261) |
| Customer and distributor masters | Use master upsert handlers with party-specific aliases, AI-assisted resolution and merge redirects. | A matching party may be created or updated by the master flow. The evidence flow requires an explicit steward decision at this boundary. | [`pipeline.py:222`](../../apps/api/app/ingestion/pipeline.py#L222), [`pipeline.py:546`](../../apps/api/app/ingestion/pipeline.py#L546), [`dsi_steward_candidate_ops.py:372`](../../apps/api/app/services/imports/dsi_steward_candidate_ops.py#L372) |
| CPOR historical | Profile-defined worksheet structure, date and parity handling, chunked staging and explicit case blockers. Suggestions combine exact and fuzzy paths. Apply groups by case. | A single ambiguous product token can gate case application. Preserve case grouping, blocking and evidence. | [`parser.py:16`](../../apps/api/app/services/cpor/historical_import/parser.py#L16), [`validate.py:80`](../../apps/api/app/services/cpor/historical_import/validate.py#L80), [`staging.py:128`](../../apps/api/app/services/cpor/historical_import/staging.py#L128), [`resolve.py:660`](../../apps/api/app/services/cpor/historical_import/resolve.py#L660), [`resolve.py:235`](../../apps/api/app/services/cpor/historical_import/resolve.py#L235), [`apply_sync.py:151`](../../apps/api/app/services/cpor/historical_import/apply_sync.py#L151) |
| CPOR payment | Uses a payment profile, validates party and shell-case decisions, and upserts staging and payment evidence by key. | Shell creation and credit-note evidence are settlement semantics. | [`parser.py:97`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L97), [`resolve.py:223`](../../apps/api/app/services/cpor/payment_evidence/resolve.py#L223), [`staging.py:85`](../../apps/api/app/services/cpor/payment_evidence/staging.py#L85), [`apply_sync.py:32`](../../apps/api/app/services/cpor/payment_evidence/apply_sync.py#L32), [`apply_sync.py:193`](../../apps/api/app/services/cpor/payment_evidence/apply_sync.py#L193) |
| CPOR claim | Retains per-case row ordinal in its evidence identity. Uses a cached product index and chunked conflict updates. | Current matcher tries item code before EAN. A change in precedence can change a financial evidence link. | [`claim_evidence.py:13`](../../apps/api/app/services/cpor/claim_evidence.py#L13), [`claim_evidence.py:75`](../../apps/api/app/services/cpor/claim_evidence.py#L75), [`claim_evidence.py:28`](../../apps/api/app/services/cpor/claim_evidence.py#L28), [`claim_evidence_apply.py:230`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L230) |
| SKU economics | Requires an exact SKU, part, or unique sales-model/model pair and validates rate/currency columns before applying. | Cost data should preserve rejection of ambiguous targets and invalid rates on migration. | [`sku_economics_import.py:215`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L215), [`sku_economics_import.py:109`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L109), [`sku_economics_import.py:403`](../../apps/api/app/services/commercial_planner/sku_economics_import.py#L403) |
| Customer calendar | Tenant-scoped customer lookup and advisory transaction lock serialize same-upload replacement, followed by 1,000-row insert batches. | The replacement grain is tenant, upload and affected customers. A generic source-key update would leave obsolete events. | [`pipeline.py:212`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L212), [`pipeline.py:445`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L445), [`pipeline.py:463`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L463) |
| CST article aliases | Deduplicates pairs, records model collisions, retains twin evidence and writes proposals for confirmation. | A unique proposed alias and a confirmed alias have different authority. Preserve that workflow when changing its product matcher. | [`cst_article_alias_import.py:197`](../../apps/api/app/services/imports/cst_article_alias_import.py#L197), [`cst_article_alias_import.py:271`](../../apps/api/app/services/imports/cst_article_alias_import.py#L271), [`cst_article_alias_import.py:345`](../../apps/api/app/services/imports/cst_article_alias_import.py#L345) |
| Listing CSV | Uses the single-listing create path for registry rows and commits at the request boundary. | Its URL/ID schema and registry behavior require a distinct apply adapter. | [`registry.py:126`](../../apps/api/app/services/listing_capture/registry.py#L126), [`registry.py:66`](../../apps/api/app/services/listing_capture/registry.py#L66), [`listing_capture.py:527`](../../apps/api/app/api/v1/endpoints/listing_capture.py#L527) |
| Four steward workspaces | CST, DSI, shipment and historical CPOR mount the same candidate workspace. Summary formatting, bands and polling wrappers still have importer-owned implementations in §2. | Presentation helpers can converge independently of the decisions performed by each row action. | [`CstImportJobResolutionSection.tsx:545`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L545), [`DsiImportJobResolutionSection.tsx:578`](../../apps/web/src/app/%28app%29/admin/imports/DsiImportJobResolutionSection.tsx#L578), [`ShipmentImportJobResolutionSection.tsx:501`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L501), [`CporHistoricalImportJobResolutionSection.tsx:519`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L519) |
| Fallback and scaffold | The inventory fallback validates SKUs. The inert handler records generic results. | Treating either as a production fact writer would distort coverage. | [`pipeline.py:141`](../../apps/api/app/ingestion/pipeline.py#L141), [`pipeline.py:201`](../../apps/api/app/ingestion/pipeline.py#L201) |
| Competitor prices | Accepts up to 500 pasted observations, skips unknown competitor SKUs and normalizes timestamp timezones. | Competitor catalogue identity is distinct from the internal Product Master matcher. | [competition.py:166](../../apps/api/app/api/v1/endpoints/competition.py#L166) |

## 5. Decisions and consolidation order

**PROPOSAL — Warren decides each stage below.** “Users” means importer paths using the cited implementation today. The two CST feed modes count separately. The population and throughput evidence is in §3. Its rates measure whole job intervals. The task timing table reports process, plan and apply durations where recorded. No sampled job provides a controlled comparison of alternatives. The recommendations use observable behavior and caller coverage where a stage rate is unavailable.

| Stage | Proposed canonical implementation and scope | Evidence for the choice |
|---|---|---|
| Entry page | PROPOSAL — use the import centre as the catalogue. Deep-link to case-, customer- and permission-scoped screens with their existing context. | Already hosts DSI, shipment, PM, both masters, CST and bulk/unified line-up. [`page.tsx:565`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L565), [`page.tsx:2265`](../../apps/web/src/app/%28app%29/commercial-planner/page.tsx#L2265), [`page.tsx:16`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/[id]/page.tsx#L16) |
| Upload and storage | PROPOSAL — one persisted-upload function built around the storage backend and raw-file metadata. Direct preview can remain in memory. | Five independently wired job-storage call sites already use the same backend. [`local.py:13`](../../apps/api/app/storage/local.py#L13), [`imports.py:762`](../../apps/api/app/api/v1/endpoints/imports.py#L762), [`imports_product_master.py:118`](../../apps/api/app/api/v1/endpoints/imports_product_master.py#L118), [`cst_batch.py:267`](../../apps/api/app/services/imports/cst_batch.py#L267), [`dsi_batch.py:187`](../../apps/api/app/services/imports/dsi_batch.py#L187), [shipment_intake.py:85](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L85) |
| Workbook read | PROPOSAL — use historical CPOR’s streaming opener as the XLSX core of one tabular reader. Preserve CSV/xlrd engines and a dataframe adapter. | One current user of the opener; payment, calendar and shipment each implement compatible cached-value streaming. CST has two consumers of its transaction-free parse boundary and the 692–705 rows/s group examples. [`parser.py:16`](../../apps/api/app/services/cpor/historical_import/parser.py#L16), [`parser.py:114`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L114), [`parser.py:218`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L218), [`shipment_evidence_import.py:1215`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1215), [`customer_sell_through.py:1414`](../../apps/api/app/services/imports/customer_sell_through.py#L1414) |
| Sheet and header detection | PROPOSAL — extract the DSI framed-sheet selection loop. Inject scoring, max sniff depth, dual header merge and explicit profile-row overrides. | One DSI owner, three same-name detectors and a separate planner detector. DSI already honors a steward header override. [`dsi_workbook.py:371`](../../apps/api/app/services/imports/dsi_workbook.py#L371), [`customer_sell_through_flat.py:413`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L413), [`historical_lineup.py:247`](../../apps/api/app/services/imports/historical_lineup.py#L247), [`lineup_case_parser.py:134`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L134) |
| Column mapping and memory | PROPOSAL — use CST’s signature/owner lookup as the memory interface. Supply importer-specific keys and allow explicit profile selection. | Two CST paths use it. DSI remembers source mappings, shipment remembers sheet sets, and PM remembers dispositions. A matching header list alone cannot identify all four. [`cst_layouts.py:669`](../../apps/api/app/services/imports/cst_layouts.py#L669), [`dsi_mapping_workflow.py:784`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L784), [`shipment_field_mapping.py:275`](../../apps/api/app/services/imports/shipment_field_mapping.py#L275), [`pm_mapping_memory.py:77`](../../apps/api/app/services/imports/pm_mapping_memory.py#L77) |
| Parse and normalize | PROPOSAL — use the pipeline handler registry as the dispatch point for normalized rows. Keep the measure, date, currency and PO parsers attached to their handlers. | The existing job pipeline dispatches DSI, CST, shipment and both CPOR job types. CST alone has five structure parsers. [`pipeline.py:700`](../../apps/api/app/ingestion/pipeline.py#L700), [`pipeline_registry.py:17`](../../apps/api/app/ingestion/pipeline_registry.py#L17), [`customer_sell_through.py:2013`](../../apps/api/app/services/imports/customer_sell_through.py#L2013) |
| Staging write | PROPOSAL — extract DSI’s buffered staging flush as a row-batch primitive. Let each writer supply its table, keys, checkpoint policy and row diagnostics. | DSI used its committed-row counter at 144 rows/s in job 1670. Both CST paths use ORM adds, whereas historical/payment CPOR already batch. No isolated staging speedup was measured. [`distributor_sales_inventory.py:1758`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1758), [`distributor_sales_inventory.py:1836`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1836), [`customer_sell_through.py:1155`](../../apps/api/app/services/imports/customer_sell_through.py#L1155), [`staging.py:128`](../../apps/api/app/services/cpor/historical_import/staging.py#L128), [`staging.py:85`](../../apps/api/app/services/cpor/payment_evidence/staging.py#L85) |
| Product resolution | **DECIDED D-068** — product_resolution_standard.resolve_product_by_identifiers. PROPOSAL — approve the sequence and policy adapters below. | Both CST layouts already call it. DSI and shipment have material shadow differences; see migration gates below. [`product_resolution_standard.py:482`](../../apps/api/app/services/imports/product_resolution_standard.py#L482), [`customer_sell_through.py:378`](../../apps/api/app/services/imports/customer_sell_through.py#L378), [`customer_sell_through.py:533`](../../apps/api/app/services/imports/customer_sell_through.py#L533) |
| Customer resolution | PROPOSAL — use DSI’s preloaded customer resolver behind a scope-aware adapter. Require tenant, feed/party scope and approved aliases at the boundary. | One DSI owner; both CST modes bind customer scope differently, and calendar must support an explicit fixed customer. [`distributor_sales_inventory.py:1474`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1474), [`cst_feed_customers.py:52`](../../apps/api/app/services/imports/cst_feed_customers.py#L52), [`pipeline.py:294`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L294) |
| Location resolution | PROPOSAL — use CST’s customer-scoped store resolver from the flat path for store identity. Retain DSI geography as an independent typed input. | Two CST paths can use it. DSI resolves a region or channel and cannot supply a customer_location ID. [`customer_sell_through.py:1686`](../../apps/api/app/services/imports/customer_sell_through.py#L1686), [`customer_sell_through.py:850`](../../apps/api/app/services/imports/customer_sell_through.py#L850), [`dsi_geo_resolution_cache.py:175`](../../apps/api/app/services/imports/dsi_geo_resolution_cache.py#L175) |
| Distributor resolution | PROPOSAL — use DSI’s strict cached resolver. Feed it importer-specific evidence and merge redirects. | One DSI owner. Shipment, planner and CPOR resolve the same dimension from different evidence. [`distributor_sales_inventory.py:1245`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L1245), [`shipment_resolved_entities.py:65`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L65), [`lineup_case_parser.py:180`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L180), [`resolve.py:83`](../../apps/api/app/services/cpor/historical_import/resolve.py#L83) |
| Candidates and suggestions | PROPOSAL — use CST’s candidate evidence/serialization boundary, with typed suggestion providers for each entity. | Two CST modes expose multi-identifier evidence. CPOR adds fuzzy parties and case blockers; DSI needs shipment provenance. [`cst_mapping_candidates.py:503`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L503), [`cst_candidate_suggestions.py:369`](../../apps/api/app/services/imports/cst_candidate_suggestions.py#L369), [`resolve.py:169`](../../apps/api/app/services/cpor/historical_import/resolve.py#L169), [`dsi_product_shipment_tiebreak.py:134`](../../apps/api/app/services/imports/dsi_product_shipment_tiebreak.py#L134) |
| Plan compute | PROPOSAL — extract the CST synchronous compute wrapper and inject the domain plan builder. | Two normalized-identical file implementations (CST and shipment); historical CPOR has the same worker role. Preserve DSI’s extra progress work. [`cst_resolution_plan_compute_sync.py:14`](../../apps/api/app/services/imports/cst_resolution_plan_compute_sync.py#L14), [`shipment_resolution_plan_compute_sync.py:14`](../../apps/api/app/services/imports/shipment_resolution_plan_compute_sync.py#L14), [`resolution_plan_compute_sync.py:14`](../../apps/api/app/services/cpor/historical_import/resolution_plan_compute_sync.py#L14), [`dsi_resolution_plan_compute_sync.py:14`](../../apps/api/app/services/imports/dsi_resolution_plan_compute_sync.py#L14) |
| Plan apply | PROPOSAL — use DSI’s checkpointed apply orchestrator with importer-owned action executors. | One DSI owner. Four importer families implement their own orchestration; DSI persists progress and has a fallback for actions that cannot be combined. [`dsi_resolution_plan_apply_sync.py:229`](../../apps/api/app/services/imports/dsi_resolution_plan_apply_sync.py#L229), [`dsi_resolution_plan_apply_sync.py:345`](../../apps/api/app/services/imports/dsi_resolution_plan_apply_sync.py#L345), [`cst_resolution_plan_apply_sync.py:46`](../../apps/api/app/services/imports/cst_resolution_plan_apply_sync.py#L46), [`shipment_resolution_plan_apply_sync.py:44`](../../apps/api/app/services/imports/shipment_resolution_plan_apply_sync.py#L44), [`resolution_plan_apply_sync.py:34`](../../apps/api/app/services/cpor/historical_import/resolution_plan_apply_sync.py#L34) |
| Plan enqueue | PROPOSAL — factor the CST compute/apply dispatcher into the shared task-slot registry. Keep existing task names and response payloads. | CST dispatches both actions; CPOR duplicates the pattern. Shipment multiplexes additional bulk actions. [`cst_resolution_plan_enqueue.py:62`](../../apps/api/app/services/imports/cst_resolution_plan_enqueue.py#L62), [`resolution_plan_enqueue.py:67`](../../apps/api/app/services/cpor/historical_import/resolution_plan_enqueue.py#L67), [`shipment_bulk_steward_enqueue.py:165`](../../apps/api/app/services/imports/shipment_bulk_steward_enqueue.py#L165) |
| Steward UI | PROPOSAL — keep ImportStewardCandidateWorkspace canonical and move summary formatting, classification labels and confidence cells beside it. | Four actual mounts, and 23 scoped UI comparison groups in §2. [`CstImportJobResolutionSection.tsx:545`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L545), [`DsiImportJobResolutionSection.tsx:578`](../../apps/web/src/app/%28app%29/admin/imports/DsiImportJobResolutionSection.tsx#L578), [`ShipmentImportJobResolutionSection.tsx:501`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L501), [`CporHistoricalImportJobResolutionSection.tsx:519`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L519) |
| Apply and fact write | PROPOSAL — share the chunked conflict-write primitive exemplified by CPOR claim evidence. Keep the existing domain writer as the sole owner of its table, conflict columns and transaction. | One claim writer. CST, shipment and payment also have bulk upserts with different identities. PM creates catalogue rows and calendar performs locked replacement. [`claim_evidence_apply.py:230`](../../apps/api/app/services/cpor/claim_evidence_apply.py#L230), [`customer_sell_through_apply.py:653`](../../apps/api/app/services/imports/customer_sell_through_apply.py#L653), [`shipment_inbound_facts.py:319`](../../apps/api/app/services/imports/shipment_inbound_facts.py#L319), [`apply_sync.py:193`](../../apps/api/app/services/cpor/payment_evidence/apply_sync.py#L193), [`product_import_sync.py:323`](../../apps/api/app/services/catalog/product_import_sync.py#L323), [`pipeline.py:445`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L445) |
| Supersession | PROPOSAL — use DSI’s prefetch/before/after sequence as a shared hook. Require independently selected replacement policies for figures, cases and upload-scoped rows. | One DSI owner. CST carries individual figures forward; lineup can carry PO links; calendar deletes only the affected upload slice. [`dsi_line_supersede.py:83`](../../apps/api/app/services/imports/dsi_line_supersede.py#L83), [`dsi_line_supersede.py:136`](../../apps/api/app/services/imports/dsi_line_supersede.py#L136), [`customer_sell_through_supersede.py:111`](../../apps/api/app/services/imports/customer_sell_through_supersede.py#L111), [`lineup_case_supersession.py:33`](../../apps/api/app/services/commercial_planner/lineup_case_supersession.py#L33), [`pipeline.py:457`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L457) |
| Progress and background tasks | PROPOSAL — use the existing slot registry for registration, discovery and clearing. Keep worker units and phases in each adapter. | One shared registry with discoverable slots. PM and lineup persist their own job-specific metadata. The task ledger provides worker intervals. Job 1709 records 45.721 seconds for processing versus 4.551 for fact apply, with no internal parse timer. [`import_background_slots.py:404`](../../apps/api/app/services/imports/import_background_slots.py#L404), [`import_background_slots.py:358`](../../apps/api/app/services/imports/import_background_slots.py#L358), [`product_master_workflow.py:1054`](../../apps/api/app/services/imports/product_master_workflow.py#L1054), [`lineup_parse_dispatch.py:43`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L43) |

### Ordered call-site swaps

**PROPOSAL.** Each numbered item is a separate review unit. Preserve public task names, route responses, ownership scope and transaction boundaries across a swap. References point to the calls or the implementation seam to replace.

#### 1. Presentation only

- PROPOSAL — Switch the three summary callbacks to the shared formatter. [`CstImportJobResolutionSection.tsx:334`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L334), [`ShipmentImportJobResolutionSection.tsx:190`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L190), [`CporHistoricalImportJobResolutionSection.tsx:282`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L282)
- PROPOSAL — Switch chip and confidence renderers while retaining importer-specific evidence and labels. [`CstImportJobResolutionSection.tsx:492`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L492), [`CstImportJobResolutionSection.tsx:655`](../../apps/web/src/app/%28app%29/admin/imports/CstImportJobResolutionSection.tsx#L655), [`ShipmentImportJobResolutionSection.tsx:479`](../../apps/web/src/app/%28app%29/admin/shipment-evidence/ShipmentImportJobResolutionSection.tsx#L479), [`CporHistoricalImportJobResolutionSection.tsx:481`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L481), [`CporHistoricalImportJobResolutionSection.tsx:613`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/historical-import/CporHistoricalImportJobResolutionSection.tsx#L613)

#### 2. Upload entry and storage

- PROPOSAL — Use one catalogue of launch targets; keep the current dialog and case-context destinations. [`page.tsx:3079`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3079), [`page.tsx:3122`](../../apps/web/src/app/%28app%29/admin/imports/page.tsx#L3122), [`page.tsx:2265`](../../apps/web/src/app/%28app%29/commercial-planner/page.tsx#L2265), [`page.tsx:16`](../../apps/web/src/app/%28app%29/commercial-planner/cpor-cases/[id]/page.tsx#L16)
- PROPOSAL — Swap five raw-file writes to the shared persistence function, retaining each job’s storage keys and ownership. [`imports.py:762`](../../apps/api/app/api/v1/endpoints/imports.py#L762), [`imports_product_master.py:118`](../../apps/api/app/api/v1/endpoints/imports_product_master.py#L118), [`cst_batch.py:267`](../../apps/api/app/services/imports/cst_batch.py#L267), [`dsi_batch.py:187`](../../apps/api/app/services/imports/dsi_batch.py#L187), [shipment_intake.py:85](../../apps/api/app/services/mailbox_ingest/shipment_intake.py#L85)

#### 3. Pure reads and mapping

- PROPOSAL — Move payment, calendar and shipment XLSX opens to the common streamed opener before adapting any dataframe reader. [`parser.py:114`](../../apps/api/app/services/cpor/payment_evidence/parser.py#L114), [`parser.py:218`](../../apps/api/app/services/cpor/customer_calendar/parser.py#L218), [`shipment_evidence_import.py:1215`](../../apps/api/app/services/imports/shipment_evidence_import.py#L1215)
- PROPOSAL — Swap header discovery in CST, archive line-up and planner to the parameterized DSI scan after worksheet/header/column parity per format. [`customer_sell_through_flat.py:545`](../../apps/api/app/services/imports/parsers/customer_sell_through_flat.py#L545), [`historical_lineup.py:294`](../../apps/api/app/services/imports/historical_lineup.py#L294), [`lineup_case_parser.py:271`](../../apps/api/app/services/commercial_planner/lineup_case_parser.py#L271)
- PROPOSAL — Swap source, sheet and PM layout lookups to the owner-aware memory interface with original domain keys. Keep parser selection in the registry. [`dsi_mapping_workflow.py:784`](../../apps/api/app/services/imports/dsi_mapping_workflow.py#L784), [`shipment_field_mapping.py:186`](../../apps/api/app/services/imports/shipment_field_mapping.py#L186), [`pm_mapping_memory.py:43`](../../apps/api/app/services/imports/pm_mapping_memory.py#L43), [`pipeline.py:700`](../../apps/api/app/ingestion/pipeline.py#L700)

#### 4. Compute, task registration and candidate reads

- PROPOSAL — Swap worker compute wrappers to shared lifecycle + importer builder. [`tasks.py:310`](../../apps/api/app/worker/tasks.py#L310), [`tasks.py:343`](../../apps/api/app/worker/tasks.py#L343), [`tasks.py:377`](../../apps/api/app/worker/tasks.py#L377), [`tasks.py:629`](../../apps/api/app/worker/tasks.py#L629)
- PROPOSAL — Swap plan enqueue and manual slot registration to the dispatcher/registry. Preserve broker and development execution modes. [`imports.py:3111`](../../apps/api/app/api/v1/endpoints/imports.py#L3111), [`imports.py:3145`](../../apps/api/app/api/v1/endpoints/imports.py#L3145), [`cpor_historical_import.py:622`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L622), [`cpor_historical_import.py:653`](../../apps/api/app/api/v1/endpoints/cpor_historical_import.py#L653), [`lineup_parse_dispatch.py:43`](../../apps/api/app/services/commercial_planner/lineup_parse_dispatch.py#L43), [`product_master_workflow.py:1054`](../../apps/api/app/services/imports/product_master_workflow.py#L1054)
- PROPOSAL — Adapt candidate responses at their current serializers first, including pagination, confidence and blockers. [`dsi_mapping_candidates_list.py:27`](../../apps/api/app/services/imports/dsi_mapping_candidates_list.py#L27), [`shipment_mapping_candidates_list.py:46`](../../apps/api/app/services/imports/shipment_mapping_candidates_list.py#L46), [`resolve.py:490`](../../apps/api/app/services/cpor/historical_import/resolve.py#L490), [`cst_mapping_candidates.py:503`](../../apps/api/app/services/imports/cst_mapping_candidates.py#L503)

#### 5. Entity resolution

- PROPOSAL — Swap comparable party lookups to the scoped cache. Keep region/channel keys separate from per-customer stores. [`resolve.py:371`](../../apps/api/app/services/cpor/historical_import/resolve.py#L371), [`pipeline.py:294`](../../apps/api/app/services/cpor/customer_calendar/pipeline.py#L294), [`shipment_resolved_entities.py:65`](../../apps/api/app/services/imports/shipment_resolved_entities.py#L65), [`customer_sell_through.py:850`](../../apps/api/app/services/imports/customer_sell_through.py#L850), [`customer_sell_through.py:1686`](../../apps/api/app/services/imports/customer_sell_through.py#L1686)
- PROPOSAL — Perform the D-068 swaps below after reconciling the named shadow differences. [`distributor_sales_inventory.py:2494`](../../apps/api/app/services/imports/distributor_sales_inventory.py#L2494), [`shipment_evidence_import.py:413`](../../apps/api/app/services/imports/shipment_evidence_import.py#L413)

##

## 6. Proposed import-boundary check

**PROPOSAL ? fail a pull request when it introduces a dependency on a retired implementation.** Start with D-068. Add one rule for each subsequent stage once Warren approves the public entry point and any domain adapters. The approved matcher and the older single-token helper share a file, so this rule must distinguish their exported names. [product_resolution_standard.py:482](../../apps/api/app/services/imports/product_resolution_standard.py#L482), [product_resolution_standard.py:57](../../apps/api/app/services/imports/product_resolution_standard.py#L57).

| Decision | Proposed behavior |
|---|---|
| Scope | PROPOSAL ? cover production Python, TS and TSX consumers, including entry pages, task wrappers and re-export modules. For each stage list the public path, approved exported names, retired modules or symbols and narrowly scoped adapters. |
| Fast path | PROPOSAL ? compare a PR with its merge base. Parse changed files only, using the Python AST and TypeScript compiler resolver. Cache the module index by commit and resolver configuration. For a changed re-export, revisit the affected reverse importers. A path-alias or rule change invalidates the corresponding cache entries. |
| Resolution | PROPOSAL ? normalize package-relative paths, aliases, named imports, namespace-member access, re-exports and literal dynamic imports to the defining module and symbol. Report unresolved computed imports in governed packages for review. |
| Decision rule | PROPOSAL ? fail on new forbidden caller/module/symbol relationships or additional forbidden import sites in an existing caller. Compare multisets of normalized imports, ignoring line moves. An existing call site can survive unrelated edits. Retire its exception as the swap lands. Apply whole-module rules only to modules devoted to a retired implementation. |
| Example | PROPOSAL ? reject a new import of the private DSI product resolver from a CPOR parser. Report the caller file and line, forbidden target, approved symbol and D-068. Accept the approved named matcher. Keep legitimate imports of unrelated index types available. [distributor_sales_inventory.py:951](../../apps/api/app/services/imports/distributor_sales_inventory.py#L951), [claim_evidence.py:10](../../apps/api/app/services/cpor/claim_evidence.py#L10). |
| Limits | PROPOSAL ? run the check without services, database access, type-checking the whole application or loading workbooks. Verify direct, aliased, namespace, re-exported, added and removed dependencies before activation. An algorithm copied into a new file may have no import dependency, so duplicate detection remains a separate review. |

### Decisions for Warren

**ASSERTED ?** `docs/import-system-audit-20261211` covers source HEAD `b5a5db5c`. The largest groups in ?2 are steward UI (23), parsing and normalization (10), mapping and layout memory (10), and background work (9).

**PROPOSAL ?** approve or amend the owners in ?5 for intake and workbooks, mapping, parsing, entity resolution, steward UI and plans, staging, fact writes, supersession and progress. Decide whether to enforce each approved boundary as its adapters land. D-068 settles product matching. The open product decision is how to handle changed and newly held rows before migrating DSI and shipments. [Recorded differences](../../docs/memory/CURRENT.md#L20).

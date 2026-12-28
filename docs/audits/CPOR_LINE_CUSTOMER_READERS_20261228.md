# Who reads CPOR case lines and the case's customer (BACKLOG-307)

Made on 28 Dec 2026, before a case could have several customers and before a line could be voided.
"Moved" means the reader now uses the customer of the line, not of the case.

## Two rules that hold everywhere

1. **A voided line does not count.** One shared rule adds this to every ORM read of case lines
   (`apps/api/app/db/case_line_scope.py`). The query model states the same rule in
   `apps/api/app/query/model/rules.py`. Only these reads ask for voided lines: the list of voided lines
   on a case, void and restore, and the matching of the historical import.
2. **My accounts.** While it is on for a request, only the lines of those customers are read, and only
   the cases that have one. A write works on the whole case and then shows only the person's part.

## API

| Area | Files | What changed |
|---|---|---|
| Case list, one case, filters, counts | `endpoints/cpor_cases.py`, `cpor/case_customers.py` | Moved. All customer names, each with its share. A filter finds a case by any of its customers. |
| Account access | `core/my_accounts.py`, `api/case_accounts.py`, `api/v1/router.py` | Moved. Applies to cases, sign-off, FX, exports and the calendar. |
| Settlement of one case | `cpor/settlement.py`, `cpor/settlement_desk.py` | Moved. Claims and sell-out are read per customer and product. |
| Settlement book | `cpor/settlement_book_read.py`, `cpor/close_for_review.py` | Moved. The end of reported sales is that of the customer who is furthest behind. |
| Payments | `cpor/payment_recon.py`, `endpoints/cpor_payment_evidence.py` | Moved. A payment without a customer is held back from a person who sees only part of the case. |
| Settle readiness, reapproval | `cpor/settle_readiness.py`, `cpor/budget_reapproval.py` | Per case. Only the void rule applies. |
| Budget | `budget_ledger.py`, `lineup/budget_position.py` | Ledger moved. Voiding a line writes opposite amounts; restoring takes them back. The budget position is per quarter, so only the void rule applies. |
| Planner history and signals | `cpor/planner_sellthrough.py`, `cpor/planner_signals/memory.py`, `cpor/cost_suggestion.py`, `cpor/promo_plan_builder.py` | Moved. |
| Comparisons and norms | `cpor/norms_and_comparable.py`, `cpor/support_bias.py`, `cpor/portfolio_intelligence.py`, `cpor/pivot.py`, `cpor/case_margin.py`, `cpor/incremental_unit_cost.py` | Moved. |
| Promotion load | `cpor/promo_load_recon.py` | Moved. Per customer and product. |
| Calendar and clashes | `cpor/customer_calendar/timeline.py` | Moved. A shared case is on the calendar of each of its customers. |
| Replaced cases | `cpor/case_supersession.py` | Warns when only some customers are the same. |
| Exports | `cpor/export_xlsx.py`, `cpor/profile_layout_export.py`, `endpoints/cpor_exports.py` | Moved. Each row names its own customer. Refused for a person who sees only part of the case. |
| Customer sign-off link | `cpor/customer_approval.py`, `endpoints/case_approval.py` | Refused for a case of several customers. |
| Dashboards | `semantics/models/default.yaml`, `query/model/rules.py` | Moved. The customer of support figures is the customer of the line. |
| Morning brief | `brief_signals.py` | Per case. The shared rules apply. |
| Sell-through causes, customer terms | `channel_intelligence/sell_through_causes.py`, `commercial_planner/term_proposals.py` | Moved. |
| Listings and prices | `listing_capture/cpor_activation.py`, `listing_capture/price_matrix.py` | Moved. |
| Stores and stock actions | `store_dc/read_model.py`, `store_dc/stock_actions.py` | Moved. |
| Merging customers | `customer_merge_keeper.py`, `customer_leftover_repair.py` | Moved. The merge finds the new column by its foreign key. |
| Where a product is used | `product_usage.py` | Counts voided lines too, because they still point at the product. |
| Product rankings, product versions, recompute, line dates | `intelligence/product_rankings.py`, `historical_import/product_versions.py`, `cpor/recompute.py`, `cpor/line_window.py` | No customer used. Only the void rule applies. |

## Web

| Screen | What changed |
|---|---|
| Case list and planner cards | All customer names of a case. The narrow column of the case list shows the first name and "+1", with all names on hover. |
| Planner timeline | A shared case is in the row of each of its customers. |
| Case page | A table with the share of each customer, a customer column on the lines, voided lines with who, when and why, void with a reason, restore, and a mark for a line that the file says is cancelled. |
| Settlement page | The same table and voided lines, a customer column, and a note instead of the sign-off link on a shared case. |
| Import, Resolve and Apply | "Loaded", "Ready, not loaded yet" and "Held". Checks grouped by reason. |

## Left as they are

- The FX list (`endpoints/cpor_fx.py`) gives the case's own customer id. It shows no customer name.
- The whole payments report is not limited by My accounts. It was not limited before either.
- "Create case from seed" refuses a seed that has the same product, distributor and quarter twice, as before.

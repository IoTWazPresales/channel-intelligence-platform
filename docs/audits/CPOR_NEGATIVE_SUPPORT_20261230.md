# CPOR support below zero: who reads it, and what changed (30 Dec 2026)

**The rule (Warren, 29 Dec 2026).** A line whose support per unit is below zero counts as zero support, planned and result, in local currency and USD. It never lowers another line, case, customer, quarter or total. The calculated figure stays stored and visible, marked "No support due". A return (negative quantity, positive support per unit) still lowers the total. A line without a cost says "Cost missing"; an unknown amount is not shown as zero. A tenant can switch to claiming the money back (`claim_back_negative_support`, off by default, Settings, Commercial tenant profile).

**One place.** `apps/api/app/services/cpor/pivot.py`: `counted_support` / `no_support_due` (Python) and `counted_support_sql` / `no_support_due_sql` (SQL). `tests/test_query_model_rules.py` and `tests/test_cpor_negative_support_rule.py` compare both, row by row. On the web nothing judges a sign: `noSupportDue.ts` reads `counted`, `no_support_due` and `cost_missing` from the API.

**No migration. No stored figure changes.**

## Every reader

Search: `support_unit`, `support_usd`, `ttl_support`, `ttl_support_usd`, `ttl_result`, `ttl_result_usd` in `apps/api/app`, `apps/api/scripts`, `scripts` and `apps/web/src`. No database view uses these columns.

### Uses the rule

| File (`apps/api/app`) | What it shows |
|---|---|
| `services/cpor/pivot.py` | Case totals per product, distributor and quarter |
| `services/cpor/payment_recon.py` | Owed, paid, outstanding, per case and per customer; the open book, FX blocked |
| `services/cpor/settlement_book_read.py` | The open book totals (through `payment_recon`) |
| `services/cpor/case_customers.py` | Each customer's share of a case (Python and SQL) |
| `api/v1/endpoints/cpor_cases.py` | Case list, case totals, and `counted` beside the stored figures of each line |
| `services/cpor/settlement.py`, `settlement_desk.py` | Settlement table and desk amounts; lines with no support due come last |
| `services/cpor/customer_approval.py` | The page a customer signs off |
| `services/cpor/case_margin.py` | Margin after support; the calculated figure is a separate field |
| `services/cpor/incremental_unit_cost.py` | Support per extra unit sold |
| `services/cpor/portfolio_intelligence.py` | Portfolio support and support per unit sold |
| `services/cpor/norms_and_comparable.py` | Usual support per customer and comparable cases |
| `services/cpor/support_bias.py` | Reserved against actual support |
| `services/cpor/budget_reapproval.py` | The amount that asks for a new approval |
| `services/budget_ledger.py` | Pending, committed and consumed amounts for new ledger rows |
| `services/lineup/budget_position.py` | Support drawn per line-up quarter |
| `services/cpor/promo_plan_builder.py` | Money already drawn, when the ledger has no figure |
| `services/cpor/export_xlsx.py` | Totals of the case export (the flag `no_support_due` marks the line) |
| `query/model/rules.py`, `query/model/loader.py`, `semantics/models/default.yaml`, `semantics/catalog/default.yaml` | Report builder and dashboards: CPOR support in USD and local |
| `query/handlers/a2_cpor.py`, `services/dashboard_templates.py`, `apps/api/scripts/n0115_parity.py` | Through the portfolio and the query model |
| `query/cache.py`, `query/shared_reads.py` | The tenant setting is part of every key, so a saved result of the other setting is never served |
| `api/v1/endpoints/cpor_fx.py` | A case where no line has support due gets no exchange rate suggestion |
| `services/cpor/recompute.py` | A line below zero keeps every figure that is stored when nothing changed. Only an empty USD figure is filled when the case has a rate, as before; no line below zero on `cip` has one. The caller names what changed: a quantity moves its own total, the exchange rate moves the USD figures, and a new price, margin, VAT or cost is calculated again, also below zero, and rounded only when stored. A line with USD only follows its quantity from the USD per unit |

Web (`apps/web/src`): `features/promotions-funding/` `CaseBookSurface`, `PlanWorkspace`, `CaseLineExtras`, `CaseMarginPanel`, `PromotionPlannerSurface`, `planner/PlannerDetailPanel`, `plannerLayout/CaseSidePanel`, `lifecycle.ts`, `PortfolioReadPanel` (through the API); `features/settlement/`; `cpor-cases/[id]/CporPaymentEvidencePanel`; `app/case-approval/page.tsx` (through the API).

### Keeps the original

| File | Why |
|---|---|
| `services/cpor/historical_import/*` (parser, staging, validate, apply, case rules and state, resolve, bulk steward, ignored names) and the web import screens (`CporBulkActions`, `CporFileAccount`, `cporHistoricalSteward.config`) | They check and load a file. Rows, lines and totals must equal the file, or the same file twice would look changed |
| `services/cpor/profile_layout_export.py` | Writes the case back in the columns of the file. Loading it again must give the same line |
| `services/cpor/export_xlsx.py`, columns Support/Unit and Support USD | The calculated figure per line; the totals beside it use the rule |
| Stored fields of a line, and voided lines, in `cpor_cases.py` | The calculated figure must stay visible; a voided line counts nowhere |
| `services/cpor/settlement.py`, check `ttl_result_mismatch` | Checks that the stored total equals unit times quantity |
| `services/cpor/promo_load_recon.py` | Returns the support per unit of the line; no screen shows it |
| `scripts/ops/cpor_ic_cip_test_planner_case.py`, `probe_promo_plan_evidence.py`, `rehearse_cpor_historical_apply.py`, `void_cpor_copied_lines.py` | Tools that compare stored rows |

### Not affected

`waterfall.py` (calculates a line, already gives 0 below zero), `evidence_basis.py` and the payment evidence profile (field names and labels only), `reportFixtures.ts`, design-lab fixtures, `PlanTemplatesSurface.tsx` (labels), `CporPromoLoadPanel.tsx` (type only).

## Averages: zero, not left out

A line with no support due counts as 0 in every average: support as % of price, support per unit sold, support per extra unit, reserved against actual, margin. A line made in CIP in the same situation is stored as 0 and already counts as 0 (one exception, as before: cost per extra unit shows an empty local figure for a stored 0, BACKLOG-307 (x)). Leaving the imported ones out would make a customer's usual support look higher than it was. Its units stay in. A line without a cost whose support is below zero is unknown: it is left out together with its units, in support per unit sold, support per extra unit, support as % of price, reserved against actual, and the margin of the line. `cip` has no such line today. When no other line gives an amount, the total of the portfolio, a group of it, and the HQ credit of matched lines is empty, not 0.

## A case where no line has support due

It keeps its status. It is not in "Awaiting approval" (Case book, planner card, planner queue), also not when the money ceiling flags it for a new approval, not in the exchange rate suggestions and not in the blocked list. A case with less than zero outstanding, for example because more was paid than is owed, is in its own list "Outstanding below zero", not under the blocked cases. The Case book has its own list and filter "No support due" for it, and the planner card says how many there are. On `cip` these are C24447247 (ended), C24448730 and C25551501 (cancelled); none is proposed today. "Declare booked FX mode" still counts such a case: the mode is needed to settle it, whatever the amount.

## Open: a planned quantity below zero

What is owed counts a line with a negative planned quantity, so a return lowers it. These readers leave out every line with a planned quantity of zero or less, as they did before: the portfolio, the report builder and dashboards (`cpor_line_positive_estimate`), the usual support per customer (`norms_and_comparable.py`) and reserved against actual (`support_bias.py`). They would show such a return nowhere. **On `cip` no live line has a negative planned quantity, so today they show the same figures with or without it.** The one return, C25120421 line 5891, has a planned quantity of 12 and a result of -2 (97.3235 a unit; result USD -10.4089): it is in all of them, and the result total is lowered.

## Kept as today: the line does not agree with itself

Five settled lines ("Sell-Through PP") have a planned total and a positive support per unit, but an estimate of 0. They count as they did: C24987437 line 15589 (44,215.41); C25222208 lines 17179 to 17182 (31,293.51, 31,293.51, 105,100.54, 385,368.64). No line has a negative total without a support per unit.

## Measured on `cip`, read only, code of `e83f7cc4` against the new code

124 live lines in 41 cases are below zero, all "Sell out PP": settled 94 lines in 33 cases, ended 19 in 5, cancelled 11 in 3. Together ZAR -3,660,734.63 and USD -208,425.73 planned, ZAR -160,776.48 and USD -9,183.50 result. None of them lacks a cost. (3 other live lines have no cost.)

| Figure | Before | After | Explained by |
|---|---|---|---|
| Open book, owed and outstanding, ZAR | 35,109,454.11 | 36,175,506.37 | C26332060 857,052.91 (8 lines); C26114583 182,243.20 (4); C25A96839 25,704.72 (5); C24447247 1,050.48 (1); C26B85362 0.96 (1) |
| Open book at booked rates, USD | 1,634,514.89 | 1,696,317.32 | The same 19 lines |
| Paid on the open book | 0.00 | 0.00 | |
| FX blocked, all cases, ZAR | 34,512,672.13 (137) | 34,512,673.09 (137) | C26B85362 |
| FX blocked, Case book page, ZAR | 24,315,778.98 (51) | 24,315,779.94 (51) | C26B85362 |
| Ageing 60+, all cases, ZAR | 7,813,827.07 | 8,879,878.38 | C26332060, C26114583, C25A96839, C24447247 |
| Ageing 60+, Case book page, ZAR | 253,296.63 | 1,318,297.46 | C26332060, C26114583, C25A96839 |
| Ageing 15 to 30, all cases, ZAR | 13,044,517.17 | 13,044,518.13 | C26B85362 |
| Portfolio support, USD | 27,202,385.87 | 27,410,811.61 | 106 lines |
| Portfolio support, ZAR | 482,932,163.98 | 486,592,898.62 | 106 lines |
| Support per unit sold, USD / ZAR | 72.9572 / 1,295.2313 | 73.5162 / 1,305.0494 | The same lines |
| Line-up support drawn, USD (budget ledger) | 1,021,481.59 | 1,021,481.59 | |
| Line-up support drawn, ZAR | 483,654,771.54 | 487,315,506.18 | All 124 lines, per quarter |

- **No other case changed.** The other 1,283 of 1,324 cases are identical in every read: detail, pivot, owed and paid, settlement, margin, customer page, exports, bias. No status and no status count changed.
- **No tolerance.** Amounts are compared at the four decimals that are stored, and the rounded totals of the book at the cent.
- **Each group on its own.** Every customer, product line, promotion type, status, quarter and case, and every customer and quarter in the norms, changed by exactly its own lines, in ZAR and USD. Errors cannot cancel each other.
- **Every other line counts for its stored figure:** checked for all 19,157 live lines, in the case and in the settlement.
- **The last cent of the open book.** The book adds up the cases at four decimals and rounds once: 35,109,454.1057 becomes .11 and 36,175,506.3730 becomes .37. The rounded figures differ by 1,066,052.26; before rounding the difference is 1,066,052.2673, exactly the 19 lines.
- **Ageing goes up** because these lines no longer lower the total of the other cases.
- **Budget ledger:** no row has a negative amount, so there is nothing to correct. Available, committed and drawn USD per quarter are the same.
- **Payments:** 28 cases with such a line have a USD payment. Against the result total at four decimals: the same distance for 20; the new total fits better for 4 (C25444508, C25551499, C25979959, C25980399: off by 262.0699, 918.1053, 0.0322 and 0.7523, now 0.0006, 0.0010, 0.0013 and 0.0000); the old total fits better for 4, each by one cent or less (C25116831 0.0007, now 0.0102; C25B03985 0.0032, now 0.0049; C25B02525 0.0032, now 0.0070; C26332059 0.0073, now 0.0076).
- **Norms:** the lines of some customers are read in no fixed order, so the last digit of an average can differ between two runs of the same code. Old and new were therefore measured one after the other.

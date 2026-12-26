# CPOR planner intelligence: design

> **Corrected 2026-12-26.** This is the committed copy of the 2026-12-25 design. Section 0 lists Warren's
> corrections and answers. They win over anything below, and the sections they touch are already edited.
> `DISCOVERY.md` and `TRADE_TERMS_PROPOSAL.md` are working notes that git ignores.

## 0. Corrections and answers

| # | Rule |
|---|---|
| 1 | Reservation margins come from each customer's and distributor's **own terms** (`commercial_customer_term`, `commercial_distributor_term`). There is no company-wide default. A missing term skips the item and names the customer or distributor. |
| 2 | One margin formula for the reservation: the one-after-another chain in `commercial_planner/lineup_pricing.py`. `compute_profit_with_reservation` moves to it, with its three callers: budget position, budget ledger and the line-up profit endpoint. The endpoint says it cannot calculate when it is not given a customer and a distributor. |
| 3 | Only prices whose outcome is `sold` can be suggested from tier 1. When none sold, tier 1 suggests nothing and shows "best tried, did not clear stock". |
| 4 | Terms & assumptions shows target cover per customer, and proposed margin, rebate, distributor margin and cover with their evidence. Warren confirms them one by one. Proposals come from the tenant's own cases and line-ups. There are no pre-filled values. An unknown stays empty, never 0. A customer's terms can only be saved once margin **and** rebate are known; the screen says so. |
| 5 | Promotion types used on the tenant's own cases are offered for one-click confirm, and stay editable. |
| 6 | Quantity: Sell-Through PP uses expected units; Stock PP uses stock to add; both show on every line. Other types get no automatic choice. |
| 7 | Stock PP, SPIV and Sell out PP cases count only in the widest average, labelled, and never for prices tried. |
| 8 | The margin floor is off until a value is set. It is a flag only. |
| 9 | One case can hold several lines for one product. Units are totalled per case and product. Prices are never averaged: each is listed. |
| 10 | The distributor of a line-up item comes from the customer's current line-up lines for the same product. Several with the same margin use that margin. Different margins, or no distributor, skip the item and say why. *Extended by 11.* |
| 11 | (27 Dec 2026) When the line-up names no distributor, use those that shipped this product to this customer; when there are none, those that shipped anything to this customer in the last 12 months. Only current shipped rows count. The screen shows which source was used and names distributors whose margins differ. |
| 12 | (27 Dec 2026) The promotion reserve is per product. There is no company-wide percentage. The Costs page gives a file of a quarter's line-up products without a SKU assumption, to fill in and upload. |
| 13 | (27 Dec 2026) No suggested price, and no end of its range, reaches a price that did not clear stock at this customer for this product in the last 12 months, unless a price as high or higher sold there after it. Suggestions are real shop prices. See section 11. |

**Found while building: the price that starts the chain.** The old reservation read `dap_evidence_local` as the shelf
price before `msrp_local`. DAP is the *result* of the chain in dollars (`lineup_pricing.py`): across the line-ups on
file, MSRP divided by DAP has a median of 25.9, which is the exchange rate times the margins. The reservation now
starts from `msrp_local` only, from the customer's own current line first, then the newest current line for the product.
An item with no MSRP is skipped and counted.

**Left alone:** plan line economics, product rankings and support bias still use the adding formula
(`calculator.compute_line_economics`). They are one entry in `docs/BACKLOG.md`.

Date 2026-12-25. Evidence is in `DISCOVERY.md` beside this file; "D3.1" means its section 3.1. Statements about today's code and data are `VERIFIED` there or here. Everything proposed is `ASSERTED` until built. Paths are under `apps/api/app/services/` unless they start with `apps/`.

## 1. What the planner will show

For each line: a **promotion price with a range**, a **quantity with a range**, the **reasons** behind each, and **flags**. Sell-through is the base of every figure. Any other signal may only adjust it, and always shows its source, date and reason.

The range is the main message. Past cases support a rough guide, not a precise forecast (D5).

**Rules kept throughout**

- Flags never block. Too cheap is a flag.
- No fuzzy matching. Products and customers join on ids only.
- Nothing is fixed in code per customer, brand or product. Thresholds are tenant settings.
- A signal with no data says so. "Not checked" is never shown as "none" or zero.
- Customer promotions learn from customer promotions first (3.2). Stock PP, SPIV and Sell out PP cases count only in the widest step.
- A planner's typed value is never overwritten (`dirty_fields`, already in place).

## 2. Structure: one planner, a thin layer

`build_promo_plan_draft` stays the only planner. `_compose_suggestion_row` (`cpor/promo_plan_builder.py:584`) calls one new package that reads existing services and returns adjustments.

| New file | Job | Reuses |
|---|---|---|
| `cpor/planner_signals/memory.py` | Past outcomes, uplift, dip, prices tried | `norms_and_comparable.build_comparable_cases`, `incremental_unit_cost` baseline settings, `intelligence_scope`, `planner_sellthrough` |
| `cpor/planner_signals/market.py` | Other customers' prices, competitors, listed, on promotion | `listing_capture/price_matrix.build_price_matrix`, `_approved_competitor_prices` |
| `cpor/planner_signals/supply.py` | Stock landing before the start | `store_dc/rules` (`distribution`, `lead_for_need`), `shipment_live_line`, `shipment_strict_pair` |
| `cpor/planner_signals/compose.py` | Pure functions: price, quantity, flags. No database access. | all of the above |

Not added: a second forecaster, cost path or planner. `services/demand_forecast` stays a comparison figure, because it measures distributor sell-out (D3.4).

## 3. Method

### 3.1 Run rate (base)

1. Take the customer's last 8 **reported** weeks (setting `PLANNER_SELLTHROUGH_RUN_RATE_WEEKS`).
2. A week with no row for the product counts as **zero**, once the product has been seen there.
3. Except when the last reported stock was below one week of sales. That week is **out of stock** and is left out.
4. Leave out weeks inside another promotion of the same product at that customer.
5. If fewer than 4 weeks remain, show the rate with the flag `thin_run_rate`.

This corrects the overstatement in D3.1.

### 3.2 Uplift when history is thin

Uplift = units a week in the window ÷ run rate before it. Start at 1.0 (no uplift), then move toward each narrower group in turn, using the **median** on a log scale:

> all cases → same promotion type → same customer → same customer and type → same customer and product

At each step: `new = (cases × group median + 15 × previous) ÷ (cases + 15)`.

- 15 is the caution setting. A group of 15 cases moves the answer halfway. A group with none changes nothing.
- **Range:** the middle 80% of past misses, added to the estimate. Use misses from lines of similar size (under 5, 5 to 20, over 20 expected units) when 20 or more exist, otherwise all sizes.
- **Shown:** the uplift, its range, the number of cases at every step, and the step that contributed most.
- **Fewer than 10 past cases in total:** uplift stays 1.0, with "Not enough past promotions to learn from" and no range.

**Checked against real cases** (D5): 80% ranges held 87% of the time on 45 applied lines and 83% on 373 staged lines. The point estimate only roughly matches the plain run rate, so the drawer shows **both** numbers, and the score is recomputed as cases close (phase 5).

### 3.3 Price

There is no price curve: the data does not support one (D5), and BACKLOG-094 rules it out. The price comes from the first tier that has data.

| Tier | Source | Suggested | Range |
|---|---|---|---|
| 1 | Prices tried for this customer, product and type, last 12 months, with the outcome `sold` | Median that sold | Lowest to highest that sold |
| 2 | Lower shelf prices seen at this customer for 14+ days while units sold | Most recent lower price | Lowest to current |
| 3 | Current regular price × median discount of this customer and type (fallback: type, then all) | That price | Middle 80% of past discounts |
| 4 | Nothing | None: "No price evidence" | None |

Tier 3's overall figure today: past prices were a median **16%** below normal, with the middle 80% from 6% to 24% (37 lines, Q5).

When prices were tried but none sold, tier 1 suggests nothing and the planner shows "best tried, did not clear stock". The later tiers may still suggest a price.

Each tried price is listed with date, uplift and outcome. A case with several prices for one product lists each one; they are never averaged. Prices are shown including VAT; ex-VAT sources are converted with the tenant rate (`planner_sellthrough.srp_from_price`).

**Outcome of a past case**

- `no_sales`: no units in the window.
- `too_slow`: units sold were fewer than `stock at start + landed in window − target cover × run rate`.
- `sold`: anything else.
- `unknown`: no stock figure. Never counted as sold or not sold.

### 3.4 Quantity: two numbers, not one

Warren's formula (uplift × run rate, less stock) answers "how much stock is needed". The case estimate means something else: the settled 2026-11-27 ruling says the forecast units on the case are the target **for units sold in the window** (`docs/CPOR_SETTLEMENT_SPEC.md:46-60`, VERIFIED). In example A the first is 0 and the second is 168. The planner therefore shows both.

```
weeks          = window days ÷ 7
expected_units = run_rate × weeks × uplift
stock_at_start = last reported stock − run_rate × weeks until the start + landing before the start (never below 0)
target_stock   = target cover weeks × run_rate × dip factor
stock_to_add   = max(0, expected_units + target_stock − stock_at_start)
```

- **Dip factor:** units a week in the 4 weeks after ÷ run rate, learned as in 3.2. Today's overall median is 0.81 (92 lines). It lowers the stock wanted afterwards, so the planner does not refill for sales already pulled forward.
- **Net gain**, shown beside the quantity: extra units in the window less units lost in the dip.
- Ranges use the low and high uplift.
- Sell-Through PP fills the case estimate with expected units; Stock PP fills it with stock to add. Other types fill nothing.

### 3.5 Cost, FX and supply

- **Cost:** call `suggest_intake_weighted_mac` when stock lands before the start; otherwise keep `suggest_sellthrough_mac`. If the customer reports no cost, show other customers' latest cost as a **reference**, never as this line's cost.
- **FX:** `load_rate_on_or_before(today)`. Show the cost of landing stock at today's rate, and the change in support for a 5% move.
- **Arrival:** ship confirm date + learned days for that route. The median decides "lands before the start"; the slow 10% decides the flag `may_land_late`. An open line with no ship confirm, or past its date in an old file, is **unconfirmed**. It is shown as a second scenario and never added silently.

### 3.6 Flags

| Flag | Raised when |
|---|---|
| `below_margin_floor` | Dealer margin at this price is under the tenant floor. Off until a floor is set |
| `below_cost` | Price ex VAT is under cost |
| `too_cheap` | Price is under every price tried and under every current price elsewhere |
| `channel_conflict` | Price undercuts our current price at another customer by more than the tenant tolerance |
| `above_competitor` | An approved competitor price is lower |
| `will_not_clear` | Expected units leave stock above target cover at the end |
| `may_run_out` | High end of expected units exceeds stock at start |
| `may_land_late` / `supply_unconfirmed` | See 3.5 |
| `aged_customer_stock` / `aged_distributor_stock` | From existing aged-stock rules, with the count date |
| `not_listed` / `listing_not_checked` / `already_on_promotion` | From listing capture |
| `end_of_life` / `successor_due` | Product lifecycle or roadmap |
| `calendar_clash` | Overlaps another promotion or customer event |
| `over_budget` | Support exceeds the remaining reservation or cap |
| `old_data` | Any input older than the tenant's age limit (proposed 28 days) |

## 4. Response shape

Added to each row of `/cpor/intelligence/promo-plan-draft`, its `/recompute`, and `/cpor/cases/{id}/cip-quantities`. Existing keys stay, so current screens keep working. The two draft requests gain optional `window_start`, `window_end` and `promotion_type`. Without a window the quarter dates are used and `window_assumed: true` is returned.

```json
"intelligence": {
  "version": "planner-signals.v1",
  "price": {
    "suggested": 6999, "low": 6499, "high": 6999, "currency": "ZAR", "vat": "incl",
    "tier": "tried_here", "case_count": 3,
    "tried": [{"case_code": "...", "price": 6999, "from": "...", "to": "...",
               "uplift": 0.32, "outcome": "too_slow"}],
    "empty_reason": null
  },
  "quantity": {
    "expected_units": {"value": 168, "low": 43, "high": 476},
    "run_rate_only_units": 114,
    "stock_to_add": {"value": 0, "low": 0, "high": 204},
    "net_gain_units": null,
    "run_rate": {"weekly": 99.6, "weeks_used": 8, "weeks_out_of_stock": 0, "as_of": "..."},
    "uplift": {"value": 1.48, "low": 0.38, "high": 4.18,
               "steps": [{"group": "customer_type", "cases": 13, "median": 2.04}]},
    "empty_reason": null
  },
  "signals": [{"key": "inbound", "state": "used|reference|not_checked|no_data",
               "effect": "stock_at_start", "value": 0, "unit": "units",
               "source": "fact_inbound_shipment", "as_of": "...", "reason": "..."}],
  "flags": [{"key": "will_not_clear", "severity": "warning", "text": "...", "blocks": false}]
}
```

A failed read returns `state: "failed"` for that signal and leaves the rest of the row intact.

## 5. Build phases

Each phase ships alone. **No phase needs a migration.** The current head is `20261218_0071`.

### Phase 1. Reservation back, run rate corrected

**Reservation**

1. Move the body of `derive_planned_reservations_with_diagnostics` (`lineup/budget_position.py:106-247`) into a sync core in the same file. The async function calls it through `db.run_sync`.
2. `derive_planned_reservation_sync` calls the same core and totals it. One calculation, two callers.
3. Filter by period before applying the row limit.
4. Return coverage: items used, items skipped by reason, units covered.

| Status | When | Screen |
|---|---|---|
| `not_configured` | No item could be calculated | The reasons, with the customers and distributors that have no terms |
| `no_lineup` | No line-up for the quarter | "No line-up for 2027Q1" |
| `partial` | Some items skipped | Amount plus "covers 38 of 177 items" |
| `ok` | All items used | Amount |

**A `partial` reservation never sets `create_blocked`.** It is too low by definition, so an "over" result would be false (D4). A full one keeps today's confirm step.

**Run rate:** rules 1 to 3 and 5 of section 3.1. (Rule 4 needs past cases, so it comes in phase 2.)

| Item | Detail |
|---|---|
| Files | `lineup/budget_position.py`, `cpor/promo_plan_builder.py`, `cpor/planner_sellthrough.py`, `apps/api/app/api/v1/endpoints/cpor_cases.py` (text) |
| Response | `budget_check` gains `reservation_status` and `reservation_coverage`; `planned_from_lineup_derived` becomes real |
| Screens | `PromotionPlannerSurface.tsx`: Planned reserve card (616) and Funding gaps card (489) read `/lineup/budget-position`. `PlanWorkspace.tsx` budget figure (626) shows the status. `PromoPlanBuilderPanel.tsx` summary text. |
| Tests changed | `test_planner_sellthrough_sources.py` 209 and 419; `test_lineup_reporting_filter_db.py` 117; `test_lineup_reporting_reads.py` 145 to 170 (now assert the reporting-customer filter **is** applied); `PlannerLayout.test.tsx` 137 and 270; `PromotionPlannerSurface.test.tsx` 182 |
| Tests added | Sync and async give the same total; each status; partial never blocks; missing week is zero; out-of-stock week is left out |
| Needs from Warren | The customer and distributor terms. Until then the cards name what is missing. |

### Phase 2. Quantity and price memory

| Item | Detail |
|---|---|
| Files | New `planner_signals/memory.py`, `planner_signals/compose.py`; `promo_plan_builder.py` (switch past cases on at 784, replace `blend_cip_quantity` at 532); `cpor_cases.py` request fields |
| Response | `intelligence.price`, `intelligence.quantity`, first `signals` and `flags` |
| Screens | `PlanWorkspace.tsx` drawer (1085 to 1175): "CIP quantity" becomes **Suggested quantity**; a new **Suggested price** block above it, with tried prices as a short table. `PromoPlanBuilderPanel.tsx` grid: range under the price and quantity cells. |
| Tests changed | `test_cip_quantities.py` 19 to 49; `test_planner_sellthrough_sources.py` 199, 441, 511; `test_planner_sellthrough_db.py` 354; `test_cpor_aged_stock_propose.py` 260; `test_promo_plan_builder.py` 199 to 302; `test_promo_plan_builder_vat_guard.py` |
| Tests added | Uplift with 0, 1 and many cases; no use of later cases; overlapping promotions left out; both worked examples as fixed cases; empty states |
| Speed | Load a customer's cases and weekly rows once per draft, not per line |

### Phase 3. Stock, supply, cost and FX

| Item | Detail |
|---|---|
| Files | New `planner_signals/supply.py`; `compose.py`; `promo_plan_builder.py` cost call (`_cost_payload` 204) |
| Response | Inbound, aged stock, cost and FX signals; `stock_to_add` uses landed stock |
| Screens | Drawer "Cost suggestion": bucket table and FX line. New **Stock and supply** block. `PlannerDetailPanel.tsx` Stock health and the Low stock risk card (482) become real. |
| Tests changed | `test_planner_sellthrough_sources.py` 285 to 350, 517, 556 to 589; `test_aged_stock_*` rule text; `PlannerLayout.test.tsx` 229 |
| Tests added | Open line and shipped twin counted once; unconfirmed line never added; late flag from the slow 10% |
| Data needed | A shipment file newer than 2026-11-02 |

### Phase 4. Market, visibility, life cycle, calendar

| Item | Detail |
|---|---|
| Files | New `planner_signals/market.py`; `promo_plan_builder.py` 423 to 451 (remove the stubs); reuse `sell_through_causes._replacements` |
| Response | Market, listing, life-cycle and calendar signals and flags |
| Screens | Drawer block **Market position**: our price at other customers, competitors, listing state, each with a date |
| Tests changed | `test_planner_sellthrough_sources.py` 272 and 314; `test_cpor_aged_stock_propose.py` 200 and 245 |
| Tests added | "Not checked" against "not listed"; unapproved competitor ignored; old listing flagged |
| Data today | Listings for Evetech and Takealot. Competitors, roadmap and calendar are empty and will say so. |

### Phase 5. Suggested, chosen, outcome

| Item | Detail |
|---|---|
| Files | `create_case_from_promo_draft` (1068), `cpor/close_for_review.py` (outcome); new `GET /cpor/intelligence/suggestion-scorecard` |
| Storage | Suggestion saved in `cost_evidence_json.planner.intelligence` at create. Choice and outcome written as `cpor_case_event` rows: `planner_suggestion_chosen` and `planner_suggestion_outcome`. Both columns exist. |
| Rule kept | `result_qty` is still written only by settlement |
| Screens | Drawer: "Suggested 6,999, chosen 6,499, result 12 units". A small scorecard on the planner page: typical miss and how often the range held. |
| Tests added | Later recalculation never changes the stored suggestion; outcome written once; excluded cases left out |

## 6. Worked example A: good history

**Makro, 90NB0ZT2-M00J00 (E1504G), Sell-Through PP, 30 March to 6 April 2026.** Case C26545886, replayed using only what was known on 29 March 2026. Data VERIFIED Q11; uplift computed by the 3.2 method on applied cases (Q5).

| Step | Figure | Source |
|---|---|---|
| Run rate | **99.6** a week, 8 weeks | Sell-through to 23 March |
| Window | 8 days = 1.14 weeks, so 114 units without uplift | |
| Uplift | **1.48** | 62 past cases; 23 same type (median 1.18); 25 Makro (1.71); 13 Makro and type (2.04); 4 Makro and product (0.88) |
| **Expected units** | **168**, range 43 to 476 | 80% range of uplift, 0.38 to 4.18 |
| Stock at start | 862 on 9 March, less 192 sold since = about **670** | No delivery for this product seen in the shipment data near the date |
| Target stock | 4 weeks × 99.6 = 398 (before any dip factor) | Tenant default |
| **Stock to add** | **0** | 168 + 398 − 670 is below zero |
| Prices tried | 6,999 (Sep 2025, 74 of 400 units claimed); 6,999 (Dec, uplift 0.32); 6,499 (Jan, uplift 1.22) | Past cases |
| **Price** | **6,999**, range 6,499 to 6,999 | Tier 1, 3 cases. Normal price 7,999. |
| Our price elsewhere | 6,999 at Hifi, Incredible Connection and Amazon (their 6,086 ex VAT; Amazon's VAT basis is ASSERTED); 7,390 at Takealot | Weeks of 16 and 23 March |
| Support | At cost 6,160 and 5% margin: 6,999 needs **R379** a unit; 6,499 would need about R792 | `cpor/waterfall.py`; R379 matches the case |

**Flags:** `will_not_clear` (168 expected, 272 needed to reach 4 weeks). At 6,499, `channel_conflict` and `too_cheap` would also be considered.

**What happened:** the case chose 6,999 and 165 units. It settled at **165**. Sell-through was 154 in the first week and 167 in the second, which is about 178 for the 8 days.

**What today's formula would have said:** the average of 13 weeks × 99.6 (1,295) and surplus stock (272), or about **783 units**.

One close result is encouraging, not proof. The backtest is the evidence.

**Corrected 27 Dec 2026:** the planner now suggests **no price** here. See section 11.

## 7. Worked example B: thin history

**Evetech, 90NR0MD1-M002N0 (FA608P), a Sell-Through PP planned for 11 to 24 January 2027, seen from 25 December 2026.** No past case for this product at any customer has been applied. Data VERIFIED Q11 and Q12.

| Step | Figure | Source |
|---|---|---|
| Run rate | **8.9** a week from 7 weeks | Sell-through to 23 November, **32 days old**. Week of 9 November has no row and stock was 2 the week before, so it counts as out of stock. |
| Window | 2 weeks, so 17.7 units without uplift | |
| Uplift | **0.97** | 68 past cases; 28 same type (1.18); 10 Evetech (0.93); 5 Evetech and type (0.80); **0** for the product |
| **Expected units** | **17**, range 4 to 51 | 80% range, 0.25 to 2.86 |
| Stock at start | 42 on 23 November, run down over 6 weeks = about **0** | Plus 48 units due 15 December, **unconfirmed** (file dated 2 November). If landed: about 37. |
| Target stock | 4 weeks × 8.9 = 35 (before any dip factor) | Tenant default |
| **Stock to add** | **53** if the 48 did not land, **16** if they did | Two scenarios, both shown |
| Own shelf prices | 29,499 to 29,999 from 7 October to 4 November; **39,999** since 12 November | Listing capture |
| **Price** | **29,999**, range 29,499 to 39,999 | Tier 2, **0 cases**: weak evidence |
| Cost | Evetech reports none. Reference: 31,408 at Hifi and Incredible Connection. Landing stock: $1,826 × 17.7504 = about R32,400 | Sell-through; inbound; FX of 24 December |
| Support | **Not computed**: no cost and no dealer margin for Evetech | |

**Reasons shown:** units averaged 10.8 a week in the five weeks near 29,999, and 4 a week in the two weeks reported at 39,999. The stock-out sits between them, so the planner says "may be price, may be stock".

**Flags**

- `below_cost`: 29,999 is 26,086 ex VAT, against a reference cost of 31,408. Support would need at least R5,322 a unit before any dealer margin.
- `supply_unconfirmed`, `old_data`, `thin_history`, `may_run_out`.

Two earlier deliveries to Evetech took 74 days from ship confirm, against a normal 41. That supports treating the 15 December date with care.

## 8. Decisions only Warren can make

Answered on 2026-12-26; see section 0. Decision 1 is replaced by correction 1. Job 1714 is applied separately.

| # | Decision | Recommendation |
|---|---|---|
| 1 | **Reservation margins** (customer margin, customer rebate, distributor margin) and SKU assumptions for current products. Without them the reservation stays empty after the fix. | Enter the margins now. Load a 2027Q1 line-up and its SKU assumptions before relying on the budget check. |
| 2 | **Apply import job 1714?** It raises usable cases from 92 to as many as 414 and gives Hifi, Amazon and Takealot a memory. It also touches all 305 imported cases and has 437 duplicate-line blockers. | Yes, but first apply it in the test database, review the blockers and compare the 305. |
| 3 | **Which quantity fills the case estimate?** | Units expected to sell for Sell-Through PP; stock to add for Stock PP. Show both on every line. |
| 4 | **The margin floor**, as a tenant setting. | Set one number for the tenant, flag only. Until it is set, only `below_cost` is shown. |
| 5 | **May Stock PP, SPIV and Sell out PP cases inform customer promotions?** | Yes, only in the widest step ("all cases"), clearly labelled. Never for prices tried. |
| 6 | **Target cover per customer.** Everyone is on 4 weeks today, which makes nearly every Makro case "did not sell". | Enter real targets for the reporting customers. Keep 4 weeks as the fallback. |

`cpor_promotion_types` is also empty in tenant settings, so creating a case from the planner without a seed case fails today. It needs filling, but the values are already known from past cases, so it is set-up work, not a decision.

## 9. Risks

| Risk | Handling |
|---|---|
| People trust the middle number and ignore a wide range | Range always beside the number; case count always visible |
| Uplift does not beat the plain run rate as cases grow | Phase 5 scorecard. If it still loses, show the run rate as the suggestion. |
| Promotions were run on products already moving, or already dying | Cannot be separated with this data. Stated in the drawer help text. |
| Old files look current | `old_data` flag and a date on every signal |
| Reported price is used as proof of promotion price | Not used for that (D3.1). `promo_load_recon` needs its own review. |

## 10. Phase 2 as built (26 Dec 2026)

This section wins over the design figures above.

- **Past results:** one per case and product. Only Sell-Through promotions feed the type, customer and product steps; every type counts in "All past promotions, every type". A step with the same results as the one before is dropped, so nothing counts twice.
- **Weeks:** a week belongs to a window when at least 4 of its days (or the whole short window) are inside. 75% of the window's weeks must be reported. The base is up to 8 weeks from the 84 days before, at least 4.
- **Uplift** is smoothed by half a unit on both sides. The **range** is the middle 80% of past misses, each case judged only from earlier ones; it needs 10 misses. The dip can only lower refill.
- **Price:** tier 1 is a real price that sold in the last 12 months. Tier 2 is the latest 14 days or more below today's shelf price while units sold. Tier 3 is the regular price less the median of at least 3 past discounts. Otherwise "No price evidence", with the best price tried.
- **Quantity used:** Sell-Through PP takes expected units; the three Stock PP types take stock to add; other types get none. Typed quantities are kept and listed.
- A case that has started is judged on what was known at its start. Inbound stock is "not checked" until Phase 3.

**Worked examples** (fixed in `tests/fixtures/planner_worked_examples.json`)

| | Design | Built | Why it changed |
|---|---|---|---|
| A uplift | 1.48 (0.38 to 4.18) from 62 | 1.31 (0.35 to 2.75) from 140 | More applied cases; correction 7; no double count |
| A expected units | 168 (43 to 476) | 149 (39 to 313); settled 165 | Follows the uplift |
| A price | 6,999 | 6,768 (6,153 to 7,472), then **none** (section 11) | Correction 3: none of the tried prices cleared stock. Correction 13: 6,768 is above the 6,499 that failed |
| B uplift | 0.97 | 1.19 (0.31 to 3.23) from 155 | As for A |
| B expected units | 17 (4 to 51) | 21 (6 to 57) | Follows the uplift |
| B stock to add | 53 | 52 | Follows the uplift and dip |

**Backtest** (read only on `cip`, each case predicted from earlier-ended ones)

| | Lines | Range held | Typical miss, run rate | Typical miss, learned | Predicted / actual, run rate | Predicted / actual, learned |
|---|---|---|---|---|---|---|
| All | 136 | 96 of 124 (77%) | 1.69x | 1.72x | 0.61 | 0.85 |
| Sell-Through PP | 76 | 53 of 70 (76%) | 1.65x | 1.76x | 0.66 | 0.92 |

The learned uplift does not reduce the typical miss. It removes most of the under-prediction. Ranges are wide: the high end is about 10 times the low end.

**Reservation by hand** (line-up item 1, 90NB0ZR2-M04860, Game, 653.7074 units). Today it is skipped: Game has no saved terms. With trial inputs of 8.9% margin, 10.6% rebate and 7% distributor margin (not saved): 5,999 / 1.15 x 0.911 x 0.894 x 0.93 / 18.61 = USD 212.3115 a unit; x units x 10% = USD 13,878.96. The planner gives 13,878.96. The old adding formula gave 13,468.07.

## 11. Price, distributor and reserve fixes as built (27 Dec 2026)

This section wins over section 10.

**Price limit.** The limit is the lowest price with the result "did not clear stock" or "no sales" in the last 12 months. A past promotion that sold, ended later and was priced as high or higher removes a failed price from this rule. "Sold" means the result of a past promotion, not units sold at a shelf price. A source whose price reaches the limit is passed over and the next source is tried. It is never lowered to fit, because nothing shows that a lower price works. When a suggestion is under the limit but the top of its range is not, the top is cut to the highest shop price under the limit.

**Shop prices.** An ending is the last two digits and the cents. It counts when at least 3 different prices use it, and at least half as many as the most used ending. Different prices are counted, not days or pages, so one repeated or misread price counts once. This customer's past promotion prices and 12 months of its shelf prices come first, then every customer's. The price is rounded down, by less than 100. On `cip` every customer learns 99.

**Worked example A, Makro 90NB0ZT2-M00J00, 30 March to 6 April 2026.** 6,499 (January) and 6,999 (twice) did not clear stock, and nothing sold there later. The usual discount gives 6,768, which is above 6,499, so it is passed over. The planner shows no price and says "6,499 did not clear stock. A lower price has not been tried." The quantity does not change: 149 (39 to 313). The real case ran at 6,999 and settled at 165 units, about the expected number, but 272 were needed to reach 4 weeks of cover. By this rule that price did not clear stock either. Example B does not change: 29,999 (29,499 to 39,999).

**Effect on `cip`** (27 Dec, read only, 861 customer and product pairs): 340 suggestions change. 333 drop by less than R100 to an ending in 99, 4 change only the top of the range, and 3 become "none": Makro 90NB0ZT2-M00J00 (6,768) and 90NB1502-M00J10 (22,845), and Game 90NB1542-M007D0 (7,443).

**Distributor coverage on `cip`** (27 Dec, read only; items with a distributor, before and after):

| Quarter | Items | Before | After: line-up / product shipped / customer shipped | More than one distributor |
|---|---|---|---|---|
| 2025Q1 | 126 | 0 | 0 / 95 / 31 | 38 |
| 2025Q2 | 258 | 6 | 6 / 173 / 79 | 71 |
| 2025Q3 | 192 | 16 | 16 / 146 / 30 | 41 |
| 2025Q4 | 190 | 20 | 20 / 149 / 21 | 31 |
| 2026Q1 | 221 | 0 | 0 / 202 / 19 | 36 |
| 2026Q2 | 177 | 1 | 1 / 140 / 36 | 51 |
| 2026Q3 | 199 | 0 | 0 / 154 / 45 | 23 |

The reservation itself is still empty in every quarter: no customer or distributor terms are saved, and most products have no SKU assumption. An item with more than one distributor is skipped if their margins differ.

**Reserve per product.** `GET /commercial-planner/sku-assumptions/lineup-gaps` counts the products per quarter; `lineup-gaps.csv` gives the file in the import's own columns. It fills in the product codes, the tenant's VAT, the latest stored exchange rate and that rate's currency (USD). PM cost, total reserve and the promotion share stay empty. In the upload, a row with all three empty is "not filled in yet" and is not saved; a row with only some of them still blocks.

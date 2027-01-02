# CURRENT state

## 2 Jan 2027: a distributor sale counts once, built and tested, NOT live (newest; branch `feat/own-file-wins-20270101`, from `d487bc36`)

- **Where:** worktree `.worktrees/own-file-wins-20270101`, pushed, not merged and not deployed. **No migration.** Nothing written on `cip`. The deploy by itself changes no stored figure; the one-time correction does, after a backup and Warren's approval.
- **The rule (Warren, 31 Dec 2026):** own file, then combined file, then own file without customer names. For the days and products of an own file, combined rows move whole to `fact_distributor_line_superseded` with a reason, in both orders of loading, for sales and returns. They come back when the own file is deleted or gets another kind. Code: `dsi_own_file_rule.py`. No reader was changed.
- **Kind of file:** kept per distributor in the job, suggested from the content, shown and changed on the import (`DsiFileKinds.tsx`), with a preview. Files loaded before have no kind until the correction gives them one.
- **Identical rows** without an invoice number add up. **Stock:** two lines of one product and day add up.
- **Unknown customers** stay open and do not hold up the file; a later match adds their rows. A guessed customer is open at validation too. "Snapshot Date" is no longer taken as the distributor.
- **Preview on `cip`, read only, 19.8 s:** Mustek 132,281 units now, 44,150 stop counting, 111,388 left; Pinnacle 301,120, 91,516 and 233,153. "Left" includes rows of job 96 that were stored as the last of several (Mustek 23,257, Pinnacle 23,549, Rectron 6,860 sold and 7,384 returned). Per month: `docs/audits/OWN_FILE_COUNTS_ONCE_20270102.md`.
- **Proven on `cip_test` with a copy of the 11 loaded jobs (removed again):** correction, undo and re-apply end with the same rows; a second correction changes nothing; applying all files from nothing gives the same units.
- **Speed:** complete apply of a weekly file 18.6 to 22.5 s, before 17.8 to 18.0 s. Recompute after a change: about 3 minutes for Mustek or Pinnacle, in the worker.
- **Reviewed** by one fresh reviewer: 16 findings. Eleven fixed and one (number 3) half. One has only a warning on the screen (an own and a combined file for one distributor in one upload). The others are in BACKLOG-349 (h) or do not occur on `cip`.
- **Tests:** all 700 API test files and the 46 web test files of the import screens ran; type check 0 errors. Two tests still fail and failed before this work, since 1 January: `test_period_extracted_from_week_number_in_filename` and `test_multi_sheet_period_from_sheet_name` expect the week in the current year, while the parser gives 2026 for a week of 2027 that is still to come. Not changed here. Tests that failed side by side (deadlocks, one shared test row) pass alone. The payment matching tests need channels and a currency in the tenant settings file, which a new worktree does not have. One existing test got sale dates of its own, because an own file left behind by another test rightly replaced one of its rows; its checks are unchanged.
- **Not checked:** the new panel in a browser.
- **Next (Warren):** BACKLOG-349 (h), one question; then backup, deploy, correction.

## 31 Dec 2026: sell-through loads, payments and stored rows are LIVE (code `e4f4ba8a`, deployed 11:09 to 11:11 SAST)

- **Live now:** everything in the section below ("built and tested"). No migration, no data change on `cip`. "Stored rows to fill" was not run, no file was loaded again, job 918 was not corrected.
- **Deployed:** `feat/cpor-import-centre-20261211` fast-forwarded from `bf0e0f10` to `e4f4ba8a` and pushed. Web BUILD_ID `jPLE0tgVQ5Sp5B-3DxNS1`; worker, API and web restarted one by one through the supervisor (supervisor pid 27292, public address unchanged). No import and no worker task was running. At 11:21 all six components were healthy, API and worker on `cip`, public login 200, and there were no errors in the logs of the first 10 minutes. `cip-deploy.ps1` was not used: it refuses while `apps/web/tsconfig.listing-recovery-e2e.json` shows as changed.
- **Settings file:** the same hash before and after the deploy (`03e81152...`).
- **Decided by Warren, 31 Dec (BACKLOG-349):** ignoring a code does not take out figures that are already loaded. The history files are loaded again later, together with the customer sell-through forecast, after a preview and his approval.
- **Way back:** code `24c58292` (docs `bf0e0f10`) with web BUILD_ID `6xxb-2DsEt6km2fOio3G0`, kept in `docs/.tmp/finish/web-live-24c58292` (local, not in git). No database step.
- **Not checked:** the live app in a signed-in browser, the new screens included.
- **Next (Warren):** look at the new screens; pick the codes in "Stored rows to fill" (Product catalogue gaps page).

## 31 Dec 2026: sell-through loads, payments and stored rows, built and tested (went live the same day, see above; branch `feat/sell-through-payments-20261231`, from `bf0e0f10`)

- **Where:** worktree `.worktrees/sell-through-payments-20261231`, pushed, not merged and not deployed. The live app runs the main folder (section below). **No migration.** Nothing written on `cip`.
- **Sell-through, a code matched later (`553ed2fc`):** a later apply adds to what the file already loaded; before, it replaced it. The order of matching, loading twice, copies and ignored lines no longer change the result, and an older load does not replace a newer figure, for units and stock separately. When the newer file is deleted, the older figure comes back (`153892e8`).
- **Sell-through, stock without units (`35e4c7aa`):** the row is kept, with units "not reported".
- **Sell-through, screens (`2bf602c5`):** ignored codes can be brought back, one or many, with who and when. The apply step shows the job's own loaded figure and the weeks in the file.
- **Tests (`24b9392c`)** keep their uploads in a temporary folder; writing in an upload folder of a checkout fails the test.
- **Payments (`bf5042fd`, `153892e8`):** a payment is known by case, application number and deduction number, not by its row. The same numbers with another amount wait for a person. Preview on `cip`, read only, all 3,375 stored payments: 0 added, 0 lost, 0 links lost. The code before would add 1,186 second payments (USD 7,835,287) when the rows are in another order.
- **Stored rows to fill (`77feff62`, `0af87be5`, BACKLOG-347):** a tab on the Product catalogue gaps page. List, pick, confirm, undo. Not run on `cip`. Preview: sell-through 401 rows, shipments 1,571, line-ups 7, distributor sales 0.
- **Small (`32ca1e48`):** BACKLOG-348 done; the setting "Stock promote type" is now "Promotion type for cases made from slow stock"; the decision on "Run shipment confirmer" is in BACKLOG-302.
- **Reviewed** by one fresh reviewer: 8 findings, 6 fixed, 1 is a question for Warren (BACKLOG-349 c), 1 was these documents.
- **Tests on the final code:** API on `cip_test`, all files, 7,019 tests, 26 skipped. 13 failed in the full run: 3 because the new routes were missing in the role lists (fixed after the run), 10 only beside other test files (they pass alone). None is left. Web: 2,427 tests in 360 files, 0 failed; `tsc` 0 errors.
- **Not checked:** the new screens in a browser.
- **Go live:** bring the branch into `feat/cpor-import-centre-20261211` (it follows directly on `bf0e0f10`), build the web, restart worker, API and web through the supervisor. No migration.
- **Next (Warren):** BACKLOG-349 (a) and (c); after the deploy pick the codes in "Stored rows to fill".

## 30 Dec 2026: the finished product matcher is LIVE, and the nightly backup also covers files (code `24c58292`, deployed 20:09 to 20:11 SAST)

- **Live now:** the section below ("built and tested, NOT live") and `06306a46`, `18f17343`, `8e544a6c`, `24c58292`. No migration, nothing written on `cip`.
- **Not sent is not received** (Warren, 30 Dec): in every step that asks what a distributor received, a shipment line counts only with a ship confirm date. One place: `shipment_evidence_read.py`. See the second D-068 addendum of 30 Dec. **Gate** on `cip`, read only, 241,922 distributor rows: 0 newly held, 1,154 newly matched, 3 with another product (5602598, 5603826, and 5958208, which gives 90NR0KS1-M00EX0). Other importers and 46,564 CPOR rows: no row changes product.
- **Nightly backup (02:30):** after the dump it copies the settings (dated, kept like the dumps) and new or changed uploaded files. Its own result is in `last_files.json` and on /admin/ops. **First run with files: the night of 31 Dec 2026.** Until then "Backups" on /admin/ops says "unknown". Restore: `docs/BACKUP_AND_DR.md`.
- **Settings:** every save keeps the version before it (the last 20). A server on another database than the live one, code of another checkout and all API tests are refused.
- **Deployed:** web BUILD_ID `6xxb-2DsEt6km2fOio3G0`; worker, API and web restarted one by one through the supervisor (supervisor pid 27292, public address unchanged). No import and no worker task was running. At 20:21 all six components were healthy, API and worker on `cip`, public login 200, and there were no errors in the logs of the first 10 minutes. `cip-deploy.ps1` was not used, for the reason given below.
- **Settings file:** the same hash before and after the deploy (`03e81152...`).
- **Open book:** ZAR 36,175,506.37, as before, read through the deployed service code in a read-only session. **Not checked:** the live app in a signed-in browser.
- **Way back:** code `b165ff77` with web BUILD_ID `seK901VuCUneVqXDSzUEM`, kept in `docs/.tmp/finish/web-live-b165ff77` (local, not in git).
- **Reviewed by Codex in two rounds:** 10 and 9 findings; 18 fixed (one of them for the greater part, the rest is in BACKLOG-302), 1 is a question for Warren. The fixes of round 2 were tested, not reviewed again.
- **Tests on `24c58292`:** API on `cip_test`, all test files, 6,889 passed, 19 skipped, 7 expected failures; one test failed only beside other groups (deadlock) and 13 only in a group with `tests/unit`, all pass alone. Web: type check and 622 tests in 102 files (pages and administration). Pester: 53, 33, 23 and 18 passed.
- **Next (Warren):** check the settings table; decide whether "Run shipment confirmer" on line-ups may count orders that are not sent (BACKLOG-302); look at /admin/ops on 31 Dec.

## 30 Dec 2026: the product matcher is finished, built and tested, NOT live (went live the same evening, see above; branch `feat/matcher-finish-20261230`, `f21d54c4` to `76c437ed`)

- **Where:** worktree `.worktrees/matcher-finish-20261230`, pushed, not merged and not deployed. The live app runs the main folder (section below). No migration, nothing written on `cip`.
- **Distributor sales** uses the one matcher in the import, the weekly files and the re-check. BACKLOG-289 and 303 are closed. Gate on `cip`, read only, 241,922 rows: 0 newly held, 2 with another product (5602598 and 5603826, accepted), 1,154 newly matched, of which 770 carry an ignore mark (129 by a person, these stay without a product). Stored rows change only when a file is validated or re-checked again.
- **CPOR cases:** what the distributor received is the first suggestion, confirmed by a person. Gate on 46,564 rows: 0 automatic matches change.
- **Two small faults:** the business unit after a changed line-up period (`02fb0d85`) and the "missing SKU assumption" mark per case (`0a024257`).
- **Other importers:** sell-through 1,330,369 rows, shipments 119,298, line-ups 3,446, bulk preview 2,143, article links 602: no row gets another product.
- **Speed on `cip`:** distributor job 604 validates in 73.1 s (71.0 s before; an earlier pair was 71.2 against 71.7), the re-check of a file takes 2 to 3 s more, once per file. The CPOR screen on job 978 loads first in 11.9 s (10.6 s before) and after that in 2.9 to 3.8 s (2.6 to 3.1 s before); runs differ by about a second.
- **Reviewed by Codex in two rounds, 22 findings:** 19 fixed, 1 fix taken back because it broke the gate, 2 are the same question for Warren. See the D-068 addendum and BACKLOG-302.
- **Tests on `76c437ed`:** API on `cip_test` 6,844 passed, 0 failed, 19 skipped, 7 expected failures, all 686 files. Fifteen tests failed only in a group with others and pass alone. Web: 2,416 passed in all 359 files; one test needed a second run alone.
- **Not checked:** the line-up dialog in a browser after its new texts; the live app signed in.
- **Settings file of the live app, 30 Dec, 13:09 to about 13:20:** a test copy of 11 Dec was written over it by mistake and it was then restored. The list of CPOR promotion types was rebuilt from the cases, so **Warren checks it on the Settings screen**.
- **Next (Warren):** check the settings; the open questions in BACKLOG-302; then deploy (worker, API, web).

## 30 Dec 2026: Job D is live, one product matcher for every importer but distributor sales (live; code `b165ff77`, deployed 11:43 to 11:46 SAST)

- **Live now:** everything in the section below that says "not deployed", and `b872a52a`. No migration, nothing written on `cip`.
- **Deployed:** web BUILD_ID `seK901VuCUneVqXDSzUEM`; worker, API and web restarted one by one through the supervisor (supervisor pid 27292, public address unchanged). No import and no worker task was running. At 11:56 all six components were healthy, API and worker on `cip`, public login 200, and there were no errors in the logs of the first 10 minutes. `cip-deploy.ps1` was not used, for the reason given below.
- **Way back:** code `ce101a41` with web BUILD_ID `JgalpvbuLWU65WPw_cEjL`; that web build is kept in `docs/.tmp/finish/web-live-ce101a41` (local, not in git).
- **Open book:** ZAR 36,175,506.37, as before. Read through the deployed service code in a read-only session. **Not checked:** the live app in a signed-in browser.
- **Decided by Warren, 30 Dec 2026:** the two distributor sales rows are accepted, what the distributor received becomes the first suggestion for CPOR cases, and the CSV paste on the Products page may keep creating products. See the D-068 addendum of 30 Dec.
- **Next:** distributor sales on the one matcher, the CPOR suggestion and two small faults are built in a separate worktree, `.worktrees/matcher-finish-20261230`, branch `feat/matcher-finish-20261230`. That work is not deployed and not merged here, so this folder stays equal to the live version and a restart is safe.

## 30 Dec 2026 — One product matcher for every importer but distributor sales (`8ce5a9fb` to `31f81471` and the review fixes `625fa560` to `2ff69b5e` and `5ee77a45` to `997d545e`; deployed 30 Dec 2026, see above)

- **Not deployed:** the live worker, API and web still run the code before this work. No migration, nothing written on `cip`.
- **What changed:** see the D-068 addendum of 29 Dec 2026 and BACKLOG-302. Shipments, line-ups, claim files, costs, article links, catalogue gaps, uploads by SKU and hand-entered stock now decide a product the same way as sell-through and CPOR cases.
- **Distributor sales is not switched.** Two of its 241,922 rows would get another product and its gate allows none. **Warren decides** whether they are accepted (BACKLOG-302). Its re-check after import still runs fewer steps than the import.
- **Reviewed in two rounds, faults fixed (30 Dec).** Round 1: received before dates now works for line-ups and forecasts; own tenant, own date and all codes of a row are used everywhere; ignored codes stay ignored; notes reach the person; inside longer text each word is read as if it stood alone. See the D-068 addendum. **CPOR cases do not use the received step:** it disagrees with a person's choice on 117 rows (**Warren decides**, BACKLOG-302). Round 2: 13 of 17 points fixed. Two codes of different products in one text are a conflict; a catalogue gap no longer overrides a customer's confirmed article, an ignored distributor line or a product someone else just chose; the automatic sell-through re-check leaves out ignored codes; line-up jobs carry the tenant of the request; costs use the date of their quarter; claim files keep every code column. **Four older points stay open** (BACKLOG-302): catalogue-gaps page and bulk stock without tenant, business unit after a changed period, queries in loops.
- **Measured again on `cip`, read only, old code against new code, with people's links and ignore marks:** sell-through 1,330,369 rows, CPOR 46,564, shipments 119,298, line-ups 3,446, article links 602. A link or choice of a person changes nowhere: 502,102 linked sell-through rows keep the linked product, 169,398 do not, exactly as before, nearly all because the barcode names another product. No row of a switched importer changes to another product. Newly matched: 16 CPOR rows (all `RC71L-Z116512W0W` with extra text) and 5 line-up rows. Newly held: 8 line-up rows of one keyboard (part 90XB0880-BKB180 is not in the catalogue and its model has two part numbers; the first was taken).
- **People will notice:** an unknown SKU in a hand-entered stock row is refused, no product is created. A name that only contains the text of a product no longer matches. A cost row whose SKU and part number name different products is refused.
- **Speed (measured on a quiet machine, old and new in turn, three runs each):** the largest shipment file, 9,503 rows: matching takes 0.12 to 0.18 s before and 0.55 to 0.71 s now. Of that, 0.23 to 0.37 s is preparation, once per catalogue load, and 0.32 to 0.39 s is the first pass over the rows; a repeated pass is as fast as before (0.15 to 0.19 s). So about half a second per file is added, and only part of it is the preparation. The whole run, with loading the catalogue, took 5.1 to 8.3 s before and 5.6 to 6.4 s now.
- **Stored rows are not matched again:** BACKLOG-347.
- **Also pushed and not live:** `b872a52a` (support_bias.py reads cases and lines in a fixed order, so the same data gives the same support figures).
- **Tests after review round 2, on `cip_test`:** 2,500 different API tests passed over several runs, none still fails; 9 web tests of the changed screen passed, `tsc` 0 errors. Two line-up test fixtures now give the job the tenant of its customers.
- **Tests after review round 1, on `cip_test`:** 1,387 different API tests of the importers and their neighbours passed, none failed; 94 web tests of the planner and import screens passed. The new tests are `tests/test_product_matcher_rows.py` and `tests/test_product_matcher_tenants_db.py`.
- **Tests and screens:** for the last step, on `cip_test`: 535 API tests passed and 241 web tests of the planner and shipment screens; `tsc` shows 0 errors (the 2 errors seen then were fixed in `63db449a`). Each importer has its own rows in `tests/test_one_product_matcher.py`. 20 of the 21 decision tests fail on the code before. Shipments and one line-up viewed at 1280x800 and 390x844 with a row matched on the part number; the Import Center opened on a distributor sales job at both sizes. Test data removed.
- **Next:** deploy (worker, API, web); decide the two distributor rows, the received step for CPOR cases, and the CSV paste on the Products page (BACKLOG-302).

## 30 Dec 2026 — CPOR support below zero never lowers what is owed (`7f760f55`, `9993ba23`, `1511ba4f`, deployed 30 Dec 2026, 04:06 SAST)

- **What changed:** see BACKLOG-307. Every reader, the averages and all figures: `docs/audits/CPOR_NEGATIVE_SUPPORT_20261230.md`. No migration, no writes to `cip`. No stored figure changes.
- **Rule:** a line with support per unit below zero counts as 0 and lowers nothing else. It shows "No support due" with the calculated figure. Without a cost it says "Cost missing". It lives in `services/cpor/pivot.py`.
- **Setting:** "Claim back support below zero" in Settings, off by default. On means it counts as before.
- **On `cip`, read only, old code against new code:** open book ZAR 35,109,454.11 to 36,175,506.37, explained by C26332060, C26114583, C25A96839, C24447247 and C26B85362. Portfolio support USD 27,202,385.87 to 27,410,811.61. The other 1,283 of 1,324 cases are identical. Budget ledger unchanged, no row to correct. No status changed.
- **Tests on `cip_test`:** 1,065 API tests of CPOR, settlement, budget, query and profile passed. 18 of the 19 new database tests fail on the code before. Web: 313 passed; `tsc` shows only the 2 known errors in `matchingActionParity.test.tsx`.
- **Screens** viewed on `cip_test` at 1280x800 and 390x844: Case book, plan, settlement desk, Settings. The test data is removed.
- **Independent review, round 1 (`9993ba23`, deployed 30 Dec 2026, 04:06 SAST):** a recompute with nothing changed keeps every stored figure of a line below zero; the line-up budget and the plan budget read only the tenant that asks; a line whose support is not known leaves the averages together with its units, and a total that is not known shows a dash instead of 0; a case where no line has support due is in its own Case book list and not in the approvals, the exchange rate suggestions or the blocked list; the tenant setting is part of every query cache key. Measured again on `cip`: every figure above is the same.
- **Tests after the review, on `cip_test`:** 1,077 API tests passed in groups; web 329 passed. Screens viewed again: Case book, plan, planner.
- **Review, round 2 (`1511ba4f`, deployed 30 Dec 2026, 04:06 SAST):** a line with USD support only follows its quantity; a new price is multiplied before it is rounded; a total of which nothing is known is empty, not 0; a case where no line has support due also stays out of the approvals when the money ceiling flags it; "Outstanding below zero" has its own Case book list. All 26 measured files on `cip` are the same as before this round. 1,082 API and 332 web tests passed; the 10 new or extended tests fail on `0bf18fe2`.
- **Open for Warren:** BACKLOG-307 (v) to (ac). "Recompute" fails on distributor-channel cases (686 on `cip`), as it did before this work.
- **Not checked:** the live app in a signed-in browser.

## 30 Dec 2026 — Known failing tests at zero; nightly backup ready to install (`901a1512`, `3f176913`, `8f66f935`, `fad38421`, deployed)

- **What changed:** see BACKLOG-247, 303, 343, 345 and 346. No migration, no writes to `cip`.
- **After an import:** the count of rows left on merged customers and distributors reads each table once instead of once per merged customer. On `cip_test`: about 19 minutes (3.3 s for one of 335 customers) to 3.6 to 4.5 s for all. The totals are the same, proven on two tenants with leftovers in several tables.
- **Settings page:** typing in the tenant form no longer redraws seven other panels (about 30% less work per run of its test).
- **Tests:** every test of the list passes alone and next to others. Tests that change table rules work on a private copy of the tables (`tests/_private_schema.py`), so they no longer have to run alone. Tests do not inherit `CIP_LISTING_LIVE_FETCH` from `.env`. Each changed test was shown to fail when its behaviour is broken.
- **Known gap, not a failing test:** today's 55 Evetech addresses have no URL pattern (BACKLOG-345).
- **Backup:** the restore of 29 Dec was good. It was recorded as failed because Windows PowerShell 5.1 broke the success line at the window width. Pester in PowerShell 5.1: 103 passed. No real backup or restore was run and the task is not registered.
- **Reviewed** by Codex, two rounds; its reports are in `docs/.tmp/overnight/`.
- **Deployed:** web BUILD_ID `Gel4THHuVyw_2GtFjMC3D`; worker, API and web restarted one by one through the supervisor at 01:04 to 01:06 SAST (supervisor pid 27292, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used, for the reason given below.
- **Not checked:** the live app in a signed-in browser.
- **Next (Warren):** the three steps in BACKLOG-247.

## 29 Dec 2026 — CPOR payments: the matching of the other imports, and finding the case (`36596e04`, deployed)

- **What changed:** see BACKLOG-307. No migration. Nothing was linked, matched or applied on `cip`.
- **Payments on `cip`, read only:** 3,375 payments with 2,544 codes, all from job 977 (`ken_cpor_pending.xlsx`, applied 12 Aug 2026), payment dates 10 Jan 2020 to 3 Aug 2026. 283 have a case, 3,092 do not.
- **Would link now:** 1,023 payments in 800 cases. Exact code: 1,004 payments, 790 cases, USD 12,019,965.72 and ZAR 115,451.30. Part of a combined code: 19 payments, 10 cases, USD 80,885.72. More than one case: 0. Still without a case: 2,069 payments, 1,474 codes, USD 20,931,599.62 and ZAR 1,025,761.77.
- **Paid and owed, before and after such a link (calculated, not written):** owed ZAR 478,418,383.78, paid ZAR 115,451.30 and outstanding ZAR 478,302,932.48 stay the same. Paid in another currency goes from USD 12,990,459.20 to 13,071,344.92, only in the 10 cases with a combined code. The case pages already count payments with the exact code.
- **Names:** 51 customer names are open; approved names of other imports match 11 of them, 1,230 rows.
- **Times:** on `cip_test`, a file of 3,000 rows: refresh 0.88 s, map one name 0.02 s, 100 new customers 0.66 s, undo 0.02 s, apply 2.78 s. In the browser on `cip_test`: map or ignore a name 0.2 to 0.3 s, link 0.4 s. On `cip`, read only: the list of job 977 2.6 s, the link preview 0.63 s, paid and owed of all 1,324 cases 0.73 s.
- **Tests:** API on `cip_test`: 2,142 passed (CPOR, settlement, budget, access, DSI, shipments, sell-through); 1 fails, the known `test_plan_customer_similar_name_ambiguous_falls_through_to_provisional`. In `test_dsi_customer_ignore_revalidate.py` one test did not finish in 11 minutes, because the DSI apply ends with a count of merged-customer leftovers in every table; with only that count switched off all 8 pass. Web: 2,358 of 2,360 passed; the other two time out under load and pass alone. `tsc` and eslint have no errors.
- **Screens** viewed on `cip_test` at 1280x800 and 390x844, next to the CPOR cases screen.
- **Deployed:** web BUILD_ID `uFxi5SAiIsI-Fksmoitpp`; worker, API and web restarted one by one through the supervisor at 20:52 to 20:54 SAST (supervisor pid 27292, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used, for the reason given below.
- **Not checked:** the live app in a signed-in browser.
- **Test data** is removed from `cip_test`. 52 budget rows stay there, because that table is append-only; they net to zero.

## 29 Dec 2026 — Costs and reserves per quarter; misread listing prices marked (`f6fe074b`, deployed)

- **What changed:** see BACKLOG-344 and BACKLOG-342.
- **Written on `cip`** (Warren's approval, backup `cip_20261229_180733.dump`, 4.08 GB, readable): migration `20261229_0073`; 14,783 Amazon and 3,048 Evetech readings marked as failed. Every count equalled its preview. The 31 cost rows are identical and undated. Readings of the other sites are unchanged. Nothing was deleted. To put the readings back: `scripts/ops/mark_misread_listing_prices.py --db cip --site <site> --undo --apply --allow-cip`.
- **Same before and after on `cip`, read only:** 65 answers that use these values (budget per quarter, line-ups, plans, promotion margins, rankings). The reservation is still empty in every quarter: no quarter has a reserve, VAT and exchange rate yet.
- **What waits for data:** products without a complete set: 2026Q3 77 of 77, 2026Q2 161 of 177, 2026Q1 88 of 91, 2025Q4 94 of 102, 2025Q3 85 of 91, 2025Q2 90 of 100, 2025Q1 48 of 58.
- **Where to upload:** `/costs` (Planning, Costs), or "Costs and reserves" in a line-up.
- **API tests on `cip_test`:** 921 passed in the affected files. 12 listing tests fail, the same 12 on `dcef87be`. **Web tests:** all affected folders pass, `tsc` has no errors.
- **Deployed:** web BUILD_ID `4-QMDwWkHLsdIqfluUk5j`; worker, API and web restarted one by one through the supervisor at 18:34 to 18:36 SAST (supervisor pid 27292, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used, for the reason given below.
- **Not checked:** the live app in a signed-in browser.
- **Test data** is removed from `cip_test`; it stays at `20261229_0073`.
- **Open:** Amazon has no reader set, so it has not been read since 4 Nov 2026 (BACKLOG-342).

## 29 Dec 2026 — Opening the Dashboard no longer freezes the app (`86f3ceff`, deployed)

- **What changed:** see BACKLOG-343. No migration, no index, no PostgreSQL setting, no writes to `cip`.
- **Figures that changed:** only the aged list and the stock in the Channel intelligence workspace. Aged lines 5,721 to 1,753, units 19,343 to 7,236. All 3,968 lines that left are products the customer's latest stock report does not list. Full list, local file: `docs/.tmp/dashboard-speed/aged-list-changes.csv`.
- **Same before and after on `cip`, read only:** 166 tile requests (four starters, dates, filters, product lines, My accounts), 115 requests for the live widgets, saved reports and older chart metrics, cover and attention in 5 access scopes, and every other field of the 19,957 aged-list rows.
- **Times, new version on live data, own API, read only:** normal load 4.9 s, first tile with figures 1.7 s, `/health` at most 0.1 s, memory +3 MB. First load after an API start 8.2 to 9.2 s (11.3 s on a phone screen), `/health` at most 0.9 s, memory +92 MB. With a heavy import one second later 8.0 s, `/health` at most 0.3 s.
- **Old against new on `cip_test`** (118,682 rows, same import one second later, API just started): 30.1 s to 7.5 s, memory +1,774 MB to +35 MB, `/health` 1.1 s to 0.3 s. The old version was not run on live data: one aged call needs about 5.6 GB. The import rewrites 115,339 staging rows and runs the apply pass, writes no new facts, and was rolled back.
- **API tests on `cip_test`:** 611 passed, 3 skipped, 1 failed; that one also fails on `3545d59d` (BACKLOG-343, open d). **Web tests:** all 356 files; two starting-screen tests failed on the dashboard list change, were updated and pass. `tsc` has no errors.
- **Screens** viewed at 1280x800 and 390x844 on live data.
- **Deployed:** web BUILD_ID `O08060QCcZ-teX_HAKj86`; worker, API and web restarted one by one through the supervisor at 14:01 to 14:03 SAST (pid 2996, public address unchanged). No import was running. API and worker on `cip`, public login 200.
- **Live, one load, the first after the restart** (from the API log): each request once, no 5xx, Needs attention 11.0 s, Stock health 5.1 s, tiles 1.2 to 4.2 s each, memory +106 MB, `/health` at most 0.3 s.

## 29 Dec 2026 — CPOR: held cases can load, lines can be voided, settled cases close (`1afedeaf`, deployed)

- **What changed:** see BACKLOG-307. Commits `79ab3389` and `1afedeaf`.
- **Written on `cip`** (Warren's approval, backup `cip_20261229_105729.dump`): migration `20261228_0072`, then the 8 surplus lines on C24770181 and C24770182 voided. Before and after: all 1,051 cases, 9,569 lines and 435 ledger rows the same, except the void columns of those 8 lines. Planned units that count went from 325,502.7626 to 325,466.7626 (36 on C24770182). Sold units, support and result did not change.
- **Job 1714 was not applied.** Rehearsal on `cip_test` with the final code: 274 of the 281 held cases load, 7 stay held; 392 loaded cases go from ended to settled, and 224 of the 274 are settled instead of ended. With and without the status rule all 19,161 lines are identical. Totals equal the file. A second apply changes nothing. One apply takes 25 to 57 s, the longest with tests running beside it.
- **After the apply:** C26760971 (in CIP already, settled) gets its results: 449 sold units and 2 more lines. The Dashboard's "Settlement blocked" goes from 480 to 156 cases.
- **API tests on `cip_test`:** 647 passed (all CPOR, settlement and budget files, roles, import boundary). `test_budget_ledger_rls_db.py` and `test_budget_ledger_ceiling_scope_db.py` change table rules and must run alone; next to other files they deadlock. Six of the nine new rule tests fail on `79ab3389`; the other three guard unchanged behaviour.
- **Web tests:** 318 passed (promotions-funding and CPOR import folders). `tsc` and `eslint` have no errors.
- **Screens** viewed at 1280x800 and 390x844 on a copy of the live data, before and after a real apply; no overflow.
- **Not checked:** the live app in a signed-in browser.
- **Deployed:** web BUILD_ID `iQvWIiwh-3_rX07Xf_j-n`; worker, API and web restarted one by one through the supervisor at 12:19 to 12:22 SAST (pid 2996, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used, for the reason given below.
- **Next (Warren):** reload any open tab, open job 1714 in the Import Center, step Apply, and press "Apply 274 ready case(s) and update 392".

## 28 Dec 2026 — CPOR: shared product names in two clicks, and matches can be undone (`dccc4833`, deployed)

- **What changed:** see BACKLOG-307. No migration, no writes to `cip`.
- **Job 1714, read only:** between the two readings (20:10 and 21:25 SAST) only Warren's own 12 matches were added (audit 446 to 457); no open product names are left. Of the 66 shared names Warren matched as a whole, the evidence would give another version for 0 rows. X1504ZA-I38512BL0W: 236 rows on 90NB1021-M020T0. X1504ZA-I58512BL0W: 210 rows on 90NB1021-M00XV0, one of them without a suggestion.
- **Clicks and times in a browser** (`cip_test`, 20,268 rows, a name with 269 rows): 2 clicks after opening the name. Each save 0.33 to 0.36 s, undo of all 269 rows 0.26 s, refresh 1.8 s. Read-only on `cip`: the list of 243 matches 0.65 s.
- **API tests on `cip_test`:** 589 passed (all CPOR files, roles, import boundary), then 43 in the new file after the last text and count fixes. DSI, shipment, sell-through and steward files run next to each other gave database deadlocks; the failed ones pass alone, except the known `test_plan_customer_similar_name_ambiguous_falls_through_to_provisional`.
- **Web tests:** 53 in the CPOR import folder and 267 in the other import and shared steward folders; one of those, a sell-through test, failed under load and passes alone. `tsc` and `eslint` have no errors.
- **Screens** viewed at 1280x800 and 390x844; no overflow, no console errors.
- **Not checked:** the live app in a signed-in browser.
- **Deployed:** web BUILD_ID `ksacSurAmfQYvDbiI4sF6`; worker, API and web restarted one by one through the supervisor at 21:38 SAST (pid 2996, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used, for the reason given below.
- **Next (Warren):** reload any open tab of job 1714. Wrong matches can be set back under "Matched names".

## 28 Dec 2026 — CPOR cases have the matching actions of the other importers (`e2aeb61d`, deployed)

- **What changed:** see BACKLOG-307 and "Matching actions" in `docs/audits/CPOR_IMPORT_CENTRE_DIFFERENCES_20261211.md`. No migration, no writes to `cip`.
- **Job 1714, read only:** open names, totals and the hash of its rows are the same before the work and after the deploy.
- **Times through the API** (`cip_test`, 20,268 rows): one save 0.3 to 0.4 s; 100 names ignored in 1.5 s and brought back in 2.0 s; refresh 1.7 to 4.3 s. In the server only: 100 new customers 0.65 s, 100 new distributors 0.70 s.
- **API tests on `cip_test`:** all 47 CPOR files with the role and import boundary files, 708 passed. Shipments, sell-through and steward files pass. DSI: one failure, `test_plan_customer_similar_name_ambiguous_falls_through_to_provisional`, which fails the same way on `a6680a1a`.
- **Web tests:** 363 in the import, shipment and shared steward folders. In the full parallel run one sell-through test timed out under load and one file could not be read from the temp folder; both pass alone. `tsc` has no errors.
- **Full round on `cip_test` with the real worker:** ignore, validate again, new job with the same rows, apply. The ignore stayed and every row of the file was accounted for.
- **Screens** viewed at 1280x800 and 390x844 next to DSI and shipments; no overflow on the CPOR screens.
- **Not checked:** the live app in a signed-in browser.
- **Deployed:** web BUILD_ID `LXNQHxsft_KCIOZruCiTT`; worker, API and web restarted one by one through the supervisor (pid 2996, public address unchanged). No import was running. `cip-deploy.ps1` was not used, for the reason given below.
- **Next (Warren):** reload any open tab of job 1714, then go on matching.

## 28 Dec 2026 — CPOR matching no longer waits for a recompute (`ec6e681e`, deployed)

- **What changed:** see BACKLOG-307. Speed only. No migration, no writes to `cip`, job 1714 not changed.
- **Times on job 1714's data:** saving a mapping 0.02 to 0.05 s, a new customer 0.11 s (`cip_test`, server time only). Background refresh with suggestions and totals together: 1.9 to 2.1 s alone, 2.8 to 4.9 s through the API with the screen open. Before: plan 15 to 20 s and summary 36 to 41 s, each for itself; 42 to 62 s in the live worker.
- **Still slow:** the first load after an API restart or after an import changes the history, 19 to 26 s.
- **Same results:** old and new code on `cip`, read only: 23,015 fields, 0 differences. On `cip_test` with job 1714's data in temporary tables, after 10 mappings and a new customer: 20,979 fields, 0 differences against a full recompute by the new and by the old code.
- **Tests:** CPOR, role and import boundary files pass on `cip_test`, 13 of them new. Web: 347 import and shipment tests; two failed in the full parallel run and pass in a smaller one (a sell-through test that times out under load, and a new test since made independent of machine speed). `tsc` and `eslint` have no errors.
- **Screens** viewed at 1280x800 and 390x844 with real answers read from `cip` and saves answered in the browser only; no overflow.
- **Not checked:** the live app in a signed-in browser, and refresh times in the live API process, where the old code ran about 2.5 times slower than in a separate process. The cause of that is not known.
- **Deployed:** web BUILD_ID `GJ4OV4nC9fCofgS-H5v9X`; API, worker and web restarted one by one through the supervisor (pid 2996, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used, for the reason given below.
- **Next (Warren):** reload any open tab of job 1714, then go on matching.

## 27 Dec 2026 — CPOR import: product version chosen per row (`cb50a7f2`, deployed)

- **What changed:** see BACKLOG-307. No migration, no writes to `cip`, job 1714 not changed.
- **Job 1714, read only at 13:00 SAST:** 88 shared names, 2,625 open rows in 695 cases. Before: all Low. Now: High 233 rows (118 cases), Medium 2,190 (582), Low 202 (120). Cases ready: 393 now, 453 after High is applied, 705 if every Medium is confirmed too. 472 of the rows have no matched customer and 63 no matched distributor; they are at most Medium until matched.
- **Tests on `cip_test`:** 508 passed (all CPOR files, roles and import boundary). 15 of the 17 scenario tests failed on the code before this work, including the six cases Warren listed. Web: 288 import tests pass (one sell-through test timed out under load and passes alone); `tsc` and `eslint` clean.
- **Screens** viewed at 1280x800 and 390x844 with real answers read from `cip`; no overflow, no console errors.
- **Not checked:** the live app in a signed-in browser.
- **Deployed:** web BUILD_ID `BU8bnA5OoiGjhMxFjNcZH`; API, worker and web restarted one by one through the supervisor (pid 2996, public address unchanged). No import was running. API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used: it still refuses while `apps/web/tsconfig.listing-recovery-e2e.json` shows as changed.
- **Next (Warren):** match customers and distributors first, then Products: Apply all ready, Review medium, and Map for the low rows.

## 27 Dec 2026 — Planner fixes: price limit, distributor from shipments, reserve per product (`eaf62394`, deployed)

- **What changed:** `docs/specs/PLANNER_INTELLIGENCE.md` section 11 has the rules, worked example A, the coverage table and the price effect. No migration, no writes to `cip`.
- **Reservation on `cip`:** still 0 in every quarter. Every line-up item now has a distributor (before: 1 of 177 for 2026Q2). Still missing: all customer and distributor terms, and SKU assumptions for 85 of 101 products in 2026Q2.
- **Round trip on `cip_test`** (rolled back): 2 products without an assumption gave no reservation; one row filled in gave USD 4,101.30 (1 of 2 items); both gave USD 5,741.82 (2 of 2).
- **API tests on `cip_test`:** the usual suite has 1,258 passed and the same 5 listing discovery failures as before. A second run of 16 files that use this code passes, after `test_cpor_quantity_export_review.py` was brought up to date: phase 2 (`49986dcc`) had broken three of its tests and the suite list did not include it.
- **Not tested:** the other API test files. A wider run was stopped: `test_product_line_rls_parity_n0065_db.py` locks whole tables for over 15 minutes and must run alone. This work does not touch row security.
- **Web tests:** 346 of 348 files passed in the full run. The other two timed out under load and pass alone. `tsc` is clean.
- **Screens** viewed at 1280x800 and 390x844 against read-only `cip` data. At 390 px both drawers start at 0 and are 390 wide.
- **Deployed:** web BUILD_ID `bviR_5A_jFMbd-HFEyBxX`; API, worker and web restarted one by one through the supervisor from 01:46 SAST (supervisor pid 2996 and public address unchanged). All six components healthy, API and worker on `cip`, public login 200. No import was running. `cip-deploy.ps1` was not used, for the reason given below.
- **Not checked:** the live app in a signed-in browser.
- **Next (Warren):** save terms and margins on Terms & assumptions, then fill in and upload the Costs page file for the quarter. BACKLOG-342 (misread Amazon prices) needs a decision.

## 26 Dec 2026 — Planner phases 1 and 2 built and deployed (`65c6601f`)

- **Phase 1** `2f034643`, **Phase 2** `49986dcc` and the banner fix `65c6601f` are on `feat/cpor-import-centre-20261211`. No migration, no writes to `cip`. Choices, worked examples, backtest and the hand calculation: `docs/specs/PLANNER_INTELLIGENCE.md` section 10.
- **API tests on `cip_test`:** 1,282 passed, 5 failed; the same 5 (listing discovery) failed before this work.
- **Web tests:** all 347 files pass; `tsc` is clean.
- **Screens** viewed at 1280x800 and 390x844 against read-only `cip` data, with empty, partial and failed states. Fixed: a banner on every promotions page still asked for company-wide reservation margins. Left: BACKLOG-341.
- **Deployed:** web BUILD_ID `I0qdeM2c4dYMn62eeo481`; API, worker and web restarted through the supervisor at 17:18 SAST (supervisor pid 2996 and public address unchanged). At 17:21 all six components were healthy, API and worker on `cip`, public login 200. `cip-deploy.ps1` was not used: it refuses while `apps/web/tsconfig.listing-recovery-e2e.json` shows as changed (line endings only).
- **Not checked:** the live app in a signed-in browser.
- **Next (Warren):** confirm terms and target cover on Terms & assumptions, and the five promotion types.
- **Import jobs:** none was running at the restart. The 66 `pending` jobs never started; the newest change was 1702 on 22 Dec.
- **Reservation on `cip`:** 0 of 177 items for 2026Q2. No customer or distributor terms are saved, 139 items have no SKU assumption, and only 1 item's line-up lines name a distributor. Saving terms alone will not fill it.

## 26 Dec 2026 — Historical CPOR apply corrected, job 1714 ready for Warren (`d106f039`, pushed and deployed)

- **What changed:** see BACKLOG-307. Apply now gives one correct case per code, keeps a person's decisions, saves the old values and gives the same result twice. The summary, the apply and the screens give plain reasons for held cases and for cases to check. No migration.
- **Rehearsal on `cip_test` (rolled back), as matched today:** 1,335 cases; 393 load (131 new, 60 changed, 202 with only the file record added) and 942 are held. Units, support and result totals equal the file exactly. The second run changed nothing. The same checks run read-only on `cip` hold the same 942. With a stand-in for every name not matched yet: 1,057 load and 278 are held; totals equal the file and the second run changed nothing.
- **What changes on `cip` when applied today:** 40 existing cases change status (35 settled to ended, 4 ended to settled, C24C10329 ended to draft). No case changes dates or rate.
- **Tests:** 35 new API tests; 32 of the first 34 fail on the old code and the other two guard unchanged behaviour. 651 related API tests, 328 web tests and `tsc` pass.
- **Matching to get right:** 17 stored lines have the distributor Dgstore (id 17), and job 1714 still has "DG store" unmatched. Map it to Dgstore: any other distributor adds a second copy of those lines. For the same reason FA608PM-91610G0W in C26759823 belongs to product 4959, as on stored line 2931. A stored line that no file row matches is named in the case's notes after Apply.
- **Deployed:** web BUILD_ID `YdXnaAofjFSD6UXCEUf3t`; API, worker and web restarted one by one through the supervisor at 12:59 SAST on 26 Dec (supervisor pid 2996 kept, public address unchanged). At 13:01 all components were healthy, the API and worker reported `cip`, and the public login page answered 200.
- **Not checked:** the new notes and "Not in file" in a signed-in browser; tests only.
- **Not done:** no fresh backup of `cip` (the EIF guard refused the command; it was not retried). Take one before applying.
- **Next (Warren):** back up, finish matching names on job 1714, then Apply. Do not validate again first; it is not needed.

## 25 Dec 2026 — Listings match and link by themselves (`e7d875e8`, pushed and deployed)

- **One rule** (`web_discovery/matching.py`) for discovery, unlinked listings and Apply: barcode, then full model, then the customer's confirmed, currently valid article code. Proposed, expired, shared or conflicting codes, and a page whose barcode or model disagrees with the code, go to the existing review queue.
- **Runs** (`match_run.py`, `match_schedule.py`): start once after a site is confirmed, a listing is added without a product or an article code is confirmed, and in the daily run. Short steps on the worker; a paused or interrupted run continues by itself. Likely own-product pages are opened first and checked against all stocked products. Links carry their evidence and can be undone; rejected links are never remade.
- **Screens:** Discover & link shows the matching runs; a rerun picks its site from a list; "Discover for all" skips and names customers with a confirmed site; a queued run says what it waits for.
- **Dry runs (no writes):** stored URLs, all 8 reporting customers: 31 links (all Amazon, by article code), 60 to review (Takealot 22, Evetech 18, Amazon 20). Hifi live: 87 pages, 18 of 41 stocked products by barcode; the other 23 were not found in its sitemap.
- **What is live now:** "Scheduled discovery" is off and was not changed. Until Warren switches it on, only a new site confirmation, unlinked listing or article code starts matching. The five sites confirmed earlier and the Amazon, Takealot and Evetech listings wait for the daily run. BACKLOG-279.
- **Tests:** 33 new matching tests; listing, discovery, CST and Celery suites on `cip_test`; 143 web tests; `tsc` clean. 12 older tests still fail: 9 also fail on the untouched code, 3 fail because this machine's `.env` turns live fetch on. No migration, no writes to `cip` by the session.
- **Deployed:** web BUILD_ID `VP58KoTiN04_XJoiWW_fU`; full supervisor restart at 23:05 SAST (pid 2996); all six components healthy, `status.json` and `/health/ready` say `cip`. The old stack had stopped by itself at about 22:49 (BACKLOG-339).
- **Not checked:** the new screens in a signed-in browser, and a real automatic link on `cip`.

## 25 Dec 2026 — Brief opens without gaps; public redirects without port 3000 (`f5a80bee`, `5a9e658b`, pushed and deployed)

- **Brief (`f5a80bee`):** with no saved layout, a dashboard opens in the Tidy up arrangement, and "Reset to job default" gives the same. KPIs form even rows of up to four; line and area charts, bars with rankings, and other charts keep to their own rows. Saved layouts and widget `layout_json` are not touched. BACKLOG-338 done.
- **Redirects (`5a9e658b`):** the internal port is cleared before the Host header is applied; a port in the Host header is kept. BACKLOG-266 has the follow-up.
- **Tests:** 175 overview and middleware tests passed; `tsc` clean. No migration, no API change, no writes to `cip`.
- **Deployed:** web BUILD_ID `g3yjWBFZ3iJL8vY6yQM1o`; only the web was restarted (21:07 SAST, pid 56204). All six components healthy, API and worker on `cip`. On the public link `/` and `/dashboard` redirect to `/brief`, and `/shipping` to `/supply/shipments`, with no port; before the restart the first two went to `:3000/brief`.
- **Not checked:** the new arrangement was not looked at in a signed-in browser; it is proved by tests only.

## 24 Dec 2026 — Discover uses every approved name (`95a33f72`, pushed and deployed)

- **What changed:** name search, Preview match and Apply match share one ranked list of the customer's approved names, including each name as written. Alias matches go to review, never auto-accept. The open customer on Discover & link shows the names searched. Related names pairs 11 Hifi and 1910 Hi-Fi Corporation. Import matching keys unchanged. No migration, no writes to `cip`. BACKLOG-312 and 314 done, 313 narrowed.
- **Live dry run (read only, 1910 simulated as merged into 11):** `hificorp.co.za` came out as review on the approved name "HiFi Corp", found by the app's own search. `hifi.com` stayed rejected; other hi-fi shops were dropped. No search engine refused a request; three quoted name searches returned nothing.
- **Tests:** API 316 passed on `cip_test`; customer panel 15 passed; `tsc` clean.
- **Deployed:** web BUILD_ID `a7IP5GxqT_wyqW__soQXc`; full supervisor restart from a clean PowerShell process at 16:26 SAST (supervisor pid 54916). `status.json` and `/health/ready` say `cip` for the API and worker; all six components healthy.
- **Next (Warren):** preview and merge 11 / 1910 on Related names, then run Discover for Hifi. Previews made before this deploy have no names list, so the panel asks for a new run. Claude reviews `95a33f72` once.

## 24 Dec 2026 — live stack back on `cip` and pinned to it (supersedes the 23 Dec supervisor and process ids below)

- **Incident:** from the 23 Dec 20:24 supervisor restart until 24 Dec 14:34 SAST the live API and worker ran on `cip_test`, not `cip`. The supervisor was started from a shell whose variables pointed at `cip_test`, and those override `apps/api/.env`. The stack restarted at 23 Dec 20:44 (below) was therefore on `cip_test`. The worker's 14:30 poll on 24 Dec still listed `wd-*` tenants: 0 polled, 28 failed.
- **Restored:** full restart from a clean PowerShell process at 14:34. No `DATABASE_URL*` was set at User or Machine scope. Read-only on `cip`: `warren_eliason@asus.com` exists and is active; customer code `CSTASYNC-LIVE` does not exist.
- **Fix `d2f24ecf`** (pushed): the supervisor drops inherited `DATABASE_URL*`, `REDIS_URL`, `CELERY_*`, `LOCAL_STORAGE_PATH` and `CIP_*` at start, so settings for the live stack belong in `apps/api/.env`. `status.json` `database` shows expected, API and worker. A mismatch is unhealthy and closes the public tunnel; it is not restarted automatically. `cip-deploy` fails on a mismatch or an unknown database. Tests: 19 new, 51 deploy and 18 worker heartbeat, all passed. No independent VERIFY was run on this commit.
- **Proof after the 15:18 restart on `d2f24ecf`:** at 15:21 `/health/ready` and `status.json` expected, API and worker all said `cip`, and all six components were healthy (read independently by Claude, reported by Warren). The 15:30 worker poll fetched listings, with 0 `wd-*` lines in the worker log since the restart; `/health/ready` still said `cip`.
- **Open:** BACKLOG-337 (EIF guard denied a read-only status check). No migration was run and the web was not rebuilt.

**Last updated:** 2026-12-23 (local stack restarted again at 20:44 after lockout report).
**Branch:** `feat/cpor-import-centre-20261211`. Confirm HEAD with `git rev-parse`. Latest reviewed implementation is `0afc9a3c` (`listing-capture: ship reviewed Unit 2/3 discovery, activation, and changed-page recovery`), tracking `origin/feat/cpor-import-centre-20261211`. Not promoted to `main`.
**Database:** live `cip` at alembic `20261228_0072` (since 29 Dec 2026). This deploy session made no steward writes. Existing listing-capture poll (`CIP_LISTING_CAPTURE_SCHEDULE=1`, `CIP_LISTING_LIVE_FETCH=1`) continued to write observations. Isolated tests used `cip_test`. Historical `wd-*` residue and proof tenant `iso019-77d2c6c1` remain on `cip_test`.
**Dev topology:** Windows local. Supervisor pid 31244 healthy after 23 Dec 20:44 restart: web `:3000` pid 44324 (`next start`, BUILD_ID `K7wP9KbBuzZaOnu5lQeFO`), API `:8001` listen pid 43452, worker wrapper pid 36396, Redis `:6379`, tunnel pid 29528. Postgres `:5432` was left running. No Docker. Discovery schedule remains off.

## Live Discover and registry (23 Dec, rebuilt `0afc9a3c`)

Discover & link `/listing-capture?tab=discovery` after rebuild. Restricted sites were not probed. Search more and Set up reader were not clicked.

| Site | Discover row | Evidence |
|---|---|---|
| Hifi | No site yet / Confirm a site | No own site. |
| Incredible Connection | Configured / None. Search more product pages | Listings 219 and 220 Active. 219 obs 23 Dec 01:00 SAST R 2,299 in stock Incredible Connection; live page R 2,299 Add to Cart. 220 last obs 21 Dec R 12,999 in stock; live sale R 12,999 Add to Cart. Product 3948 is `recent` (7-day interval). |
| Takealot | Configured / A product page is missing. Search more product pages | 42 stored `dead_link` rows, oldest status 3 Nov. Listing 55 live URL is Takealot 404. Listing 52 Active: obs 23 Dec 01:02 SAST R 1,599 in stock, seller not named; live page R 1,599 Add to Cart. Listing 53 Active: last obs 21 Dec R 19,999 in stock; live page now R 17,899 and Supplier out of stock. Product 9470 is `recent`. |
| Evetech | Configured / A product page is missing. Search more product pages | 2 stored `dead_link` rows from 22 Dec 12:00 SAST. Listing 120 live URL is Evetech HTTP 404. Listing 76 Active R 13,999 in stock Evetech; live page R 13,999 In Stock With Evetech. Listing 77 Out of stock R 9,999; live page Sold out R 9,999. Products 10726 and 9952 are `recent`; last obs 22 Dec 13:30 SAST. |
| Game | This site asks for a human check. CIP will not complete a human check. | Unchanged restriction. CIP did not complete it. |
| Makro | robots.txt blocks this path. CIP will not fetch it. | Unchanged restriction. |
| Computer Mania | Site blocks automated checks. Wait until the pause ends. | Unchanged restriction. CIP did not fetch the site. |
| Amazon | Listings are not linked to products. | 51 URLs, 0 linked, 0 open review. Live matching was not run. |

Registry header after the 01:31 SAST poll: 220 monitored listings, 223958 observations, 96 active, 124 out of stock or dead, 91 unlinked. Settings shows Scheduled discovery off; debounce and confirm wait unset. Stock-scope monitoring is on (180 / 7 / 14).

## What is working

- Reviewed Unit 2/3 is on the feature branch and on the rebuilt local web/API/worker.
- Takealot and Incredible remain configured. Active-tier listings 52 and 219 were polled after restart and still match the live pages.
- Discover now surfaces stored dead listings as “A product page is missing” without exposing listing IDs. The sampled dead Takealot and Evetech URLs are live 404s.
- Game, Makro, Computer Mania, and Amazon keep their stored unread reasons. Discovery schedule stayed off.

## In progress / not proven

- Listing 53 live price and stock have moved since the 21 Dec observation. The next automatic check waits on the 7-day `recent` interval unless Fetch now is used.
- Amazon remains 51 unlinked / 0 review. Live Amazon matching was not run.
- Search more was not run against the missing Takealot/Evetech pages.
- Full web suite still has unrelated Dashboard / Settings / CST failures. Listings tests in that suite passed earlier.
- Opus VERIFY is unavailable until 23 Dec 15:00 SAST. BACKLOG-336 remains. Promotion to `main` stays gated.
- Isolated proof processes on `:8765` / `:8011` may still be running; they are not the live stack.

## Next

1. After 23 Dec 15:00 SAST, run Opus VERIFY on the VERIFY-debt units in BACKLOG-336.
2. Keep scheduled discovery off until BACKLOG-279 is authorized.
3. Keep `main` promotion separate until VERIFY-debt is cleared and Warren says promote.
4. Amazon linking and Search more for missing pages remain separate operator actions.

## Blockers requiring Warren

- No migration is pending.
- Do not promote to `main` until VERIFY-debt is cleared and Warren says promote.
- Game human check and Makro `/blocked` stay unread. CIP will not complete a bot check or fetch a robots-disallowed path.
- Discovery schedule activation remains a separate authority (BACKLOG-279).

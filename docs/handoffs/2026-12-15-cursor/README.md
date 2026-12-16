# Cursor work queue · 15 December 2026

Use Cursor Desktop locally with Grok 4.7. Each file stands alone. Open a fresh chat per task and paste its full contents or use this instruction with the relevant file attached.

> Read the attached assignment in full, follow its discovery requirements first, publish the path map in chat, then complete only its authorized scope. Return the review handoff and leave changes uncommitted.

Start with [02-catalogue-gaps.md](02-catalogue-gaps.md). 01 is implemented locally and left uncommitted for Codex review. Do not redo 01 unless that review sends it back. Prioritize 02 before acting on the scan counts. Run 03 independently only with an isolated checkout at the same verified revision, otherwise run sequentially. Keep 04 after 01, 05 and 06 after 02. Task 07 is read-only. Do not combine all seven in one run. Keep one editor per shared checkout. Bring each handoff and diff back to Codex before release.

- [01 · Shipment validation and background tasks](01-shipment-progress.md)
- [02 · Catalogue Gaps truth, scope and safe resolution](02-catalogue-gaps.md)
- [03 · Monitored Listings discovery](03-listing-discovery.md)
- [04 · Shipment mapping, worksheet identity and autosave](04-shipment-mapping.md)
- [05 · Product Master repeat uploads and catalogue relinking](05-product-master.md)
- [06 · Sell-through bulk confirmation and table consistency](06-sell-through.md)
- [07 · Channels, Regions and customer assignments](07-channels-regions.md)

## Operator checks after a reviewed build is live

1. Reopen 1718 from Imports and from the background task. Verify the same stage and correct next action. Do not reupload it to test the indicator.
2. Check 1715 in Gaps. Product 7653 should remain matched. The disagreement should be inspectable without prompting a second mapping. Inspect the missing barcode and three-job example separately. Check selected scope and line counts in preview only.
3. Discover one previously unmapped customer. Check whether a search was actually attempted and whether results explain provider failures. Review the proposed website before accepting.
4. Test worksheet labels and autosave with a disposable workbook. Reopen and verify mappings and shipment map fields.
5. Use isolated catalogue fixtures for repeat uploads. Verify IDs, attributes, relationships and unchanged counts.
6. Preview two different CST suggestions and an ambiguous row. Verify the two distinct targets and exclusion reason before any confirmation.
7. Review the channel design before deciding default or bulk edit policy.

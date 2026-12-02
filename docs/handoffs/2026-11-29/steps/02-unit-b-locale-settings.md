# Unit B — locale settings

- **Status:** Implemented on `feat/settings-locale-20261129`. Not deployed. Live checkout not edited.
- **Branch:** `feat/settings-locale-20261129` from `bc8e8103`
- **Worktree:** `.worktrees/settings-locale-20261129`

## Live profile before the edit

Read only, 29 Nov 2026. One file, `default.json`, last written 2026-11-24. `currency_code`, `reporting_timezone` and `formatting_locale` were absent. `vat_rate_pct` was 0.15. Nothing was written back. The visual gate showed VAT rate 0.15 and empty currency and time zone.

## What landed

- Currency, monitored currencies, reporting time zone and monitored time zones are searchable lists. Currencies and time zones come from `Intl.supportedValuesOf`. VAT country and the number-country list come from `GET /api/v1/reference/countries` (the same ISO list the API already checks). A saved code that is not in the list stays visible so a later edit does not drop it.
- One primary currency and one reporting time zone. Extra currencies and time zones are stored on the same tenant profile JSON (`monitored_currency_codes`, `monitored_timezones`). No migration. No pricing, FX or "today" reader uses the extra lists yet.
- Number formatting is a language dropdown plus a country dropdown. Together they are one locale tag. Choosing a country can suggest time zones into the form only. It does not save, and it does not set the currency. Intl has no region-to-currency map.
- Amount symbols and grouping use `Intl.NumberFormat` with the tenant locale and the currency of the figure (`currencyDisplay: 'narrowSymbol'`). There is no stand-in locale and no fixed R or $ map. The shell remounts the page slot when that locale or the primary currency arrives, because the Next.js layout router serves a cached page element.
- Logout clears the in-memory format and the cached tenant profile. The shell query key includes the signed-in tenant id. A locale Intl cannot format is dropped. The server rejects a tag such as `en-12`. A tag with a script (`sr-Latn-RS`) keeps its region.

## Coupling

No sentence tells the operator to set currency together with the time zone. The notice lists each missing setting on its own: "Currency is not set. Profit reservation margins are not set. Reporting timezone is not set." The reporting time zone sets today and upload days. The daily FX quote uses UTC for its date and the primary currency as the quote currency. They do not depend on each other. Nothing was removed.

## What cannot be Intl currency display

- No formatting locale: Intl requires a locale. Amounts use an ungrouped dot decimal and, when a currency is set, the ISO code. No en-ZA or en-US stand-in.
- No currency: the number is shown with no symbol.
- Chart axis numbers keep a decimal point (en-US grouping with spaces). A decimal comma breaks that grammar.
- Chart compact magnitudes and on-the-water compact suffixes stay a magnitude grammar (`1.2 M`, `9.22M`). Intl compact for the same amount is a different string.
- An FX rate uses two decimal places because it is a ratio.
- `formatUsdMoney` passes currency code USD because the figure is a USD amount. The glyph still comes from Intl.
- Chart series kinds `zar` and `usd` name which currency the series is in.
- An empty SKU cost currency still opens as USD. That field is the row's cost currency, not the tenant primary.
- English display names, the `en` locale for GMT offset labels, and `en-${country}` only as the way `Intl.Locale` is asked for time zones.
- UTC is added when Intl omits it. The monitored-list cap is 40. The server cannot ask Intl whether a tag formats; it checks the tag shape, and the client drops a tag Intl rejects.
- A settlement ledger figure keeps every stored decimal. Currency style would round it.
- Month names in the on-the-water date helper, and the pasted-figure parser that still recognises R and US$, are not display formats.

## Review

Codex `exec` read-only. Failures that were fixed: the profile model dropped the new fields; a half-chosen locale cleared the other half; the shell subscription did not refresh the page; the country scan offered codes the API rejects; a saved zone missing from Intl could be dropped; a bad tag could throw; logout kept the previous tenant's format; a script in a locale tag was read as the country. The last of those is covered by `LocaleSettingsFields.test.tsx` and was not sent through Codex again.

Accepted and left: chart axis numbers, on-the-water compact suffixes, and the settlement ledger's full decimals.

## Gates

- Tenant profile pytest: 14 passed.
- Vitest after the last edit: money format 4, locale fields 2, settings page 7. Earlier focused runs of the money call sites (planner, settlement, on the water, charts, supply, planning, stock health, dashboard table) passed before the shell remount; those call sites were not edited after that.
- `tsc --noEmit`: exit 0. Production build of the worktree: exit 0.
- Playwright on `http://127.0.0.1:3011` at 1280x800, signed in, dark and light. Settings: currency and time zone empty, VAT rate 0.15, currency list opened at 159 options starting AED. Promotion planner loaded. The notice names each missing setting and links to Settings. Save was not clicked.

/**
 * Currency, time zone, country and locale lists for Settings.
 * Codes come from Intl. Names come from Intl.DisplayNames in English, the language of this page.
 */

export type CurrencyOption = { code: string; name: string; label: string };
export type TimezoneOption = { name: string; region: string; offset: string; label: string };
export type CountryOption = { code: string; name: string; label: string };
export type LanguageOption = { code: string; name: string; label: string };

/**
 * CLDR region codes that DisplayNames will name and that are not ISO 3166-1 countries.
 * Kept so a VAT row cannot store the European Union or an unknown region as a country.
 */
const NON_COUNTRY_REGIONS = new Set(['EU', 'EZ', 'UN', 'QO', 'XA', 'XB', 'ZZ']);

let currencyCache: CurrencyOption[] | null = null;
let timezoneCache: TimezoneOption[] | null = null;
let countryCache: CountryOption[] | null = null;
let languageCache: LanguageOption[] | null = null;
let currencyCodeCache: readonly string[] | null = null;

function englishNames(type: 'currency' | 'region' | 'language'): Intl.DisplayNames {
  return new Intl.DisplayNames(['en'], { type });
}

export function currencyOptions(): CurrencyOption[] {
  if (currencyCache) return currencyCache;
  const names = englishNames('currency');
  currencyCache = Intl.supportedValuesOf('currency')
    .map((code) => {
      const name = names.of(code) ?? code;
      return { code, name, label: `${code} — ${name}` };
    })
    .sort((a, b) => a.label.localeCompare(b.label, 'en'));
  return currencyCache;
}

export function currencyCodes(): readonly string[] {
  if (!currencyCodeCache) currencyCodeCache = currencyOptions().map((row) => row.code);
  return currencyCodeCache;
}

export function timezoneOptions(): TimezoneOption[] {
  if (timezoneCache) return timezoneCache;
  const now = new Date();
  timezoneCache = Intl.supportedValuesOf('timeZone')
    .map((name) => {
      const region = name.includes('/') ? name.slice(0, name.indexOf('/')) : name;
      let offset = '';
      try {
        const parts = new Intl.DateTimeFormat('en', {
          timeZone: name,
          timeZoneName: 'shortOffset',
          hour: '2-digit',
        }).formatToParts(now);
        offset = parts.find((part) => part.type === 'timeZoneName')?.value ?? '';
      } catch {
        offset = '';
      }
      return { name, region, offset, label: offset ? `${name} (${offset})` : name };
    })
    .sort((a, b) => a.label.localeCompare(b.label, 'en'));
  if (!timezoneCache.some((row) => row.name === 'UTC')) {
    timezoneCache.push({ name: 'UTC', region: 'Etc', offset: 'GMT', label: 'UTC (GMT)' });
    timezoneCache.sort((a, b) => a.label.localeCompare(b.label, 'en'));
  }
  return timezoneCache;
}

function regionEntries(): Array<{ code: string; name: string }> {
  const names = englishNames('region');
  const out: Array<{ code: string; name: string }> = [];
  for (let i = 65; i < 91; i += 1) {
    for (let j = 65; j < 91; j += 1) {
      const code = String.fromCharCode(i) + String.fromCharCode(j);
      if (NON_COUNTRY_REGIONS.has(code)) continue;
      const name = names.of(code);
      if (name && name !== code) out.push({ code, name });
    }
  }
  return out;
}

export function countryOptions(): CountryOption[] {
  if (countryCache) return countryCache;
  countryCache = regionEntries()
    .map((row) => ({ ...row, label: `${row.code} — ${row.name}` }))
    .sort((a, b) => a.label.localeCompare(b.label, 'en'));
  return countryCache;
}

export function languageOptions(): LanguageOption[] {
  if (languageCache) return languageCache;
  const names = englishNames('language');
  const out: LanguageOption[] = [];
  for (let i = 97; i < 123; i += 1) {
    for (let j = 97; j < 123; j += 1) {
      const code = String.fromCharCode(i) + String.fromCharCode(j);
      const name = names.of(code);
      if (!name || name.toLowerCase() === code) continue;
      out.push({ code, name, label: `${code} — ${name}` });
    }
  }
  languageCache = out.sort((a, b) => a.label.localeCompare(b.label, 'en'));
  return languageCache;
}

export function localeTagSupported(tag: string): boolean {
  try {
    return Intl.NumberFormat.supportedLocalesOf([tag]).length > 0;
  } catch {
    return false;
  }
}

/** Language and region. A script in the middle (sr-Latn-RS) is not the country. */
export function localeParts(tag: string): { language: string; region: string } {
  const trimmed = tag.trim();
  if (!trimmed) return { language: '', region: '' };
  try {
    const parsed = new Intl.Locale(trimmed);
    return {
      language: parsed.language || '',
      region: (parsed.region || '').toUpperCase(),
    };
  } catch {
    return { language: '', region: '' };
  }
}

/**
 * Time zones for a country. `en-${country}` is only how Intl.Locale is asked;
 * getTimeZones answers for the region. A country does not imply a currency.
 */
export function timezonesForCountry(country: string): string[] {
  const code = country.trim().toUpperCase();
  if (!/^[A-Z]{2}$/.test(code)) return [];
  try {
    const locale = new Intl.Locale(`en-${code}`) as Intl.Locale & { getTimeZones?: () => string[] };
    const zones = locale.getTimeZones?.() ?? [];
    const known = new Set(Intl.supportedValuesOf('timeZone'));
    return zones.filter((zone) => known.has(zone));
  } catch {
    return [];
  }
}

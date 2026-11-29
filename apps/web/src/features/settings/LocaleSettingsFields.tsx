'use client';

import Autocomplete from '@mui/material/Autocomplete';
import Button from '@mui/material/Button';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';
import { useEffect, useMemo, useState } from 'react';

import {
  currencyOptions,
  languageOptions,
  localeTagSupported,
  localeParts,
  timezonesForCountry,
  timezoneOptions,
  type CountryOption,
  type CurrencyOption,
  type LanguageOption,
  type TimezoneOption,
} from '@/features/settings/localeCatalog';

export type VatCountryRow = { country: string; rate: string };

type Props = {
  disabled: boolean;
  currencyCode: string;
  onCurrencyCode: (value: string) => void;
  monitoredCurrencies: string[];
  onMonitoredCurrencies: (value: string[]) => void;
  reportingTimezone: string;
  onReportingTimezone: (value: string) => void;
  monitoredTimezones: string[];
  onMonitoredTimezones: (value: string[]) => void;
  formattingLocale: string;
  onFormattingLocale: (value: string) => void;
  isoCountries: CountryOption[];
  isoCountriesStatus: 'loading' | 'ready' | 'error';
  vatRows: VatCountryRow[];
  onVatRows: (rows: VatCountryRow[]) => void;
};

function findCurrency(code: string, options: CurrencyOption[]): CurrencyOption | null {
  return options.find((row) => row.code === code) ?? null;
}

function findZone(name: string, options: TimezoneOption[]): TimezoneOption | null {
  return options.find((row) => row.name === name) ?? null;
}

function findLanguage(code: string, options: LanguageOption[]): LanguageOption | null {
  return options.find((row) => row.code === code) ?? null;
}

function findCountry(code: string, options: CountryOption[]): CountryOption | null {
  return options.find((row) => row.code === code) ?? null;
}

function withSavedCountries(options: CountryOption[], saved: string[]): CountryOption[] {
  const known = new Set(options.map((row) => row.code));
  const extra = saved
    .map((code) => code.trim().toUpperCase())
    .filter((code) => code && !known.has(code))
    .map((code) => ({ code, name: code, label: `${code} — saved` }));
  return extra.length ? [...extra, ...options] : options;
}

function withSavedCurrencies(options: CurrencyOption[], saved: string[]): CurrencyOption[] {
  const known = new Set(options.map((row) => row.code));
  const extra = saved
    .map((code) => code.trim().toUpperCase())
    .filter((code) => code && !known.has(code))
    .map((code) => ({ code, name: code, label: `${code} — saved` }));
  return extra.length ? [...extra, ...options] : options;
}

function withSavedZones(options: TimezoneOption[], saved: string[]): TimezoneOption[] {
  const known = new Set(options.map((row) => row.name));
  const extra = saved
    .map((name) => name.trim())
    .filter((name) => name && !known.has(name))
    .map((name) => ({ name, region: 'Saved', offset: '', label: `${name} (saved)` }));
  return extra.length ? [...extra, ...options] : options;
}

export function LocaleSettingsFields({
  disabled,
  currencyCode,
  onCurrencyCode,
  monitoredCurrencies,
  onMonitoredCurrencies,
  reportingTimezone,
  onReportingTimezone,
  monitoredTimezones,
  onMonitoredTimezones,
  formattingLocale,
  onFormattingLocale,
  isoCountries,
  isoCountriesStatus,
  vatRows,
  onVatRows,
}: Props) {
  const currencyChoices = useMemo(
    () => withSavedCurrencies(currencyOptions(), [currencyCode, ...monitoredCurrencies]),
    [currencyCode, monitoredCurrencies],
  );
  const zoneChoices = useMemo(
    () => withSavedZones(timezoneOptions(), [reportingTimezone, ...monitoredTimezones]),
    [reportingTimezone, monitoredTimezones],
  );
  const countryChoices = useMemo(
    () => withSavedCountries(isoCountries, [localeParts(formattingLocale).region, ...vatRows.map((row) => row.country)]),
    [isoCountries, formattingLocale, vatRows],
  );
  const languages = useMemo(() => languageOptions(), []);
  const [suggestion, setSuggestion] = useState<string[]>([]);
  const [language, setLanguage] = useState('');
  const [region, setRegion] = useState('');
  useEffect(() => {
    if (!formattingLocale) return;
    const parts = localeParts(formattingLocale);
    setLanguage(parts.language);
    setRegion(parts.region);
  }, [formattingLocale]);
  const localeReady = Boolean(language && region);
  const localeTag = localeReady ? `${language}-${region}` : '';
  const localeOk = !localeReady || localeTagSupported(localeTag);
  const countryHelp =
    isoCountriesStatus === 'loading'
      ? 'Country list is still loading.'
      : isoCountriesStatus === 'error'
        ? 'The country list did not load. Refresh before choosing a country.'
        : 'Not set means amounts have no tenant symbol or grouping. This does not change the currency.';

  const publishLocale = (nextLanguage: string, nextRegion: string) => {
    setLanguage(nextLanguage);
    setRegion(nextRegion);
    const tag = nextLanguage && nextRegion ? `${nextLanguage}-${nextRegion}` : '';
    if (tag && localeTagSupported(tag)) onFormattingLocale(tag);
    else onFormattingLocale('');
  };

  const updateRow = (index: number, patch: Partial<VatCountryRow>) => {
    onVatRows(vatRows.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  };

  return (
    <Stack spacing={2} data-testid="tenant-profile-locale">
      <Autocomplete
        options={currencyChoices}
        value={findCurrency(currencyCode, currencyChoices)}
        onChange={(_, option) => onCurrencyCode(option?.code ?? '')}
        disabled={disabled}
        getOptionLabel={(option) => option.label}
        isOptionEqualToValue={(option, value) => option.code === value.code}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Currency"
            placeholder="Not set"
            helperText="Primary currency for cases, settlement and the daily FX quote. Not set means those show as not configured."
            inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-currency-code' }}
          />
        )}
      />
      <Autocomplete
        multiple
        options={currencyChoices}
        value={monitoredCurrencies.map((code) => findCurrency(code, currencyChoices)).filter((row): row is CurrencyOption => row != null)}
        onChange={(_, option) => onMonitoredCurrencies(option.map((row) => row.code))}
        disabled={disabled}
        getOptionLabel={(option) => option.label}
        isOptionEqualToValue={(option, value) => option.code === value.code}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Also monitored currencies"
            placeholder="None"
            helperText="Other currencies to keep on the profile. Readers that price a case still use the primary currency."
            inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-monitored-currencies' }}
          />
        )}
      />
      <Autocomplete
        options={zoneChoices}
        groupBy={(option) => option.region}
        value={findZone(reportingTimezone, zoneChoices)}
        onChange={(_, option) => onReportingTimezone(option?.name ?? '')}
        disabled={disabled}
        getOptionLabel={(option) => option.label}
        isOptionEqualToValue={(option, value) => option.name === value.name}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Reporting time zone"
            placeholder="Not set"
            helperText="IANA time zone for today and upload days. Not set means date-based views show as not configured."
            inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-reporting-timezone' }}
          />
        )}
      />
      <Autocomplete
        multiple
        options={zoneChoices}
        groupBy={(option) => option.region}
        value={monitoredTimezones.map((name) => findZone(name, zoneChoices)).filter((row): row is TimezoneOption => row != null)}
        onChange={(_, option) => onMonitoredTimezones(option.map((row) => row.name))}
        disabled={disabled}
        getOptionLabel={(option) => option.label}
        isOptionEqualToValue={(option, value) => option.name === value.name}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Also monitored time zones"
            placeholder="None"
            helperText="Other time zones to keep on the profile. Today and upload days still use the reporting time zone."
            inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-monitored-timezones' }}
          />
        )}
      />
      <Autocomplete
        options={languages}
        value={findLanguage(language, languages)}
        onChange={(_, option) => publishLocale(option?.code ?? '', region)}
        disabled={disabled}
        getOptionLabel={(option) => option.label}
        isOptionEqualToValue={(option, value) => option.code === value.code}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Number language"
            placeholder="Not set"
            helperText="With the country beside it, this is the locale Intl uses for amount grouping and currency symbols."
            inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-formatting-locale' }}
          />
        )}
      />
      <Autocomplete
        options={countryChoices}
        value={findCountry(region, countryChoices)}
        onChange={(_, option) => publishLocale(language, option?.code ?? '')}
        disabled={disabled}
        getOptionLabel={(option) => option.label}
        isOptionEqualToValue={(option, value) => option.code === value.code}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Number country"
            placeholder="Not set"
            helperText={
              isoCountriesStatus !== 'ready'
                ? countryHelp
                : localeOk
                  ? 'Not set means amounts have no tenant symbol or grouping. This does not change the currency.'
                  : `${localeTag} is not a locale Intl can format.`
            }
            inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-formatting-region' }}
          />
        )}
      />
      <Stack spacing={1} data-testid="tenant-profile-vat-by-country">
        <Typography variant="body2">VAT rate by country</Typography>
        <Typography variant="caption" color="text.secondary">
          A row with a country uses only that country&apos;s rate, as a fraction of 1. A country not listed is not configured. Choosing a country can suggest its time zones. It does not set or save the currency.
        </Typography>
        {vatRows.map((row, index) => (
          <Stack key={`${row.country}-${index}`} direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <Autocomplete
              options={countryChoices}
              value={findCountry(row.country, countryChoices)}
              onChange={(_, option) => {
                const country = option?.code ?? '';
                updateRow(index, { country });
                setSuggestion(country ? timezonesForCountry(country) : []);
              }}
              disabled={disabled}
              sx={{ flex: 2 }}
              getOptionLabel={(option) => option.label}
              isOptionEqualToValue={(option, value) => option.code === value.code}
              renderInput={(params) => (
                <TextField
                  {...params}
                  label="Country"
                  inputProps={{ ...params.inputProps, 'data-testid': 'tenant-profile-vat-country' }}
                />
              )}
            />
            <TextField
              label="Rate"
              value={row.rate}
              onChange={(event) => updateRow(index, { rate: event.target.value })}
              disabled={disabled}
              placeholder="0.15"
              inputProps={{ 'data-testid': 'tenant-profile-vat-country-rate' }}
            />
            <Button
              type="button"
              disabled={disabled}
              onClick={() => onVatRows(vatRows.filter((_, i) => i !== index))}
            >
              Remove
            </Button>
          </Stack>
        ))}
        <Button
          type="button"
          data-testid="tenant-profile-vat-add"
          disabled={disabled}
          onClick={() => onVatRows([...vatRows, { country: '', rate: '' }])}
        >
          Add country
        </Button>
        {suggestion.length > 0 ? (
          <Stack spacing={0.5}>
            <Typography variant="caption" color="text.secondary">
              Time zones in that country: {suggestion.join(', ')}. This does not change the saved profile until you save.
            </Typography>
            {suggestion.length === 1 && !reportingTimezone ? (
              <Button
                type="button"
                data-testid="tenant-profile-use-timezone"
                disabled={disabled}
                onClick={() => onReportingTimezone(suggestion[0])}
              >
                Use {suggestion[0]} as the reporting time zone
              </Button>
            ) : suggestion.length > 1 ? (
              <Button
                type="button"
                data-testid="tenant-profile-use-timezones"
                disabled={disabled}
                onClick={() => onMonitoredTimezones([...new Set([...monitoredTimezones, ...suggestion])])}
              >
                Add those time zones to monitored
              </Button>
            ) : null}
          </Stack>
        ) : null}
      </Stack>
    </Stack>
  );
}

export function vatRowsToRecord(rows: VatCountryRow[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const row of rows) {
    const country = row.country.trim().toUpperCase();
    const rate = row.rate.trim();
    if (!country && !rate) continue;
    if (!/^[A-Z]{2}$/.test(country) || rate === '' || Number.isNaN(Number(rate))) {
      throw new Error(`VAT by country: ${country || 'a row'} needs a country and a rate.`);
    }
    out[country] = Number(rate);
  }
  return out;
}

export function recordToVatRows(rates: Record<string, number> | undefined): VatCountryRow[] {
  return Object.entries(rates ?? {}).map(([country, rate]) => ({ country, rate: String(rate) }));
}

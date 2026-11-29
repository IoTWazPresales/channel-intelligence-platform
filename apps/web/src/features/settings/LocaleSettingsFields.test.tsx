import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';

import { LocaleSettingsFields, type VatCountryRow } from '@/features/settings/LocaleSettingsFields';

function Harness() {
  const [locale, setLocale] = useState('');
  const [zone, setZone] = useState('UTC');
  const [rows, setRows] = useState<VatCountryRow[]>([]);
  return (
    <>
      <span data-testid="saved-locale">{locale || 'empty'}</span>
      <LocaleSettingsFields
        disabled={false}
        currencyCode=""
        onCurrencyCode={() => undefined}
        monitoredCurrencies={[]}
        onMonitoredCurrencies={() => undefined}
        reportingTimezone={zone}
        onReportingTimezone={setZone}
        monitoredTimezones={[]}
        onMonitoredTimezones={() => undefined}
        formattingLocale={locale}
        onFormattingLocale={setLocale}
        isoCountries={[{ code: 'ZA', name: 'South Africa', label: 'ZA — South Africa' }]}
        isoCountriesStatus="ready"
        vatRows={rows}
        onVatRows={setRows}
      />
    </>
  );
}

describe('LocaleSettingsFields', () => {
  it('keeps a language choice before the country is chosen, and keeps a saved UTC zone visible', async () => {
    render(<Harness />);
    expect((screen.getByTestId('tenant-profile-reporting-timezone') as HTMLInputElement).value).toMatch(/UTC/);
    fireEvent.mouseDown(screen.getByTestId('tenant-profile-formatting-locale'));
    fireEvent.click(await screen.findByRole('option', { name: /^en —/ }));
    expect(screen.getByTestId('saved-locale')).toHaveTextContent('empty');
    expect((screen.getByTestId('tenant-profile-formatting-locale') as HTMLInputElement).value).toMatch(/^en —/);
    fireEvent.mouseDown(screen.getByTestId('tenant-profile-formatting-region'));
    fireEvent.click(await screen.findByRole('option', { name: /ZA —/ }));
    expect(screen.getByTestId('saved-locale')).toHaveTextContent('en-ZA');
  });

  it('reads the region from a locale that also has a script', async () => {
    function ScriptHarness() {
      const [locale, setLocale] = useState('sr-Latn-RS');
      return (
        <>
          <span data-testid="saved-locale">{locale}</span>
          <LocaleSettingsFields
            disabled={false}
            currencyCode=""
            onCurrencyCode={() => undefined}
            monitoredCurrencies={[]}
            onMonitoredCurrencies={() => undefined}
            reportingTimezone="UTC"
            onReportingTimezone={() => undefined}
            monitoredTimezones={[]}
            onMonitoredTimezones={() => undefined}
            formattingLocale={locale}
            onFormattingLocale={setLocale}
            isoCountries={[{ code: 'RS', name: 'Serbia', label: 'RS — Serbia' }]}
            isoCountriesStatus="ready"
            vatRows={[]}
            onVatRows={() => undefined}
          />
        </>
      );
    }
    render(<ScriptHarness />);
    expect((screen.getByTestId('tenant-profile-formatting-region') as HTMLInputElement).value).toMatch(/RS —/);
    fireEvent.mouseDown(screen.getByTestId('tenant-profile-formatting-locale'));
    fireEvent.click(await screen.findByRole('option', { name: /^en —/ }));
    expect(screen.getByTestId('saved-locale')).toHaveTextContent('en-RS');
  });
});

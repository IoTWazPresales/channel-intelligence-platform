import { describe, expect, it } from 'vitest';

import { comparabilityPayload, emptyComparabilityForm, formFromSaved } from './comparabilityForm';

describe('comparabilityPayload', () => {
  it('starts empty and does not invent weights', () => {
    const form = emptyComparabilityForm();
    expect(Object.values(form.weights).every((value) => value === '')).toBe(true);
    expect(Object.values(form.required).every((value) => value === false)).toBe(true);
    expect(comparabilityPayload(form).ok).toBe(false);
  });

  it('sends the numbers the steward typed', () => {
    const form = emptyComparabilityForm();
    form.weights = { cpu_class: '0.5', gpu_class: '0.1', ram_gb: '0.1', storage_gb: '0.1', screen_inches: '0.1', price_band: '0.1' };
    form.required.cpu_class = true;
    form.tolerances = { ram_gb: '0', storage_gb: '0', screen_inches: '0.1' };
    form.tolerancePct = '15';
    form.currency = 'zar';
    form.autoMin = '0.9';
    form.reviewMin = '0.7';
    form.corrections = 'Plain Chip 1 = plain:chip:1';
    form.excluded = 'House Brand';
    const built = comparabilityPayload(form);
    expect(built.ok).toBe(true);
    if (!built.ok) return;
    expect(built.value.attributes[0]).toEqual({ key: 'cpu_class', weight: 0.5, required: true, match: 'class' });
    expect(built.value.attributes[5]).toMatchObject({ currency: 'ZAR', basis: 'same_retailer_shelf', tolerance_pct: 15 });
    expect(built.value.approval).toEqual({ auto_min: 0.9, review_min: 0.7 });
    expect(built.value.class_corrections).toEqual({ 'Plain Chip 1': 'plain:chip:1' });
    expect(built.value.excluded_brand_names).toEqual(['House Brand']);
  });

  it('shows a saved config and does not fill a missing weight', () => {
    const form = formFromSaved({
      attributes: [
        { key: 'cpu_class', weight: 0.5, required: true, match: 'class' },
        { key: 'ram_gb', weight: 0.1, required: false, tolerance: 0 },
      ],
      approval: { auto_min: 0.9, review_min: 0.7 },
      excluded_brand_names: ['House Brand'],
    });
    expect(form.weights.cpu_class).toBe('0.5');
    expect(form.weights.gpu_class).toBe('');
    expect(form.required.cpu_class).toBe(true);
    expect(form.tolerances.ram_gb).toBe('0');
    expect(form.autoMin).toBe('0.9');
    expect(form.excluded).toBe('House Brand');
  });
});

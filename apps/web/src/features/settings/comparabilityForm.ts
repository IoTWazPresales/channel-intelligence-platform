/** Form state for competition.comparability. Empty until a steward types a value. */

export const COMPARABILITY_KEY = 'competition.comparability';

export const ATTRIBUTE_ROWS = [
  { key: 'cpu_class', label: 'CPU class', match: 'class' },
  { key: 'gpu_class', label: 'GPU class', match: 'class' },
  { key: 'ram_gb', label: 'RAM (GB)', match: 'number_tolerance' },
  { key: 'storage_gb', label: 'Storage (GB)', match: 'number_tolerance' },
  { key: 'screen_inches', label: 'Screen (inches)', match: 'number_tolerance' },
  { key: 'price_band', label: 'Price band', match: 'band' },
] as const;

export type AttributeKey = (typeof ATTRIBUTE_ROWS)[number]['key'];

export type ComparabilityForm = {
  weights: Record<AttributeKey, string>;
  required: Record<AttributeKey, boolean>;
  tolerances: Record<'ram_gb' | 'storage_gb' | 'screen_inches', string>;
  tolerancePct: string;
  currency: string;
  autoMin: string;
  reviewMin: string;
  corrections: string;
  excluded: string;
};

type Payload = {
  attributes: Record<string, unknown>[];
  approval: { auto_min: number; review_min: number };
  class_corrections: Record<string, string>;
  excluded_brand_names: string[];
};

const blankWeights = (): ComparabilityForm['weights'] => ({
  cpu_class: '', gpu_class: '', ram_gb: '', storage_gb: '', screen_inches: '', price_band: '',
});

export function formFromSaved(saved: unknown): ComparabilityForm {
  const form = emptyComparabilityForm();
  if (!saved || typeof saved !== 'object') return form;
  const record = saved as { attributes?: unknown; approval?: unknown; class_corrections?: unknown; excluded_brand_names?: unknown };
  if (Array.isArray(record.attributes)) {
    for (const item of record.attributes) {
      if (!item || typeof item !== 'object') continue;
      const row = item as { key?: unknown; weight?: unknown; required?: unknown; tolerance?: unknown; tolerance_pct?: unknown; currency?: unknown };
      const known = ATTRIBUTE_ROWS.find((candidate) => candidate.key === row.key);
      if (!known || typeof row.weight !== 'number') continue;
      form.weights[known.key] = String(row.weight);
      form.required[known.key] = row.required === true;
      if ((known.key === 'ram_gb' || known.key === 'storage_gb' || known.key === 'screen_inches') && typeof row.tolerance === 'number') {
        form.tolerances[known.key] = String(row.tolerance);
      }
      if (known.key === 'price_band') {
        if (typeof row.tolerance_pct === 'number') form.tolerancePct = String(row.tolerance_pct);
        if (typeof row.currency === 'string') form.currency = row.currency;
      }
    }
  }
  const approval = record.approval;
  if (approval && typeof approval === 'object') {
    const thresholds = approval as { auto_min?: unknown; review_min?: unknown };
    if (typeof thresholds.auto_min === 'number') form.autoMin = String(thresholds.auto_min);
    if (typeof thresholds.review_min === 'number') form.reviewMin = String(thresholds.review_min);
  }
  if (record.class_corrections && typeof record.class_corrections === 'object') {
    form.corrections = Object.entries(record.class_corrections as Record<string, unknown>)
      .filter((entry): entry is [string, string] => typeof entry[1] === 'string')
      .map(([raw, classId]) => `${raw} = ${classId}`)
      .join('\n');
  }
  if (Array.isArray(record.excluded_brand_names)) {
    form.excluded = record.excluded_brand_names.filter((name): name is string => typeof name === 'string').join('\n');
  }
  return form;
}

export function emptyComparabilityForm(): ComparabilityForm {
  return {
    weights: blankWeights(),
    required: { cpu_class: false, gpu_class: false, ram_gb: false, storage_gb: false, screen_inches: false, price_band: false },
    tolerances: { ram_gb: '', storage_gb: '', screen_inches: '' },
    tolerancePct: '',
    currency: '',
    autoMin: '',
    reviewMin: '',
    corrections: '',
    excluded: '',
  };
}

function numberOrError(raw: string, label: string): number | string {
  const text = raw.trim();
  if (!text) return `Enter ${label}.`;
  const value = Number(text);
  if (!Number.isFinite(value)) return `${label} must be a number.`;
  return value;
}

export function comparabilityPayload(form: ComparabilityForm): { ok: true; value: Payload } | { ok: false; error: string } {
  const attributes: Record<string, unknown>[] = [];
  for (const row of ATTRIBUTE_ROWS) {
    const weight = numberOrError(form.weights[row.key], `${row.label} weight`);
    if (typeof weight === 'string') return { ok: false, error: weight };
    const item: Record<string, unknown> = {
      key: row.key,
      weight,
      required: form.required[row.key],
      match: row.match,
    };
    if (row.match === 'number_tolerance') {
      const tolerance = numberOrError(form.tolerances[row.key as 'ram_gb'], `${row.label} tolerance`);
      if (typeof tolerance === 'string') return { ok: false, error: tolerance };
      item.tolerance = tolerance;
    }
    if (row.match === 'band') {
      const pct = numberOrError(form.tolerancePct, 'price band percent');
      if (typeof pct === 'string') return { ok: false, error: pct };
      const currency = form.currency.trim().toUpperCase();
      if (!/^[A-Z]{3}$/.test(currency)) return { ok: false, error: 'Price band currency must be a three-letter code.' };
      item.tolerance_pct = pct;
      item.currency = currency;
      item.basis = 'same_retailer_shelf';
    }
    attributes.push(item);
  }
  const auto = numberOrError(form.autoMin, 'auto-approve threshold');
  if (typeof auto === 'string') return { ok: false, error: auto };
  const review = numberOrError(form.reviewMin, 'review threshold');
  if (typeof review === 'string') return { ok: false, error: review };
  const class_corrections: Record<string, string> = {};
  for (const line of form.corrections.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const split = trimmed.split('=');
    if (split.length !== 2 || !split[0].trim() || !split[1].trim()) {
      return { ok: false, error: 'Each class correction is a spec string, an equals sign, and a class id.' };
    }
    class_corrections[split[0].trim()] = split[1].trim();
  }
  const excluded_brand_names = form.excluded.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  return {
    ok: true,
    value: {
      attributes,
      approval: { auto_min: auto, review_min: review },
      class_corrections,
      excluded_brand_names,
    },
  };
}

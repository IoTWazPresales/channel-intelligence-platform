import { apiGet, apiPost } from '@/lib/api';

import { fetchCporHistoricalSummary } from './cporHistoricalImportApi';
import type { CporAmounts, CporHistoricalSummary } from './cporHistoricalSteward.config';

/** Payment-evidence endpoints (`/api/v1/cpor/payment-evidence/...`). Matching uses the shared calls. */

export type CporPaymentGroup = 'with_case' | 'new_case' | 'without_case' | 'ignored' | 'no_case_id' | 'repeated' | 'file';
/** Only there when the file has such rows: they wait for a person, or a person did not choose them. */
export type CporPaymentCheckGroup = 'to_check' | 'not_used';

type CporPaymentGroupSum = { rows: number; cases: number; amounts: CporAmounts };

/** Every row of a payment file by where it goes. The groups add up to ``file``, per currency. */
export type CporPaymentAccountData = Record<CporPaymentGroup, CporPaymentGroupSum> &
  Partial<Record<CporPaymentCheckGroup, CporPaymentGroupSum>>;

type CporCheckedPayment = {
  amount: number | null;
  currency_code: string | null;
  credit_note_id: string | null;
  payment_status: string | null;
};

/** One payment with another amount in the file than in CIP, or twice in the file. */
export type CporPaymentCheck = {
  group: string;
  why: 'same_numbers' | 'other_amount' | 'not_sure';
  external_case_code: string;
  application_no: string | null;
  deduction_no: string | null;
  rows: Array<CporCheckedPayment & { line_id: number; row_number: number; customer: string | null; loads: boolean }>;
  stored: Array<CporCheckedPayment & { id: number }>;
  options: Array<{ value: string; label: string }>;
  decided: { choice: string; by: string | null; at: string } | null;
};

export type CporPaymentApplyResult = {
  upserted: number;
  outcomes?: { created: number; updated: number; unchanged: number };
  shell_cases_created?: number;
  /** Codes ticked for a new case that did not get one, with the reason. */
  new_cases_not_made?: Record<string, string>;
  customer_not_on_case?: number;
  without_customer?: number;
  file_account?: CporPaymentAccountData;
};

/** The shared summary, with what only a payment file has. */
export type CporPaymentSummary = Omit<CporHistoricalSummary, 'file_account'> & {
  file_account: CporPaymentAccountData;
  payment_checks?: CporPaymentCheck[];
  apply?: CporPaymentApplyResult | null;
};

export type CporPaymentFocusRow = {
  id: number;
  external_case_code: string;
  case_id: number | null;
  payment_status: string | null;
  amount: number | null;
  currency_code: string | null;
  customer_token: string | null;
};

export const cporPaymentQueryKeys = {
  focus: (code: string) => ['cpor', 'payment', 'overlay', 'focus', code] as const,
  links: ['cpor', 'payment', 'links'] as const,
};

export const asPaymentSummary = (summary: CporHistoricalSummary) => summary as unknown as CporPaymentSummary;

/** The same read (and cache) as the matching screen. */
export const fetchCporPaymentSummary = async (jobId: number, signal?: AbortSignal) =>
  asPaymentSummary(await fetchCporHistoricalSummary(jobId, signal, 'payments'));

export function applyCporPaymentJob(jobId: number, revision: string | undefined) {
  return apiPost<{ async: boolean; task_id: string | null }>(
    `/api/v1/cpor/payment-evidence/jobs/${jobId}/apply`,
    { confirm: true, revision }
  );
}

export const decideCporPaymentChecks = (
  jobId: number,
  revision: string | undefined,
  decisions: Array<{ group: string; choice: string }>
) =>
  apiPost<{ decided: number }>(`/api/v1/cpor/payment-evidence/jobs/${jobId}/payment-checks`, { revision, decisions });

export function fetchCporPaymentFocus(code: string, signal?: AbortSignal) {
  return apiGet<{ focus_code?: string; focus_rows?: CporPaymentFocusRow[] }>(
    `/api/v1/cpor/payment-evidence/overlay?code=${encodeURIComponent(code)}`,
    { signal }
  );
}

/** ``exact``: the same code. ``part``: one of the codes of a combined one. ``move``: from a case made for payments. */
export type CporLinkRule = 'exact' | 'part' | 'move';

export type CporLinkSum = {
  payments: number;
  codes: number;
  cases: number;
  amounts: CporAmounts;
  /** Of these amounts, what counts as paid. */
  paid_amounts: CporAmounts;
};

export type CporLinkCase = {
  case_id: number;
  case_code: string;
  case_name: string | null;
  status: string;
  customers: string[];
};

export type CporLinksPreview = {
  /** Of what was shown. When payments or cases change, linking is refused. */
  token: string;
  groups: Record<CporLinkRule | 'total' | 'several' | 'none', CporLinkSum>;
  customer_not_on_case: number;
  cases: Array<CporLinkCase & CporLinkSum & { rule: CporLinkRule }>;
  cases_total: number;
  several: Array<CporLinkSum & { code: string; fits: CporLinkCase[] }>;
};

export const fetchCporPaymentLinks = (signal?: AbortSignal) =>
  apiGet<CporLinksPreview>('/api/v1/cpor/payment-evidence/links', { signal });

export const linkCporPayments = (token: string, choices: Record<string, number>) =>
  apiPost<{ payments: number; cases: number; moved: number; ledger_payments_written: number }>(
    '/api/v1/cpor/payment-evidence/links/apply',
    { token, confirm: true, choices }
  );

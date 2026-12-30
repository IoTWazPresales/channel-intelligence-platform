import type { SettleReadiness } from '@/features/cpor/fxDisplay';

import type { SupportRuleFields } from './noSupportDue';

/** One customer's part of a case. The parts add up to the case. */
export type CaseCustomerShare = {
  customer_id: number;
  customer_code: string | null;
  customer_name: string | null;
  line_count: number;
  estimate_qty: number | null;
  result_qty: number | null;
  ttl_support_zar: number | null;
  ttl_support_usd: number | null;
  ttl_result: number | null;
  no_support_due_lines?: number;
  no_support_due_calculated?: number | null;
};

export type CporCaseListRow = {
  id: number;
  case_code: string;
  case_name?: string | null;
  customer_id?: number;
  customer_code: string | null;
  /** Every customer of the case, joined. */
  customer_name: string | null;
  customers?: CaseCustomerShare[];
  promotion_type: string;
  window_start: string | null;
  window_end: string | null;
  status: string;
  workflow_status: string;
  origin?: string | null;
  needs_reapproval?: boolean;
  currency_code?: string;
  roe_snapshot?: number | null;
  fx_mode?: string | null;
  fx_proposed_rate?: number | null;
  fx_proposed_at?: string | null;
  fx_proposed_by?: string | null;
  fx_proposed_source?: string | null;
  fx_declared_at?: string | null;
  fx_declared_by?: string | null;
  fx_booked?: boolean;
  fx_booked_source?: 'stored' | 'manual_override' | 'existing' | null;
  fx_booked_rate_date?: string | null;
  fx_override_reason?: string | null;
  missing_roe?: boolean;
  line_count?: number;
  estimate_qty_sum?: number | null;
  ttl_support_zar: number | null;
  ttl_support_usd: number | null;
  settle_readiness?: SettleReadiness;
  outstanding_amount?: number | null;
  owed_amount?: number | null;
  /** Lines with support below zero: they count as 0. The second is what was calculated for them. */
  no_support_due_lines?: number;
  no_support_due_calculated?: number | null;
  paid_amount_sum?: number | null;
  payment_evidence_count?: number;
  last_claim_sale_date?: string | null;
  last_payment_date?: string | null;
  evidence_basis?: 'claim_evidenced' | 'source_attested' | 'none' | null;
  intelligence_exclude?: boolean;
  allowed_next?: string[];
  flags?: string[];
};

export type CporCasesPage = {
  items: CporCaseListRow[];
  total: number;
  page: number;
  page_size: number;
  status_counts?: Record<string, number>;
  /** Part of `status_counts`: cases where no line has support due. */
  no_support_due_counts?: Record<string, number>;
  test_data_count?: number;
  review_queue_count?: number;
  evidence_basis_counts?: Partial<Record<'claim_evidenced' | 'source_attested' | 'none', number>>;
};

export type CporCaseLine = SupportRuleFields & {
  id: number;
  customer_id?: number;
  customer_name?: string | null;
  /** The file says this row is cancelled. It is on the case beside rows that are not. */
  cancelled_in_file?: boolean;
  product_id: number;
  product_sku: string | null;
  product_name: string | null;
  distributor_id: number | null;
  pod_quarter: string | null;
  srp: number | null;
  vat_rate: number;
  dealer_margin_pct: number | null;
  /** Columns the imported file left empty. They are not 0. */
  not_in_file?: string[];
  margin_source: string;
  cost_basis: number | null;
  cost_source: string | null;
  estimate_qty: number;
  dealer_price: number | null;
  support_unit: number | null;
  ttl_support: number | null;
  flags: string[];
};

export type CporVoidedLine = CporCaseLine & {
  voided_at: string | null;
  voided_by: string | null;
  void_reason: string | null;
};

export type CporCaseDetail = {
  customers?: CaseCustomerShare[];
  voided_lines?: CporVoidedLine[];
  can_void_lines?: boolean;
  id: number;
  case_code: string;
  case_name?: string | null;
  customer_id?: number;
  customer_code: string | null;
  customer_name: string | null;
  promotion_type: string;
  window_start: string | null;
  window_end: string | null;
  status: string;
  workflow_status: string;
  origin?: string | null;
  currency_code?: string;
  roe_snapshot: number | null;
  fx_mode?: string | null;
  fx_proposed_rate?: number | null;
  fx_proposed_at?: string | null;
  fx_proposed_by?: string | null;
  fx_proposed_source?: string | null;
  fx_declared_at?: string | null;
  fx_declared_by?: string | null;
  fx_booked?: boolean;
  fx_booked_source?: 'stored' | 'manual_override' | 'existing' | null;
  fx_booked_rate_date?: string | null;
  fx_override_reason?: string | null;
  missing_roe: boolean;
  allowed_next: string[];
  lines: CporCaseLine[];
  flags: string[];
  ttl_support_zar: number | null;
  ttl_support_usd: number | null;
  no_support_due_lines?: number;
  no_support_due_calculated?: number | null;
  created_by?: string | null;
  evidence_basis?: 'claim_evidenced' | 'source_attested' | 'none' | null;
  intelligence_exclude?: boolean;
  needs_reapproval?: boolean;
  last_comment?: string | null;
  /** What the last historical import asked a person to check. */
  import_review?: string[];
  /** False when none of the notes needs a decision. Missing on cases imported before 29 Dec 2026. */
  import_review_decide?: boolean;
};

export type SupportBiasRead = {
  reservation_source?: string;
  totals?: {
    planned_usd?: number | null;
    actual_usd?: number | null;
    bias_pct?: number | null;
  };
  data_unavailable?: boolean;
};

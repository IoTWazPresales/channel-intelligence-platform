export type StoreMapLine = {
  product_id: number;
  sku: string | null;
  product_name: string | null;
  units: number;
  stock_on_hand: number | null;
  weeks_of_cover: number | null;
};

export type LocationAlternative = {
  place: string;
  latitude: number;
  longitude: number;
};

/** Offline pin proposal for an unpinned store. Nothing is saved until a steward confirms it. */
export type LocationSuggestion = {
  outcome: 'suggest' | 'manual';
  reason: 'match' | 'none' | 'multiple';
  place: string | null;
  latitude: number | null;
  longitude: number | null;
  licence: string;
  /** How the place was found. Absent on older responses. */
  method?: 'exact' | 'contained' | 'fuzzy' | null;
  /** 0 to 1. Lower when the name is fuzzy or the same name exists in several places. */
  confidence?: number | null;
  matched_text?: string | null;
  /** BACKLOG-267: the label names a shopping centre ("clearwater mall"); the proposed place is only the town of that name. */
  named_centre?: string | null;
  ambiguous?: boolean;
  alternatives?: LocationAlternative[];
};

/** No coordinates: confirm the proposal. Both coordinates: save the steward's edit. */
export type PinConfirmItem = {
  customer_id: number;
  site_label: string;
  latitude?: number;
  longitude?: number;
};

export type PinConfirmFailure = { customer_id: number; site_label: string | null; error: string };

export type PinConfirmBulkResult = { saved: StoreMapStore[]; failed: PinConfirmFailure[] };

export type StoreMapStore = {
  customer_id: number;
  customer_name: string | null;
  site_label: string;
  place_name: string | null;
  latitude: number | null;
  longitude: number | null;
  pinned: boolean;
  location_suggestion?: LocationSuggestion | null;
  /** null: no sales reported for that week, which is not 0. */
  last_week_units: number | null;
  stock_on_hand: number | null;
  weeks_of_cover: number | null;
  sell_through: number | null;
  lines: StoreMapLine[];
};

export type StoreMapCustomer = { id: number; code: string; name: string };

export type StoreMapPayload = {
  customers: StoreMapCustomer[];
  stores: StoreMapStore[];
  legend: { formula: string; best: string; worst: string };
};

export type NeedLine = {
  product_id: number;
  sku: string | null;
  product_name: string | null;
  stock_on_hand: number | null;
  weekly_rate: number | null;
  weeks_of_cover: number | null;
  need_units: number | null;
  need_reason: string;
  lead_time_label: string;
  slow: boolean;
  unsold: boolean;
  suggestions: string[];
  suggestion_executed: boolean;
};

export type SiteBlock = {
  site_label: string | null;
  customer_id: number;
  customer_name: string;
  supply: string;
  stock_on_hand: number | null;
  need_units: number | null;
  lead_time_label: string;
  lines: NeedLine[];
};

export type LeadLeg = {
  leg: string;
  title: string;
  history: string;
  sample_count: number;
  min_days: number | null;
  p25_days: number | null;
  median_days: number | null;
  p75_days: number | null;
  max_days: number | null;
  histogram: { bucket: string; count: number }[];
  lead_time_label: string;
  note?: string;
};

export type ReplenishmentViewData = {
  customer_id: number;
  customer_name: string;
  customer_code: string;
  grain: string;
  cover: { min_weeks: number; target_weeks: number; source: string };
  dc_sections: {
    candidate_id: number;
    site_label: string;
    stock_on_hand: number | null;
    stock_note: string | null;
    serves: { customer_id: number; customer_name: string | null }[];
    lead_time: LeadLeg;
    onward: LeadLeg;
    stores: SiteBlock[];
    need_from_distributor: {
      product_id: number;
      sku: string | null;
      stock_on_hand: number | null;
      need_units: number | null;
      need_reason: string;
      lead_time_label: string;
      stores_asking: number;
      supplier?: DcSupplierOption | null;
      supplier_options?: DcSupplierOption[];
    }[];
  }[];
  sites: SiteBlock[];
  account: SiteBlock | null;
  collapsed_grain: { units_sold: number; note: string } | null;
  lead_times: {
    distributor_id: number;
    distributor_name: string | null;
    receiving_site: string | null;
    inbound: LeadLeg;
    onward: LeadLeg;
  }[];
  lead_time_min_deliveries: number;
};

export type SiteCandidateRow = {
  id: number;
  customer_id: number | null;
  customer_name: string | null;
  site_label: string;
  evidence_kind: string;
  status: string;
  blocked_as_distributor_site: boolean;
};

export type StoreDcConfig = {
  tenant_id: string;
  lead_time_min_deliveries: number;
  dc_name_patterns: string[];
  stock_behaviour_min_soh: number;
  stored: boolean;
};

export type StoreDcConfigInput = {
  lead_time_min_deliveries: number;
  dc_name_patterns: string[];
  stock_behaviour_min_soh: number;
};

export type LeadTimesPayload = {
  customer_id?: number;
  lead_time_min_deliveries: number;
  lead_times: ReplenishmentViewData['lead_times'];
};

export type CustomerThresholds = {
  customer_id: number;
  slow_cover_multiple: number | null;
  unsold_weeks: number | null;
  cover: ReplenishmentViewData['cover'];
};

export type ThresholdInput = {
  slow_cover_multiple?: number;
  unsold_weeks?: number;
};

export type DcSupplierOption = {
  distributor_id: number;
  distributor_name: string | null;
  distributor_code: string | null;
  sku_stock_on_hand: number | null;
  sku_stock_as_of: string | null;
  stock_note: string | null;
  deliveries_to_dc: number;
  lead_time_label: string;
  lead_time_weeks: number | null;
};

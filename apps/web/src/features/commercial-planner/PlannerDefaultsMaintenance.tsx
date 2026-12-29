'use client';

import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Link,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import NextLink from 'next/link';
import { useState } from 'react';

import { typedRate } from '@/features/commercial-planner/commercialTerms';
import { EntitySearchAutocomplete } from '@/features/commercial-planner/EntitySearchAutocomplete';
import { SkuValuesDialog } from '@/features/commercial-planner/SkuValuesDialog';
import { SkuValuesTable } from '@/features/commercial-planner/SkuValuesTable';
import { VALUES, refreshAfterSave, type SkuValues } from '@/features/commercial-planner/quarterValues';
import { apiDelete, apiGet, apiPatch, apiPost } from '@/lib/api';

type CustomerTerm = {
  id: number;
  customer_id: number;
  customer_code: string;
  customer_name: string;
  customer_margin_pct: number;
  customer_rebate_pct: number;
};

type DistributorTerm = {
  id: number;
  distributor_id: number;
  distributor_code: string;
  distributor_name: string;
  distributor_margin_pct: number;
};

type CustomerPick = { id: number; customer_code: string; customer_name: string };
type DistributorPick = { id: number; distributor_code: string; distributor_name: string };

type CustomerListResponse = { items: CustomerPick[] };
type DistributorListResponse = { items: DistributorPick[] };

async function fetchCustomers(q: string, signal: AbortSignal): Promise<CustomerPick[]> {
  const res = await apiGet<CustomerListResponse>(
    `/api/v1/customers?page=1&page_size=25&q=${encodeURIComponent(q)}`,
    { signal }
  );
  return res.items;
}

async function fetchDistributors(q: string, signal: AbortSignal): Promise<DistributorPick[]> {
  const res = await apiGet<DistributorListResponse>(
    `/api/v1/distributors?page=1&page_size=25&q=${encodeURIComponent(q)}`,
    { signal }
  );
  return res.items;
}

export function PlannerDefaultsMaintenance() {
  const qc = useQueryClient();
  const [custQ, setCustQ] = useState('');
  const [distQ, setDistQ] = useState('');
  const [skuQ, setSkuQ] = useState('');

  const { data: customerTerms, isError: ce } = useQuery({
    queryKey: ['commercial-planner', 'customer-terms', custQ],
    queryFn: ({ signal }) =>
      apiGet<CustomerTerm[]>(`/api/v1/commercial-planner/customer-terms?q=${encodeURIComponent(custQ)}`, { signal }),
  });
  const { data: distributorTerms, isError: de } = useQuery({
    queryKey: ['commercial-planner', 'distributor-terms', distQ],
    queryFn: ({ signal }) =>
      apiGet<DistributorTerm[]>(`/api/v1/commercial-planner/distributor-terms?q=${encodeURIComponent(distQ)}`, {
        signal,
      }),
  });
  const { data: skuValues, isError: se } = useQuery({
    queryKey: ['sku-values', 'list', skuQ],
    queryFn: ({ signal }) => apiGet<SkuValues[]>(`${VALUES}?limit=200&q=${encodeURIComponent(skuQ)}`, { signal }),
  });

  const [custDlg, setCustDlg] = useState<'add' | 'edit' | null>(null);
  const [custPick, setCustPick] = useState<CustomerPick | null>(null);
  const [custMargin, setCustMargin] = useState('');
  const [custRebate, setCustRebate] = useState('');
  const [editCustId, setEditCustId] = useState<number | null>(null);

  const [distDlg, setDistDlg] = useState<'add' | 'edit' | null>(null);
  const [distPick, setDistPick] = useState<DistributorPick | null>(null);
  const [distMargin, setDistMargin] = useState('');
  const [editDistId, setEditDistId] = useState<number | null>(null);

  const [editingValues, setEditingValues] = useState<SkuValues | null>(null);

  const invalidateAll = () => {
    void qc.invalidateQueries({ queryKey: ['commercial-planner'] });
    void qc.invalidateQueries({ queryKey: ['commercial-plan-lines'] });
    void qc.invalidateQueries({ queryKey: ['commercial-plan-summary'] });
    void qc.invalidateQueries({ queryKey: ['commercial-plan-suggestions'] });
    void qc.invalidateQueries({ queryKey: ['plan-readiness'] });
    void qc.invalidateQueries({ queryKey: ['admin-products'] });
  };

  const saveCustomerTerm = useMutation({
    mutationFn: async () => {
      const margin = Number(custMargin);
      const rebate = Number(custRebate);
      if (editCustId != null) {
        return apiPatch<CustomerTerm>(`/api/v1/commercial-planner/customer-terms/${editCustId}`, {
          customer_margin_pct: margin,
          customer_rebate_pct: rebate,
        });
      }
      return apiPost<CustomerTerm>('/api/v1/commercial-planner/customer-terms', {
        customer_id: custPick!.id,
        customer_margin_pct: margin,
        customer_rebate_pct: rebate,
      });
    },
    onSuccess: () => {
      setCustDlg(null);
      setCustPick(null);
      setEditCustId(null);
      invalidateAll();
    },
  });

  const saveDistTerm = useMutation({
    mutationFn: async () => {
      const pct = Number(distMargin);
      if (editDistId != null) {
        return apiPatch<DistributorTerm>(`/api/v1/commercial-planner/distributor-terms/${editDistId}`, {
          distributor_margin_pct: pct,
        });
      }
      return apiPost<DistributorTerm>('/api/v1/commercial-planner/distributor-terms', {
        distributor_id: distPick!.id,
        distributor_margin_pct: pct,
      });
    },
    onSuccess: () => {
      setDistDlg(null);
      setDistPick(null);
      setEditDistId(null);
      invalidateAll();
    },
  });

  const delCust = useMutation({
    mutationFn: (id: number) => apiDelete(`/api/v1/commercial-planner/customer-terms/${id}`),
    onSuccess: invalidateAll,
  });
  const delDist = useMutation({
    mutationFn: (id: number) => apiDelete(`/api/v1/commercial-planner/distributor-terms/${id}`),
    onSuccess: invalidateAll,
  });
  const delSku = useMutation({
    mutationFn: (id: number) => apiDelete(`${VALUES}/${id}`),
    onSuccess: () => refreshAfterSave(qc),
  });

  const openEditCustomer = (row: CustomerTerm) => {
    setEditCustId(row.id);
    setCustPick({ id: row.customer_id, customer_code: row.customer_code, customer_name: row.customer_name });
    setCustMargin(String(row.customer_margin_pct));
    setCustRebate(String(row.customer_rebate_pct));
    setCustDlg('edit');
  };

  const openEditDistributor = (row: DistributorTerm) => {
    setEditDistId(row.id);
    setDistPick({
      id: row.distributor_id,
      distributor_code: row.distributor_code,
      distributor_name: row.distributor_name,
    });
    setDistMargin(String(row.distributor_margin_pct));
    setDistDlg('edit');
  };

  return (
    <Stack spacing={3}>
      {ce || de || se ? (
        <Alert severity="error">Could not load planner defaults. Check API connectivity and permissions.</Alert>
      ) : null}

      <Alert severity="info" data-testid="planner-defaults-guide">
        <Typography variant="body2" component="div" sx={{ '& strong': { fontWeight: 600 } }}>
          These tables are the <strong>authoritative defaults</strong> the calculator uses when a plan line does not set an explicit
          override. Click <strong>Add</strong> in each section, search for a master record, then enter percentages or dollars. After
          changes, open <strong>Plans & lines</strong> and run <strong>Recalculate</strong> so line-level stored outputs reflect the new
          assumptions. Missing rows produce honest <code>missing_*</code> flags until you add them.
        </Typography>
      </Alert>

      <Paper sx={{ p: 2 }}>
        <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 0.5 }}>
          <Typography variant="subtitle1">Customer commercial terms</Typography>
          <Button size="small" variant="contained" onClick={() => { setCustDlg('add'); setEditCustId(null); setCustPick(null); setCustMargin(''); setCustRebate(''); }}>
            Add
          </Button>
        </Stack>
        <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 1 }}>
          One row per customer: default <strong>margin</strong> and <strong>rebate</strong> as fractions (0-1). Plan lines can still override
          per line.
        </Typography>
        <TextField size="small" label="Filter" value={custQ} onChange={(e) => setCustQ(e.target.value)} sx={{ mb: 1, minWidth: 240 }} />
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Customer</TableCell>
              <TableCell>Margin %</TableCell>
              <TableCell>Rebate %</TableCell>
              <TableCell align="right">Actions</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {(customerTerms ?? []).length === 0 ? (
              <TableRow>
                <TableCell colSpan={4}>
                  <Typography variant="body2" color="text.secondary">
                    No customer defaults yet. Click <strong>Add</strong>, search for a customer, then set margin and rebate.
                  </Typography>
                </TableCell>
              </TableRow>
            ) : (
              (customerTerms ?? []).map((r) => (
                <TableRow key={r.id}>
                  <TableCell>{r.customer_name}</TableCell>
                  <TableCell>{r.customer_margin_pct}</TableCell>
                  <TableCell>{r.customer_rebate_pct}</TableCell>
                  <TableCell align="right">
                    <Button size="small" onClick={() => openEditCustomer(r)}>
                      Edit
                    </Button>
                    <Button size="small" color="error" onClick={() => void delCust.mutate(r.id)}>
                      Delete
                    </Button>
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </Paper>

      <Paper sx={{ p: 2 }}>
        <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 0.5 }}>
          <Typography variant="subtitle1">Distributor commercial terms</Typography>
          <Button size="small" variant="contained" onClick={() => { setDistDlg('add'); setEditDistId(null); setDistPick(null); setDistMargin(''); }}>
            Add
          </Button>
        </Stack>
        <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 1 }}>
          One row per distributor: default <strong>distributor margin</strong> (0-1) applied in channel economics unless overridden on a
          line.
        </Typography>
        <TextField size="small" label="Filter" value={distQ} onChange={(e) => setDistQ(e.target.value)} sx={{ mb: 1, minWidth: 240 }} />
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Distributor</TableCell>
              <TableCell>Margin %</TableCell>
              <TableCell align="right">Actions</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {(distributorTerms ?? []).length === 0 ? (
              <TableRow>
                <TableCell colSpan={3}>
                  <Typography variant="body2" color="text.secondary">
                    No distributor defaults yet. Click <strong>Add</strong>, search for a distributor, then set margin.
                  </Typography>
                </TableCell>
              </TableRow>
            ) : (
              (distributorTerms ?? []).map((r) => (
                <TableRow key={r.id}>
                  <TableCell>{r.distributor_name}</TableCell>
                  <TableCell>{r.distributor_margin_pct}</TableCell>
                  <TableCell align="right">
                    <Button size="small" onClick={() => openEditDistributor(r)}>
                      Edit
                    </Button>
                    <Button size="small" color="error" onClick={() => void delDist.mutate(r.id)}>
                      Delete
                    </Button>
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </Paper>

      <Paper sx={{ p: 2 }}>
        <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 0.5 }}>
          <Typography variant="subtitle1">Costs and reserves</Typography>
          <Button component={NextLink} href="/costs" size="small" variant="contained">
            Add for a quarter
          </Button>
        </Stack>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }} data-testid="planner-defaults-sku-economics-disclaimers">
          Each quarter has its own values; upload them on the <Link component={NextLink} href="/costs">Costs page</Link>. A DAP is
          never used as PM cost. Landed cost, with logistics and duties, is shown beside the margin and never subtracted.
        </Typography>
        <TextField size="small" label="Filter" value={skuQ} onChange={(e) => setSkuQ(e.target.value)} sx={{ mb: 1, minWidth: 240 }} />
        {skuValues?.length ? (
          <SkuValuesTable rows={skuValues} showProduct onEdit={setEditingValues} onRemove={(r) => delSku.mutate(r.id)} />
        ) : skuValues ? (
          <Typography variant="body2" color="text.secondary">
            {skuQ ? 'No product matches this filter.' : 'No costs or reserves are saved yet.'}
          </Typography>
        ) : null}
        {delSku.isError ? <Alert severity="error">Not removed. Try again.</Alert> : null}
      </Paper>

      <Dialog open={custDlg != null} onClose={() => !saveCustomerTerm.isPending && setCustDlg(null)} fullWidth maxWidth="sm">
        <DialogTitle>{custDlg === 'edit' ? 'Edit customer term' : 'Add customer term'}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {custDlg === 'add' ? (
              <EntitySearchAutocomplete<CustomerPick>
                label="Customer"
                value={custPick}
                onChange={setCustPick}
                fetchOptions={fetchCustomers}
                getOptionLabel={(o) => `${o.customer_code} - ${o.customer_name}`}
                disabled={saveCustomerTerm.isPending}
                helperText="Search customers; only one default row is allowed per customer."
              />
            ) : (
              <Typography variant="body2" color="text.secondary">
                Customer: {custPick ? `${custPick.customer_code} - ${custPick.customer_name}` : ''}
              </Typography>
            )}
            <TextField label="Customer margin (0-1)" value={custMargin} onChange={(e) => setCustMargin(e.target.value)} />
            <TextField label="Customer rebate (0-1)" value={custRebate} onChange={(e) => setCustRebate(e.target.value)} />
            <Typography variant="caption" color="text.secondary">
              Margin and rebate must both be known to save. An empty field is unknown, not 0. Proposed values with their
              evidence are on{' '}
              <Link component={NextLink} href="/admin/customer-commercial-terms">
                Terms & assumptions
              </Link>
              .
            </Typography>
            {saveCustomerTerm.isError ? <Alert severity="error">Save failed. Check values and duplicates.</Alert> : null}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setCustDlg(null)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={
              (!custPick && editCustId == null) ||
              saveCustomerTerm.isPending ||
              typedRate(custMargin) == null ||
              typedRate(custRebate) == null
            }
            onClick={() => void saveCustomerTerm.mutateAsync().catch(() => undefined)}
          >
            Save
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={distDlg != null} onClose={() => !saveDistTerm.isPending && setDistDlg(null)} fullWidth maxWidth="sm">
        <DialogTitle>{distDlg === 'edit' ? 'Edit distributor term' : 'Add distributor term'}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {distDlg === 'add' ? (
              <EntitySearchAutocomplete<DistributorPick>
                label="Distributor"
                value={distPick}
                onChange={setDistPick}
                fetchOptions={fetchDistributors}
                getOptionLabel={(o) => `${o.distributor_code} - ${o.distributor_name}`}
                disabled={saveDistTerm.isPending}
                helperText="Search distributors; one default row per distributor."
              />
            ) : (
              <Typography variant="body2" color="text.secondary">
                Distributor: {distPick ? `${distPick.distributor_code} - ${distPick.distributor_name}` : ''}
              </Typography>
            )}
            <TextField label="Distributor margin (0-1)" value={distMargin} onChange={(e) => setDistMargin(e.target.value)} />
            {saveDistTerm.isError ? <Alert severity="error">Save failed. Check values and duplicates.</Alert> : null}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDistDlg(null)}>Cancel</Button>
          <Button variant="contained" disabled={!distPick || saveDistTerm.isPending || typedRate(distMargin) == null} onClick={() => void saveDistTerm.mutateAsync().catch(() => undefined)}>
            Save
          </Button>
        </DialogActions>
      </Dialog>

      {editingValues ? (
        <SkuValuesDialog
          product={{ id: editingValues.product_id, sku: editingValues.product_sku }}
          row={editingValues}
          onClose={() => setEditingValues(null)}
        />
      ) : null}
    </Stack>
  );
}

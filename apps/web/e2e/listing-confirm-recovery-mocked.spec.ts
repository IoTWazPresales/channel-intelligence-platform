import { expect, test } from '@playwright/test';

test('Discover refreshes the price check and retries only the affected pair', async ({ page }) => {
  const customer = { id: 184, customer_name: 'Fixture retailer', customer_code: 'FIX' };
  const site = 'fixture-shop';
  let phase: 'queued' | 'running' | 'read_failed' = 'queued';
  const writes: { path: string; body: unknown }[] = [];
  const requests = new Set<string>();
  page.on('pageerror', (error) => console.log('Browser error:', error.stack || error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') console.log('Browser console:', message.text());
  });
  const copy = {
    queued: ['Price check is queued', 'Wait for the price check.'],
    running: ['Price check is running', 'Wait for the price check.'],
    read_failed: ['Price check could not read some listings', 'Set up the reader to retry the listings that were not read.'],
  } as const;

  // Fulfil every API request and abort external traffic. The test cannot access the live API.
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.hostname !== '127.0.0.1' || url.port !== '3117') {
      await route.abort();
      return;
    }
    const path = url.pathname;
    if (!path.startsWith('/api/v1/')) {
      await route.continue();
      return;
    }
    requests.add(path);
    let body: unknown = { items: [], sites: [], configured: [], exclusions: [], listings_due: 0, skipped_not_configured: {} };
    if (request.method() !== 'GET') writes.push({ path, body: request.postDataJSON() });
    if (path.endsWith('/auth/me')) {
      body = { id: 'fixture-user', tenant_id: 'fixture', role: 'steward', display_name: 'Fixture steward' };
    } else if (path.endsWith('/imports/background-tasks')) {
      body = { tasks: [], active_count: 0 };
    } else if (path.endsWith('/brief/signals')) {
      body = { as_of: '2026-12-21', signals: [], spine_badges: {} };
    } else if (path.endsWith('/customers')) {
      body = { items: [customer] };
    } else if (path.endsWith('/capture-health')) {
      body = {
        sites: [{ site_key: site, configured: true, listings_due: 2 }],
        configured: [{ customer_id: customer.id, site_key: site }], exclusions: [],
        skipped_not_configured: {}, not_polled: [], listings_due: 2, coverage: { customers: [] },
        pair_setup: [{
          customer_id: customer.id, site_key: site, configured: true, listings_due: 2,
          proposed_listings: 0, continuation_status: 'finished', poll_status: phase,
          setup_reason: copy[phase][0], next_action: copy[phase][1],
        }],
      };
    } else if (path.endsWith('/sites/setup')) {
      phase = 'queued';
      body = { customer_id: customer.id, site_key: site, queued: true };
    } else if (path.endsWith('/discovery/capabilities')) {
      body = { live_fetch: true, browser_available: false, providers: [], settings: { missing: [] } };
    } else if (path.endsWith('/discovery/current')) {
      body = { run: null };
    } else if (path.endsWith('/discovery/site-candidates')) {
      body = { items: url.searchParams.get('status') === 'confirmed' ? [{
        id: 91, customer_id: customer.id, customer_name: customer.customer_name,
        domain: 'fixture-shop.test', evidence: {},
      }] : [], no_longer_qualifies: [] };
    } else if (path.endsWith('/competition/mappings') || path.endsWith('/competition/prices')) {
      body = [];
    } else if (path.endsWith('/listings')) {
      body = { items: [], total: 0, status_counts: {}, unlinked: 0 };
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });

  await page.goto('/listing-capture?tab=discovery');
  const status = page.getByTestId(`discover-customer-status-${customer.id}`);
  const retry = page.getByTestId(`discover-customer-setup-${customer.id}`);
  try {
    await expect(status).toHaveText(copy.queued[0], { timeout: 45_000 });
  } catch (error) {
    console.log('Mock API paths:', [...requests]);
    throw error;
  }
  await expect(retry).toHaveCount(0);
  await page.reload();
  await expect(status).toHaveText(copy.queued[0]);
  phase = 'running';
  await expect(status).toHaveText(copy.running[0], { timeout: 10_000 });
  await expect(retry).toHaveCount(0);
  phase = 'read_failed';
  await expect(status).toHaveText(copy.read_failed[0], { timeout: 10_000 });
  await expect(retry).toBeVisible();
  await retry.click();
  await expect(status).toHaveText(copy.queued[0]);
  await expect(retry).toHaveCount(0);
  expect(writes).toEqual([{ path: '/api/v1/listing-capture/sites/setup', body: { customer_id: customer.id, site_key: site } }]);
});

test('Discover opens the exact proposal pair, confirms reviewed links and recovers saved activation', async ({ page }) => {
  const customer = { id: 184, customer_name: 'Fixture retailer', customer_code: 'FIX' };
  const site = 'fixture-shop';
  const proposals = [1, 2].map((id) => ({
    id, customer_id: customer.id, marketplace: site, product_id: 100 + id,
    product_name: `Fixture product ${id}`, external_id: `feed-${id}`,
    suggested_url: `https://fixture-shop.test/p/${id}`, status: 'proposed', editable: true,
  }));
  let phase: 'proposed' | 'pending' | 'queued' = 'proposed';
  const writes: { path: string; query: string; body: unknown }[] = [];
  let scopedRead = false;
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.hostname !== '127.0.0.1' || url.port !== '3117') { await route.abort(); return; }
    const path = url.pathname;
    if (!path.startsWith('/api/v1/')) { await route.continue(); return; }
    let body: unknown = { items: [], sites: [], configured: [], exclusions: [], listings_due: 0, skipped_not_configured: {} };
    if (request.method() !== 'GET') writes.push({ path, query: url.search, body: request.postDataJSON() });
    if (path.endsWith('/auth/me')) body = { id: 'fixture-user', tenant_id: 'fixture', role: 'steward', display_name: 'Fixture steward' };
    else if (path.endsWith('/imports/background-tasks')) body = { tasks: [], active_count: 0 };
    else if (path.endsWith('/brief/signals')) body = { as_of: '2026-12-22', signals: [], spine_badges: {} };
    else if (path.endsWith('/customers')) body = { items: [customer] };
    else if (path.endsWith('/capture-health')) {
      body = {
        sites: [{ site_key: site, configured: true, listings_due: phase === 'proposed' ? 0 : 2 }],
        configured: [{ customer_id: customer.id, site_key: site }], exclusions: [], skipped_not_configured: {}, coverage: { customers: [] },
        pair_setup: [{ customer_id: customer.id, site_key: site, configured: true,
          listings_due: phase === 'proposed' ? 0 : 2, proposed_listings: phase === 'proposed' ? 2 : 0,
          pending_activation_count: phase === 'pending' ? 2 : 0,
          continuation_status: phase === 'queued' ? 'queued' : null,
          setup_reason: phase === 'proposed' ? 'Product pages found. Confirm the links to start reading prices.'
            : phase === 'pending' ? 'A committed listing activation is awaiting a successful price check.' : 'Reader setup is queued',
          next_action: phase === 'pending' ? 'Set up the reader to resume outstanding listing activation.' : null,
        }],
      };
    } else if (path.endsWith('/proposals')) {
      scopedRead ||= url.searchParams.get('customer_id') === String(customer.id) && url.searchParams.get('site_key') === site;
      body = { items: proposals.map((item) => ({ ...item, status: phase === 'proposed' ? 'proposed' : 'confirmed' })) };
    } else if (path.endsWith('/proposals/confirm-suggested')) {
      phase = 'pending';
      body = { confirmed: 2, proposed_remaining: 0, skipped: [], setup_dispatches: [{ customer_id: customer.id, site_key: site, queued: false, reason: 'enqueue_failed' }] };
    } else if (path.endsWith('/sites/setup')) {
      phase = 'queued';
      body = { customer_id: customer.id, site_key: site, queued: true };
    } else if (path.endsWith('/discovery/capabilities')) body = { live_fetch: true, browser_available: false, providers: [], settings: { missing: [] } };
    else if (path.endsWith('/discovery/current')) body = { run: null };
    else if (path.endsWith('/discovery/site-candidates')) body = { items: url.searchParams.get('status') === 'confirmed' ? [{ id: 91, customer_id: customer.id, customer_name: customer.customer_name, domain: 'fixture-shop.test', evidence: {} }] : [], no_longer_qualifies: [] };
    else if (path.endsWith('/competition/mappings') || path.endsWith('/competition/prices')) body = [];
    else if (path.endsWith('/listings')) body = { items: [], total: 0, status_counts: {}, unlinked: 0 };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await page.goto('/listing-capture?tab=discovery');
  await page.getByTestId(`discover-customer-confirm-${customer.id}`).click({ timeout: 45_000 });
  await expect(page.getByTestId('market-proposals-lens')).toBeVisible();
  await expect.poll(() => scopedRead).toBe(true);
  await page.getByRole('combobox', { name: 'Customer and site' }).click();
  await page.getByRole('option', { name: /fixture-shop \(2\)/ }).click();
  await page.getByRole('button', { name: 'Review suggested links' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Fixture product 1')).toBeVisible();
  await expect(dialog.getByText('Fixture product 2')).toBeVisible();
  expect(writes).toHaveLength(0);
  await dialog.getByRole('button', { name: 'Confirm suggested links' }).click();
  await expect(page.getByText(/Reader setup needs attention in Discover and Link/)).toBeVisible();
  await page.goto('/listing-capture?tab=discovery');
  await page.reload();
  await expect(page.getByTestId(`discover-customer-status-${customer.id}`)).toHaveText('A committed listing activation is awaiting a successful price check.');
  await page.getByTestId(`discover-customer-setup-${customer.id}`).click();
  await expect(page.getByTestId(`discover-customer-status-${customer.id}`)).toHaveText('Reader setup is queued');
  expect(writes).toEqual([
    { path: '/api/v1/listing-capture/proposals/confirm-suggested', query: `?customer_id=${customer.id}&site_key=${site}`,
      body: { reviewed: proposals.map(({ id, product_id, external_id, suggested_url }) => ({ id, product_id, external_id, suggested_url })) } },
    { path: '/api/v1/listing-capture/sites/setup', query: '', body: { customer_id: customer.id, site_key: site } },
  ]);
});

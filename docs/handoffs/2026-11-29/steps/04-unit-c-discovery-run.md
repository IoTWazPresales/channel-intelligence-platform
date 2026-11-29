# Unit C — discovery run status

Branch `feat/discovery-run-status-20261129`. Not deployed (the second deploy is after C, D and E).

A discovery preview already lived in Redis (plan plus a per-tenant lock) with status, progress and `created_at`. The page kept the preview id in component state, so leaving the page forgot it, and a second Discover click showed the 409 as an error.

- `GET /listing-capture/discovery/current` returns the latest run for the tenant, including a finished one (24h, same TTL as the plan). No new table.
- The plan records who started it (`id` and display name). No email.
- Cancel sets the plan to `cancelled`, sets a flag the worker checks between customers, and releases the lock. A customer already being checked can finish; the next one does not start. The worker logs start and finish, which the admin live-log dock already tails.
- Discover sites reads the current run, disables Discover, shows "Running since …", and offers Cancel. A 409 `preview_running` opens that preview instead of an error.
- The shell shows "Discovery running" on every page and a notice when a run this session was watching finishes.

## BACKLOG-275

The warm-up is in the tree and on the checkout deployed as `f26e96f3`: `AppShell` calls `useNavQueryWarmup`. After the page's own fetches go idle it prefetches rail route code and a role-gated list of GET queries, two at a time, and pauses while the page is still fetching. It does not render other pages in the background. A page opened while the current one is still loading, or a query that is not in that list, still loads when you open it. That is what is running.

## Tests

Pytest (store and the current/cancel functions, database name pointed at `cip_test`, no rows written): 2 passed.
Vitest `DiscoveryLens.test.tsx`: 9 passed.

## Not done

No migration. Monitored lists are still unused by discovery. The public `/dashboard` redirect to port 3000 is a Worker Location issue and still needs an API token.

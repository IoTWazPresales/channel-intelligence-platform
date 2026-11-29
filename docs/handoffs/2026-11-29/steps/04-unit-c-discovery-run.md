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

## Review 2026-11-29

Branch `fix/discovery-run-status-review-20261129` from `fac4d1f3`.

Codex (`codex exec -s read-only --ephemeral --skip-git-repo-check --color never`, model `gpt-6.1-sol`, sandbox read-only, approval never) reviewed the `f26e96f3..fac4d1f3` diff in an isolated directory. Two must-fix findings:

1. A later save of an older preview replaced the latest-run pointer, so `/current` could return the old run after a newer one had started.
2. Cancel used the preview id remembered in this tab, so it could cancel a finished run while another run was the one on screen.

Fix: `save(..., promote_latest=True)` only when a preview is accepted. Later saves refresh the Redis pointer only when that preview still owns it (`_REFRESH_LATEST_IF_OWNER`). A progress save checks cancel before writing, so a cancelled plan is not stored as running again. `mark_failed` leaves a cancelled plan cancelled. The lens shows the server's running id, and Cancel posts that id.

Re-review of the fix diff only: both findings fixed. NO NEW FINDINGS.

Tests: pytest `test_a_cancelled_preview_stays_readable_and_releases_the_lock` and `test_current_and_cancel_read_the_plan_store` — 2 passed, 15 deselected, database name `cip_test`. Vitest `DiscoveryLens.test.tsx` — 10 passed. No migration.

Visual gate: this unit has no dashboard mock-up. The banner text, Cancel target and the 409 path are asserted in the component test. Signed-in dark and light on Discover sites is part of the public proof after deploy. The live checkout was not changed.

Constants kept: `PLAN_TTL_SECONDS` (existing plan lifetime). No new tenant value and no code fallback. `_REFRESH_LATEST_IF_OWNER` is the Redis ownership check.

## BACKLOG-275

FACT. The deployed checkout `f26e96f3` calls `useNavQueryWarmup()` from `AppShell`. After the signed-in page's own queries go idle, it prefetches rail route code and a role-gated list of GET queries, two at a time, and pauses while that page is still fetching. It does not render other pages.

Warren's words on 29 Nov: "pages do not seem to load in the background." What he was seeing is that behaviour. The open page still loads itself. Nothing else is painted behind it. A query that is not in the warm-up list, or a page opened while the current one is still fetching, loads when it is opened. The warm-up is running. It was not changed in this review.

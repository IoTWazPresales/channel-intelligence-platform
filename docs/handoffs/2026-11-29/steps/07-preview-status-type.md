# 07 — Preview plan status type

FACT: `next build` typechecks. `DiscoveryPlan.status` omitted `cancelled` while `apps/api/app/services/listing_capture/web_discovery/preview.py` stores `STATUS_CANCELLED = "cancelled"`. `DiscoveryPreview` compares that status, so `tsc` reported TS2367. `DiscoveryRun` already included `cancelled`.

Change: add `cancelled` to the `DiscoveryPlan` union. The comparison stays.

Validation: `tsc --noEmit` exit 0 in this worktree. `DiscoveryPreview.test.tsx` 5 passed.

Review: Codex `codex exec -m gpt-6.1-sol -s read-only -c approval_policy=never --ephemeral --skip-git-repo-check`. Session `01a228bf-8886-7761-8342-62347b7a305e`. Verdict: NO NEW FINDINGS.

Constants: none. `cancelled` is the existing API status, not a tenant value.

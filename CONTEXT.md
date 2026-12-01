# Channel Intelligence Platform ? context router

Read [memory palace](docs/memory/MEMORY_PALACE.md), then [CURRENT](docs/memory/CURRENT.md). CURRENT is authoritative now; Git/running code are evidence. [AGENTS.md](AGENTS.md) and its required rules apply. Stop on unresolved conflicts; do not infer completion from a historical claim.

## Continuation and recovery

- [2026-11-23 handoff](docs/handoffs/2026-11-23/README.md): latest decisions, completion levels, proof limits and recovery instructions.
- [Map revision brief](docs/handoffs/2026-11-23/MAP_FEEDBACK.md): Warren's shipping-map parity/right-panel changes; old look not approved, provider unanswered.
- [Targets status](docs/handoffs/2026-11-23/TARGETS_STATUS.md): design/prototype only; requested module/theme not delivered.
- [ROADMAP](docs/ROADMAP.md), [BACKLOG](docs/BACKLOG.md), [commercial semantics](docs/COMMERCIAL_SEMANTICS.md).
- [Frozen prior CONTEXT](docs/memory/CONTEXT-archive-20261123-before-consolidation.md): all pre-consolidation router/changelog content retained unchanged; historical claims are not current state.

## Changelog ? newest first

- 2026-12-01 — DSI unresolved tokens and preview statement order `806439c1` on `feat/integrate-20261103`. Full API suite 5231 passed, 0 failed, 0 errors, 80 skipped, 7 xfailed. `cip_test` stayed at `20261123_0066`. No margins write. No push to `main`. Docs pin `05635878`.
- 2026-12-01 — preview write check and lineup bulk fixture `36a0f26c` on `feat/integrate-20261103`. Preview `set_config` is transaction context; the read-only guard stays. Bulk fixture customers are reporting, so the NB/NR fan-out lines are kept. Those two tests passed. URL-pattern write test still skips without read-only `cip`. `cip` and `cip_test` not migrated. No margins write. No deploy. No push to `main`. Full suite not re-run after this follow-up.
- 2026-12-01 — cip_test suite repair `998011f5` on `feat/integrate-20261103`. Previously failing API nodes 142 passed, 3 skipped. Previously failing web tests plus supply warm-up 52 passed. Full suite not re-run. 0067 not applied. No margins write. No deploy. No push to `main`.
- 2026-11-30 — Supply overview stays in the warm-up cache across navigation (`85e7db86`). The prefetch holds an observer so a route change does not abort the in-flight `GET /api/v1/supply/overview`.
- 2026-11-30 — Docs reconcile: BACKLOG-269 and BACKLOG-276–278, 280–281 marked Done with trunk commits; BACKLOG-279 left deferred (no live-activation commit). CURRENT Next now names ledger reconcile, N-0099, and promote still waiting. STAGED_WORK_PLAN.md marked historical.
- 2026-11-30 — Warm-up `e16932b8`, targets `b49dcd45`, page colours `a985f3aa`. Deployed BUILD_ID `ZbLRwknU5c3swqYwwNNdK` from `a985f3aa`. 0067 not applied. No margins write. No push to main. Run report `docs/handoffs/2026-11-30/RUN-REPORT.md`. Docs `ccf7f590`.
- 2026-11-29 — C reviewed (`4094ffe2`), D theme (`561b2f97`), E targets (`021aaf81`), preview status type (`ee76ef99`). Deployed BUILD_ID `kIF7P8KGc65lis50EOqeF`. Tunnel flag order `f7868244`. Docs `9e1faffb4d0d11644796f1a4ebdbf3a2bb552923`. 0067 not applied. No margins write. No push to main.
- 2026-11-28 — Morning note. Trunk code tip `352a5f7a26ab81ea2f40a7ca1ae4e4ca94bedfc9`. Live checkout still `f4feb367a8c8982d6e5a3c7b951a8b431f5af297`; not pulled. Deploy did not run. 0067 not applied. No settings save. No live database write. Docs commit `976e9d80cc89d5d5d626b6111e990212250914a0`.
- 2026-11-26 — U0 rescue. Discovery autoconfigure `5f2d6971` pushed on `feat/discovery-autodiscover-20261125`. Planner timeline/test split `5444352f` pushed on `fix/planner-sellthrough-calendar-20261125`. Step 2 brief only, from `origin/docs/impl-process-rules-20261125`, committed `7fa05c68` and fast-forwarded onto `origin/feat/integrate-20261103`. Memory `ec7075a7`. Live checkout not edited. Ledger appends at seq 2929+ left uncommitted (collision). No live database write.
- 2026-11-25 — Step 0 process rules: RULES, implementation log, recovery audit, reference PNGs, and CURRENT/BACKLOG corrections on `docs/impl-process-rules-20261125`. Docs commit `6ab1ce71`. 19 Nov audit merge `4a076379`. No product code. No live database write. Programme node `N-0120` is in the worktree ledger and was not in `6ab1ce71`.
- 2026-11-23 ? Consolidated portable handoff and preserved original drafts, seven separate branch refs, S3a/S4 patches and15untrackedfiles from three dirty worktrees. Bundle/archive/hashes/base patch checks passed; no product implementation/test rerun/deployment/DB change. Recorded map rejection/revisions as BACKLOG-268, design-only Targets/theme status as BACKLOG-269. CURRENT/ROADMAP updated; prior CONTEXT archived without loss. Checkpoint: `05d4f7e4`.
- 2026-11-22 ? Database map accepted live atc685bf63:291files/1818tests and independent seven-check live browser gate pass; clone layout persistence/isolation and exact cleanup proved with explicit transport/fixture limits. Web-only release and82.349s stability pass; previous failures retained.
- 2026-11-22 ? Inventory origin correction integrated2d374040, Line-up native double-toggle correction integrated7f2785d4 and verified live. Warren executed0064/65 migrations; separate read-only identity/schema/grant/count/backup checks pass. Earlier canonical stack deployment remains FAILED at busy-solo Celery ping; supplemental evidence is separate (BACKLOG-245).
- 2026-11-22 ? MapLibre browser-only preview used real proposals/temporary OpenFreeMap settings; production settings remained empty and prototype restored off. Latest feedback requires revisions; appearance/provider not approved. Location ambiguity retained in BACKLOG-267.

After significant work update CURRENT and append a concise changelog line here. Deferrals go in BACKLOG with TRIGGER. After a commit containing CURRENT, pin that commit hash on its changelog line. Never restore a large duplicate current-state/history dump in this router.

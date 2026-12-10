# Cursor cloud agent prompt: full pytest and vitest run for D-068 (BACKLOG-305)

Paste the block below into a Cursor cloud agent on this repository.

```
Repository: channel-intelligence-platform. Branch: fix/cst-upload-async-20261206 (do not switch to or push main).

Task: run the FULL API pytest suite and the FULL web vitest suite once each, and report. Do not fix anything; this is a measurement run.

Rules:
- Database: create a throwaway Postgres database named cip_test, migrate it with Alembic from apps/api (alembic upgrade head), and point DATABASE_URL_SYNC, DATABASE_URL_SYNC_MIGRATE and DATABASE_URL at it. Never point any URL at a database named cip. Leave ALLOW_TESTS_ON_DEV_DB unset. DB tests skip themselves unless current_database() is cip_test; report how many skipped.
- API: from apps/api, install the project requirements, then run
    python -m pytest -q -p no:cacheprovider --durations=25 -rfE
  and keep the full output.
- Web: from apps/web, npm ci, then
    npx vitest run --reporter=default
  and npx tsc --noEmit. For tsc, compare the error count against main (git stash nothing; check out main in a separate worktree and run the same command). Only errors that are NEW on this branch count.

Report, in this order:
1. Commit SHA tested.
2. pytest: passed / failed / skipped / errors and wall time; every failing test id with the first assertion line.
3. vitest: passed / failed and every failing test file and name.
4. tsc: error count on this branch vs main; list NEW errors only.
5. For each failure: is it in a file this branch changed (git diff --name-only origin/main...HEAD) or in an importer of apps/api/app/services/imports/product_resolution_standard.py or customer_sell_through.py? Say which.
6. The 25 slowest tests.
Do not commit, push, or edit files.
```

Context: D-068 switched sell-through product matching to `product_resolution_standard.resolve_product_by_identifiers`. Locally, only the changed modules' tests and the matcher's importers' tests were run, under the five-minute rule.

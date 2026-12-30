# Backup and disaster recovery (local P2-5)

**Scope:** local Windows / topology B (Postgres on `localhost:5432`, database `cip`).
Hosting / cloud DR remains deferred with P2-1 until a hosting target is set.

## Objectives

| Item | Local target |
|---|---|
| **RPO** | Last successful `pg_dump` (aim: daily before risky ops / migrations) |
| **RTO** | Recreate DB + restore dump + restart API/web (~30–90 min depending on dump size) |
| **Proof** | At least one restore into a disposable DB (`cip_restore_smoke`) has been run |

## Backup (dump)

```powershell
# From repo root — writes custom-format dump under .tmp/ (gitignored)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ops/backup_cip.ps1 -DatabaseUrl "postgresql://<user>:<password>@127.0.0.1:5432/<db>"
```

Defaults:
- URL: none. `-DatabaseUrl` is required; since #97 (`fa962f36`) the script throws `Pass -DatabaseUrl explicitly; there is no default database.` when it is missing.
- Output: `.tmp/backups/cip_YYYYMMDD_HHMMSS.dump`

The script prints the database, host and port, never the address with its password. A URL it cannot
read is refused without being shown. The password reaches the PostgreSQL programs through their
environment (`PGPASSWORD`), not as an argument, so it is in no error text and no process list. The dump
is written as `<name>.dump.partial` and gets its name only when `pg_dump` succeeded. A dump that
the nightly run cannot read back is renamed to `.unverified`; it never counts as a backup and is not
deleted by the retention.

Never commit `*.dump` files.

### The login `cip_backup`

Use this login for the nightly backup and the restore test. It reads every table of `cip`, also where
row security hides rows from other logins (it is a member of `pg_read_all_data` and has `BYPASSRLS`,
which `pg_dump` needs), and it can change nothing there. It owns the database `cip_restore_smoke`, so
it can empty and fill that one. Checked on 30 Dec 2026: no table of `cip` it can write, none it cannot
read. Its password is only in the two user environment variables below, never in a file or a task.

## Restore smoke (disposable DB)

Preferred local path when role `cip` lacks `CREATEDB` (common on Windows installs):

```powershell
# 1) Backup
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ops/backup_cip.ps1 -DatabaseUrl "postgresql://<user>:<password>@127.0.0.1:5432/<db>"

# 2) Restore into an existing disposable DB owned by cip (default: cip_alembic_smoke)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ops/restore_cip_smoke.ps1 `
  -DumpPath .tmp/backups/<file>.dump `
  -SourceUrl "postgresql://<user>:<password>@127.0.0.1:5432/<source_db>"
```

The script:
1. Requires an explicit `-SourceUrl` and validates both URLs before connecting. Only plain
   `postgresql://` / `postgres://` URLs with one explicit host and one unencoded database path
   are supported. Query parameters are restricted to `sslmode`, `connect_timeout` and
   `application_name`; overrides such as `dbname`, `service`, `host`, `hostaddr`, `port`,
   `user`, `options`, encoded parameter names, and keyword connection strings are refused.
2. Refuses targets `cip`, `cip_test`, `postgres`, `template0`, `template1` and the source
   database, even if the source name looks disposable. Other target names must contain
   `restore`, `smoke`, `scratch` or `disposable`.
3. Reads `current_database()` from both connections and requires each actual identity to match
   its validated URL before wiping. The target identity is independently checked against the
   protected names and source.
4. Drops and recreates the target's public schema, then runs `pg_restore --exit-on-error`.
   Every native command, including identity and verification queries, must exit zero.
5. Checks product/job counts, the Alembic revision and the source product count, and compares the
   copy with the source: the number of tables, and the rows in `dim_product`, `cpor_case` and
   `cpor_payment_evidence`. A difference is a note, because the source may have changed since the
   dump. A table that is missing or empty in the copy and has rows in the source is a failure, also
   when one of those three counts is zero, and the message names it. Only after all checks succeed does the script print `RESTORE_SMOKE_OK`,
   return its result and exit zero.

The nightly caller requires **both exit code zero and a complete result for its target**. The result
is an object (`Kind`, `Database`, counts, notes) that the script returns, not a line of text. The
backup script returns the path of its dump the same way. Until 29 Dec 2026 the caller searched the
printed text; Windows PowerShell 5.1 breaks printed lines at the window width, so a good restore was
recorded as failed when the line was longer than the window. PowerShell 7 does not do that.
A failure remains retryable on the next run; a refused target is also written as failed restore
status, so an older successful record cannot hide the refusal.

Optional alternate (needs a role with `CREATEDB`, via env `CIP_PG_ADMIN_URL`): create a fresh DB then restore — keep that for hosting topologies later.

**Do not** point `-TargetUrl` at live `cip`.

## Nightly schedule, retention and restore tests (Wave 3 Phase C)

`scripts/ops/nightly_backup_cip.ps1` runs `backup_cip.ps1`, checks the dump with `pg_restore --list`, prunes old dumps, and every 7 days restores the new dump into a disposable database with `restore_cip_smoke.ps1`.

- **Files too:** after the dump, whether it worked or not, `backup_files.ps1` copies the settings and the uploaded files. See "The settings and the uploaded files" below.
- **Where:** dumps go to `%LOCALAPPDATA%\CIP\backups\cip_YYYYMMDD_HHMMSS.dump`. The log is `nightly_backup.log` in the same folder.
- **Source:** the URL must name the database `cip` (`-SourceDatabase`). Another one is a recorded failure, and no dump is made.
- **Disk space:** before the dump, free space must cover the newest dump plus 5 GB (`-FreeSpaceMarginGB`). If not, the run is recorded as failed with the figures, no dump is made and nothing is deleted. When the free space cannot be read (a network folder) the run goes on and says so in the log.
- **Time limit:** two hours. On 29 Dec 2026 a dump of 4.1 GB took 7 min 6 s and the restore 8 min 2 s, 15 min 8 s in all, so the limit is about eight times the run.
- **Laptop:** the task starts and keeps running on battery, and starts as soon as it can after a missed time.
- **Retention:** the newest 14 daily dumps, plus the newest dump of each of the newest 8 ISO weeks. Only files with that exact name are ever deleted, and the newest dump is always kept. Change this with `-KeepDaily` and `-KeepWeekly`.
- **Failure visibility:**
  - `last_backup.json`, `last_files.json` and `last_restore.json` in that folder. The file copy has its own result: when it fails, a database backup that worked stays "ok";
  - the exit code, which shows in Task Scheduler's "Last Run Result" (0 means all ok);
  - `/admin/ops`, which shows a Backups card (`GET /admin/ops/overview` `health.backups`). A backup older than 26 hours, or a restore test older than 8 days, shows as stale. A recorded failure shows as failed.
- **Secrets:** the database URLs are read from the user environment variables `CIP_BACKUP_DATABASE_URL` (the database to back up) and `CIP_RESTORE_SMOKE_URL` (a disposable database, never `cip`; the nightly script refuses any target whose database name does not contain `restore`, `smoke`, `scratch` or `disposable`, and always refuses `cip`, `cip_test`, `postgres` and the backed-up database), so no password is written into the task.
- **Plan without changes:** `.\scripts\ops\nightly_backup_cip.ps1 -PlanOnly` prints what it would back up, prune and restore.

One-time operator setup (Warren; not done by agents):

```powershell
[Environment]::SetEnvironmentVariable('CIP_BACKUP_DATABASE_URL', 'postgresql://cip_backup:<password>@127.0.0.1:5432/cip', 'User')
[Environment]::SetEnvironmentVariable('CIP_RESTORE_SMOKE_URL', 'postgresql://cip_backup:<password>@127.0.0.1:5432/cip_restore_smoke', 'User')
.\scripts\ops\install_backup_task.ps1            # prints the task
.\scripts\ops\install_backup_task.ps1 -Register  # creates "CIP nightly backup", daily 02:30
```

If the API does not run as the same Windows user, set `CIP_OPS_STATE_DIR` to the folder holding `always-on\` and `backups\`, so `/admin/ops` can read the status files.

## The settings and the uploaded files (30 Dec 2026)

The settings of the app and the uploaded files are not in the database and not in git. They are in
`apps\api\storage\uploads` of the main folder: `tenant_profiles\default.json` holds what the Settings
screen saves, the rest are the uploaded files (10,313 files, 3.1 GB on 30 Dec 2026). **That folder is live
data. Never copy a test folder over it.**

| Copy | Where, in `%LOCALAPPDATA%\CIP\backups` | Kept |
|---|---|---|
| Settings, every night | `settings\settings_YYYYMMDD_HHMMSS\` | as many days as the dumps: 14 daily and 8 weekly |
| Settings, before every save | beside the live file: `default.json.previous_YYYYMMDD_HHMMSS_ffffff` | the last 20 that differ |
| Uploaded files, new and changed ones, every night | `uploads\...`, the same folders as the original | always, also when the original is gone |
| The older copy of a file that changed | `uploads_replaced\<date of the run>\...` | always |

A file is new or changed when it has no copy, or another size, date or content than its copy. The contents of
all files are compared every night, which takes some minutes and also finds a copy that got damaged. Each copy
is compared with its original before it gets its name. A settings file that cannot be read is copied to a folder that
ends in `_unreadable`, counts as a failure, and never replaces a good copy. A file that cannot be copied (locked, for
example) does not stop the others; the run is then recorded as failed, with the number of files and the
first one. The copies are on the same disk as the originals: they help after a mistake, not after a lost disk.

**Put the settings back.** Look before you copy, and keep what is there now:

```powershell
$live = 'C:\Users\warren_eliason\channel-intelligence-platform\apps\api\storage\uploads\tenant_profiles'
Get-ChildItem $live                                             # the live file and the versions before each save
Get-ChildItem "$env:LOCALAPPDATA\CIP\backups\settings"          # one folder for each night
$from = '<the version you want, with its full path>'
Compare-Object (Get-Content "$live\default.json") (Get-Content $from)      # what would change
Copy-Item "$live\default.json" "$live\default.json.before_restore"        # keep what is there now
Copy-Item $from "$live\default.json"
```

The app reads the file again on every request. Only the names and measures of the query builder
(`semantic_overlay`) stay in memory: when those differ, restart the API. Check the Settings screen afterwards.

**Put uploaded files back.** This only adds what is missing and never replaces a file that exists:

```powershell
$from = "$env:LOCALAPPDATA\CIP\backups\uploads"
$to = 'C:\Users\warren_eliason\channel-intelligence-platform\apps\api\storage\uploads'
robocopy $from $to /E /XC /XN /XO /L     # shows what it would copy; run it again without /L to copy
```

For one file that was overwritten, take the copy from `uploads_replaced\<date>` and copy it by hand.

**Tests and test servers cannot change the live settings.** A server on any database but `cip` (or the hosted
`postgres`), or one that runs the code of another checkout, refuses to save them. The API tests refuse to
write, copy, move or delete a file in a settings folder of a checkout, and to move or delete a folder above it
(`tests/test_live_settings_guard.py`). A copy command typed in a shell
is not stopped by this.

## Full restore (destructive — explicit only)

1. Stop API / worker / web writers.
2. `pg_dump` a final safety copy of current `cip`.
3. As superuser: terminate backends → `DROP DATABASE cip` → `CREATE DATABASE cip OWNER cip`.
4. `pg_restore --no-owner --no-privileges -d postgresql://cip:cip@127.0.0.1:5432/cip <dump>`.
5. `alembic current` must match expected head; restart services; smoke login + Control tower.

## Monitoring hooks

- Liveness: `GET http://127.0.0.1:8001/health`
- Readiness: `GET http://127.0.0.1:8001/health/ready` (DB ping)
- Operator UI: `/admin/ops` shows failed import jobs, the readiness chip, and operations health: services from the supervisor's `status.json` (flapping means more than 5 launches in 30 min; a heartbeat older than 180 s is stale), nightly backups and restore tests, and expected weekly reports against the Monday-due rule. Due slots read `pending`; missing current-week tracking or invalid receipt evidence reads `untracked`. The current required period is the prior Mon-Sun week, as in `cst_d1.py`. An older slot cannot stand in for it. `ok` / "Every expected report has arrived" requires valid current-period tracking for every expected customer, no due/late/missing slots, and a newest receipt within the exact preceding 8 days (never in the future). Receipt age is rounded only for display.

## Review regression checks (no database)

- Pester, in Windows PowerShell 5.1 (`powershell.exe`), the shell of the task:
  `Invoke-Pester .\scripts\ops\nightly_backup_cip.Tests.ps1`,
  `Invoke-Pester .\scripts\ops\restore_cip_smoke.Tests.ps1` and
  `Invoke-Pester .\scripts\ops\nightly_backup_run.Tests.ps1`, and for the files
  `Invoke-Pester .\scripts\ops\backup_files.Tests.ps1`. `nightly_backup_run` runs the whole nightly script
  in windows of 80 and 120 characters with stand-ins for the PostgreSQL programs. 30 Dec 2026: 53, 33,
  23 and 18 passed. The added restore tests mock
  native commands and filesystem probes; they exercise identity mismatches and failures at
  every native step without restoring anything.
- Pytest: `tests/unit/test_ops_health.py` covers missing, pending, untracked and stale/future
  receipts, the exact window boundary, and the endpoint with a mocked session.
- Fix round 1 results: Pester nightly_backup_cip.Tests.ps1 37 passed and restore_cip_smoke.Tests.ps1 17 passed; cip_test 73 passed (ops logs/overview health/unit ops health and config tests); web tsc 0 and vitest administration 18 passed. No real backup, restore, scheduler registration or service restart was run.
- Scheduler installation, authorized real backup/restore proof, database-backed endpoint tests
  on `cip_test`, and browser verification remain required (BACKLOG-247).

## Proof log

| Date | Action | Result |
|------|--------|--------|
| 2026-08-08 | `backup_cip.ps1` → `.tmp/backups/cip_20260808_235826.dump` (~247 MB) | OK |
| 2026-08-08 | `restore_cip_smoke.ps1` → `cip_alembic_smoke` | `RESTORE_SMOKE_OK` dim_product=18177 import_job=257 alembic=`20260807_0010` |
| 2026-08-12 | `backup_cip.ps1` → `.tmp/backups/cip_20260812_124712.dump` (~259 MB) | OK |
| 2026-08-12 | `restore_cip_smoke.ps1` → `cip_alembic_smoke` | `RESTORE_SMOKE_OK` dim_product=18177 import_job=340 alembic=`20260812_0014` (parity with live cip) |
| 2026-08-14 | `backup_cip.ps1` → `.tmp/backups/cip_20260814_171118.dump` (~261 MB) | OK |
| 2026-08-14 | `restore_cip_smoke.ps1` → `cip_alembic_smoke` | `RESTORE_SMOKE_OK` dim_product=18177 import_job=341 alembic=`20260814_0016` (parity with live cip) |
| 2026-09-30 | Readable-table `pg_dump -Fc` as role `cip` after `current_database()=cip` → `.tmp/backups/cip_n0052_exclude_fx.dump` (123 tables, 129,416,904 bytes, dump 62.3s) | OK with a gap: `fx_daily_rate` and `fx_daily_rate_id_seq` omitted. Owner is `postgres`, `cip` has no SELECT, `reltuples=-1`. A GRANT on `cip` was not run. `backup_cip.ps1` still fails on `LOCK TABLE fx_daily_rate`. |
| 2026-09-30 | `restore_cip_smoke.ps1` → `cip_alembic_smoke` (restore 202.7s) | `RESTORE_SMOKE_OK database=cip_alembic_smoke dim_product=18177 import_job=589 alembic=20260906_0022 live_cip_dim_product=18177`. One ignored `pg_restore` error: gist exclusion on `customer_article_alias` because the table-only dump does not recreate extension `btree_gist`. |

The historical 2026-09-30 marker tolerated a restore error. It is not proof under the current
exit-code requirement and must not be used as the first successful scheduled restore.

### N-0052 measured (2026-09-30)

- **RPO:** last successful dump of the tables role `cip` can read. Dump window 62.3s. Target stays "last successful dump before risky ops". This proof is not a full-database dump.
- **RTO:** disposable restore of that dump took 202.7s. That is the data-restore portion. Stopping writers and restarting API/web is still inside the 30–90 min operator target.
- **Parity:** `dim_product` 18177 on the clone equals live `cip` 18177. Clone `import_job` 589, Alembic `20260906_0022`. Live `cip` was not written.

## Out of scope (deferred with hosting)

- Off-box / object-storage backup copies
- Continuous PITR / WAL archiving
- External error trackers (Sentry) — local ops page is the P2-5 bar

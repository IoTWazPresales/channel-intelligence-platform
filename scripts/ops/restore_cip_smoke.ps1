# Restore a cip dump into an existing disposable DB owned by cip, verify, optionally wipe.
# Preferred when the app role lacks CREATEDB (local Windows default).
#
# Safety (review round 1): this script wipes the target's public schema, so it does its own checks and
# does not rely on its caller. It refuses a target URL that is not a plain postgresql:// URL, one whose
# query string could change the database or connection target, cip, cip_test, postgres, the templates,
# the backed-up database (-SourceUrl) and any name that does not say it is disposable; and it asks the
# server for current_database() and re-checks that name before wiping anything.
#
# Success: every native step (current_database, schema wipe, pg_restore, the count queries) must exit 0.
# RESTORE_SMOKE_OK is printed only then, for a person to read. The caller reads the object the script
# returns (Kind 'cip-restore-smoke'), not the printed text. The script ends with exit 0; any failure
# throws (exit 1).
#
# The copy is compared with the source: a table that has rows in the source and is missing or empty in
# the copy is a failure. Other differences are notes, because the source can change after the dump.
param(
  [Parameter(Mandatory = $true)][string]$DumpPath,
  [string]$TargetUrl = "postgresql://cip:cip@127.0.0.1:5432/cip_alembic_smoke",
  [string]$PgBin = "C:\Program Files\PostgreSQL\18\bin",
  # The database the dump was taken from. Used to refuse restoring onto it and for the parity count.
  [Parameter(Mandatory = $true)][string]$SourceUrl,
  [switch]$SkipWipe
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "nightly_backup_lib.ps1")

if (-not (Test-Path $DumpPath)) { throw "Dump not found: $DumpPath" }

$refusal = Get-RestoreTargetRefusal -TargetUrl $TargetUrl -SourceUrl $SourceUrl
if ($refusal) { throw "Refusing to restore. $refusal" }
$urlDb = Get-EffectiveDatabaseName $TargetUrl

$psql = Join-Path $PgBin "psql.exe"
$pgRestore = Join-Path $PgBin "pg_restore.exe"
if (-not (Test-Path $psql)) { throw "psql not found at $psql" }
if (-not (Test-Path $pgRestore)) { throw "pg_restore not found at $pgRestore" }

function Invoke-PsqlScalar {
  # One psql query -> trimmed single value. Throws on a non-zero exit or an empty result.
  param([string]$Url, [string]$Sql, [string]$What)
  # Joined, not Out-String: that breaks a long line at the width of the window.
  $out = @(Invoke-PgProgram $psql $Url @('-v', 'ON_ERROR_STOP=1', '-tAc', $Sql)) -join "`n"
  if ($LASTEXITCODE -ne 0) { throw "$What failed (psql exit $LASTEXITCODE)" }
  $v = $out.Trim()
  if ([string]::IsNullOrWhiteSpace($v)) { throw "$What returned no value" }
  return $v
}

# Verify both actual identities before any destructive command. An unexpected proxy mapping must
# not let a disposable-looking source URL bypass the same-source protection.
$sourceDb = Invoke-PsqlScalar $SourceUrl "SELECT current_database();" "current_database() on the source"
if ($sourceDb.ToLowerInvariant() -ne (Get-EffectiveDatabaseName $SourceUrl)) {
  throw "Refusing to restore: the source server database does not match its URL."
}
$db = Invoke-PsqlScalar $TargetUrl "SELECT current_database();" "current_database() on the target"
if ($db.ToLowerInvariant() -ne $urlDb) { throw "Refusing to restore: the server connected to '$db' but the URL names '$urlDb'." }
$nameRefusal = Get-DisposableDatabaseNameRefusal -Database $db -SourceUrl $SourceUrl
if ($nameRefusal) { throw "Refusing to restore. Connected database: $nameRefusal" }

Write-Host "Target database=$db"
if (-not $SkipWipe) {
  Write-Host "Wiping public schema on $db"
  $global:LASTEXITCODE = $null
  Invoke-PgProgram $psql $TargetUrl @('-v', 'ON_ERROR_STOP=1', '-c', "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public AUTHORIZATION CURRENT_USER; GRANT ALL ON SCHEMA public TO CURRENT_USER; GRANT ALL ON SCHEMA public TO public;")
  if ($LASTEXITCODE -ne 0) { throw "Schema wipe failed (psql exit $LASTEXITCODE); the restore did not run." }
}

Write-Host "Restoring $DumpPath -> $db"
$global:LASTEXITCODE = $null
Invoke-PgProgram $pgRestore $TargetUrl @('--exit-on-error', '--no-owner', '--no-privileges', $DumpPath)
if ($LASTEXITCODE -ne 0) { throw "pg_restore failed (exit $LASTEXITCODE); the restored database is incomplete or has errors." }

$products = Invoke-PsqlScalar $TargetUrl "SELECT count(*) FROM dim_product;" "dim_product count"
$jobs = Invoke-PsqlScalar $TargetUrl "SELECT count(*) FROM import_job;" "import_job count"
$alembic = Invoke-PsqlScalar $TargetUrl "SELECT version_num FROM alembic_version LIMIT 1;" "alembic_version read"
$liveProducts = Invoke-PsqlScalar $SourceUrl "SELECT count(*) FROM dim_product;" "dim_product count on the source"

# A table has rows when one can be read. Only where row security could hide rows from this login (not from
# cip_backup) the size of the table's file decides.
$tablesSql = "SELECT string_agg(c.relname || ':' || (CASE WHEN row_security_active(c.oid) THEN pg_relation_size(c.oid) > 0 ELSE query_to_xml(format('SELECT EXISTS (SELECT 1 FROM %I.%I) AS r', n.nspname, c.relname), false, false, '')::text LIKE '%true%' END)::int, ',' ORDER BY c.relname) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r';"
$sourceTables = ConvertTo-TableMap (Invoke-PsqlScalar $SourceUrl $tablesSql "table list on the source") "table list on the source"
$copyTables = ConvertTo-TableMap (Invoke-PsqlScalar $TargetUrl $tablesSql "table list on the target") "table list on the target"
$tables = Compare-RestoredTables -Source $sourceTables -Copy $copyTables
if ($tables.Failures.Count) { throw "The restored copy is not complete. Tables $($tables.Failures -join '. Tables ')." }

# A table that is not in the copy has no rows here; one with rows in the source has stopped the script above.
$cases = "0"; $evidence = "0"
if ($copyTables.ContainsKey("cpor_case")) { $cases = Invoke-PsqlScalar $TargetUrl "SELECT count(*) FROM cpor_case;" "cpor_case count" }
$liveCases = Invoke-PsqlScalar $SourceUrl "SELECT count(*) FROM cpor_case;" "cpor_case count on the source"
if ($copyTables.ContainsKey("cpor_payment_evidence")) { $evidence = Invoke-PsqlScalar $TargetUrl "SELECT count(*) FROM cpor_payment_evidence;" "cpor_payment_evidence count" }
$liveEvidence = Invoke-PsqlScalar $SourceUrl "SELECT count(*) FROM cpor_payment_evidence;" "cpor_payment_evidence count on the source"
foreach ($n in @($products, $jobs, $liveProducts, $cases, $liveCases, $evidence, $liveEvidence)) { if ($n -notmatch '^\d+$') { throw "A count query returned '$n', not a number." } }
if ($alembic -notmatch '^\S+$') { throw "alembic_version returned '$alembic'." }

$notes = @($tables.Notes)
foreach ($c in @(@("dim_product", $products, $liveProducts), @("cpor_case", $cases, $liveCases), @("cpor_payment_evidence", $evidence, $liveEvidence))) {
  if ([long]$c[1] -eq 0 -and [long]$c[2] -gt 0) { throw "The restored copy is not complete. $($c[0]) is empty in the copy and has $($c[2]) rows in the source." }
  if ($c[1] -ne $c[2]) { $notes += "$($c[0]) has $($c[1]) rows in the copy and $($c[2]) in the source" }
}
Write-Host "RESTORE_SMOKE_OK database=$db dim_product=$products import_job=$jobs alembic=$alembic live_cip_dim_product=$liveProducts"
foreach ($note in $notes) { Write-Host "NOTE: $note (the source can change after the dump)." }
[pscustomobject]@{
  Kind = "cip-restore-smoke"; Database = $db; Alembic = $alembic
  Tables = [long]$copyTables.Count; SourceTables = [long]$sourceTables.Count
  DimProduct = [long]$products; SourceDimProduct = [long]$liveProducts; ImportJob = [long]$jobs
  CporCase = [long]$cases; SourceCporCase = [long]$liveCases
  PaymentEvidence = [long]$evidence; SourcePaymentEvidence = [long]$liveEvidence
  Notes = $notes
}
exit 0

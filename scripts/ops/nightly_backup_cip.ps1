# Nightly cip backup with verification, retention, status files and a periodic disposable restore
# (Wave 3 Phase C; docs/BACKUP_AND_DR.md). Meant to run from Windows Task Scheduler
# (scripts/ops/install_backup_task.ps1), but safe to run by hand.
#
# The database URL is read from an environment variable (default CIP_BACKUP_DATABASE_URL), so no
# password is written into the scheduled task. The restore target, also from an environment variable
# (default CIP_RESTORE_SMOKE_URL), must use a plain URL naming a disposable database.
# restore_cip_smoke.ps1 independently protects cip, cip_test, the source and actual server identities.
#
#   .\scripts\ops\nightly_backup_cip.ps1                       # backup, verify, prune, restore if due
#   .\scripts\ops\nightly_backup_cip.ps1 -NoRestore            # never restore on this run
#   .\scripts\ops\nightly_backup_cip.ps1 -PlanOnly             # print what would run and be pruned
#
# After the dump, whether it worked or not, backup_files.ps1 copies the settings and the uploaded files.
# Its result is separate: a failed file copy does not make a good database backup a failed one.
#
# Visible results: <OutDir>\last_backup.json, last_files.json and last_restore.json (read by GET /ops/overview),
# <OutDir>\nightly_backup.log, and the exit code (Task Scheduler "Last Run Result"): 0 = all ok.
param(
    [string]$DatabaseUrlEnv = 'CIP_BACKUP_DATABASE_URL',
    # The database that must be backed up. A URL that names another one is a recorded failure.
    [string]$SourceDatabase = 'cip',
    [string]$RestoreTargetUrlEnv = 'CIP_RESTORE_SMOKE_URL',
    [string]$OutDir = (Join-Path $env:LOCALAPPDATA 'CIP\backups'),
    # The folder with the live settings and the uploaded files. Only read.
    [string]$StorageDir = (Join-Path $PSScriptRoot '..\..\apps\api\storage\uploads'),
    [int]$KeepDaily = 14,
    [int]$KeepWeekly = 8,
    [int]$RestoreEveryDays = 7,
    [double]$FreeSpaceMarginGB = 5,
    [string]$PgBin = 'C:\Program Files\PostgreSQL\18\bin',
    [switch]$NoRestore,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'nightly_backup_lib.ps1')

$enc = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$logFile = Join-Path $OutDir 'nightly_backup.log'
$backupStatus = Join-Path $OutDir 'last_backup.json'
$restoreStatus = Join-Path $OutDir 'last_restore.json'
$filesStatus = Join-Path $OutDir 'last_files.json'

function Write-Log {
    param([string]$Msg)
    $line = '{0} {1}' -f (Get-Date).ToString('s'), (Hide-Password $Msg)
    Write-Host $line
    [System.IO.File]::AppendAllText($logFile, $line + "`r`n", $enc)
}

function Write-Json {
    param([string]$Path, $Obj)
    $tmp = "$Path.tmp"
    [System.IO.File]::WriteAllText($tmp, ($Obj | ConvertTo-Json -Depth 5), $enc)
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}

function Read-Json {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return $null }
    try { return (Get-Content $Path -Raw | ConvertFrom-Json) } catch { return $null }
}

$existing = @(Get-ChildItem -LiteralPath $OutDir -Filter 'cip_*.dump' -File -ErrorAction SilentlyContinue | ForEach-Object { $_.Name })
if ($PlanOnly) {
    Write-Host "PLAN ONLY. Out dir $OutDir; database URL from `$env:$DatabaseUrlEnv (set: $([bool][Environment]::GetEnvironmentVariable($DatabaseUrlEnv)))."
    Write-Host "  1. backup_cip.ps1 -> $OutDir, then pg_restore --list must read the dump"
    $wouldDelete = Select-DumpsToDelete -Names $existing -KeepDaily $KeepDaily -KeepWeekly $KeepWeekly
    Write-Host "  2. retention: keep $KeepDaily daily + $KeepWeekly weekly; of $($existing.Count) dumps now, would delete $(@($wouldDelete).Count): $(@($wouldDelete) -join ', ')"
    Write-Host "     the dump starts only when free disk space covers the newest dump plus $FreeSpaceMarginGB GB"
    Write-Host "  3. settings and uploaded files from $StorageDir (exists: $(Test-Path -LiteralPath $StorageDir)): a dated copy of the settings, and every new or changed file"
    $due = Test-RestoreDue (Read-Json $restoreStatus) (Get-Date) $RestoreEveryDays
    Write-Host "  4. disposable restore due: $due (every $RestoreEveryDays days; target from `$env:$RestoreTargetUrlEnv, set: $([bool][Environment]::GetEnvironmentVariable($RestoreTargetUrlEnv)))"
    exit 0
}

$record = [ordered]@{
    result = 'failed'; started = (Get-Date).ToString('s'); finished = $null; path = $null; bytes = $null
    verified = $false; pruned = @(); error = $null; restore = 'not run'
}
$exitCode = 0
try {
    $url = [Environment]::GetEnvironmentVariable($DatabaseUrlEnv)
    if ([string]::IsNullOrWhiteSpace($url)) { throw "environment variable $DatabaseUrlEnv is not set" }
    $named = (Get-PgUrlParts $url).Database
    if ($named -and $named -cne $SourceDatabase) { throw "$DatabaseUrlEnv names the database '$named', not '$SourceDatabase'. No dump was made." }
    # Before the dump, so a full disk is a plain recorded failure and not a broken dump file.
    $free = Get-FreeBytes $OutDir
    $newest = @($existing | Where-Object { Get-DumpStamp $_ } | Sort-Object -Descending | Select-Object -First 1)
    $newestBytes = if ($newest.Count) { (Get-Item -LiteralPath (Join-Path $OutDir $newest[0])).Length } else { 0 }
    if ($null -eq $free) { Write-Log "free disk space of $OutDir could not be read; the backup goes on" }
    elseif ($full = Get-FreeSpaceRefusal -FreeBytes $free -NewestDumpBytes $newestBytes -MarginGB $FreeSpaceMarginGB) { throw $full }
    Write-Log 'backup start'
    $out = & (Join-Path $PSScriptRoot 'backup_cip.ps1') -DatabaseUrl $url -OutDir $OutDir -PgBin $PgBin
    $made = Get-ScriptResult -Output $out -Kind 'cip-backup'
    $dump = if ($made) { $made.Path } else { $null }
    if (-not $dump -or -not (Test-Path -LiteralPath $dump)) { throw 'backup_cip.ps1 did not report a dump file' }
    $record.path = $dump
    $record.bytes = (Get-Item -LiteralPath $dump).Length
    if ($record.bytes -le 0) { throw "dump is empty: $dump" }

    $pgRestore = Join-Path $PgBin 'pg_restore.exe'
    if (-not (Test-Path $pgRestore)) { $c = Get-Command pg_restore -ErrorAction SilentlyContinue; if ($c) { $pgRestore = $c.Source } else { throw 'pg_restore not found' } }
    $listing = & $pgRestore --list $dump 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0 -or -not (Test-DumpListing $listing)) { throw "pg_restore --list could not read $dump" }
    $record.verified = $true

    $names = @(Get-ChildItem -LiteralPath $OutDir -Filter 'cip_*.dump' -File | ForEach-Object { $_.Name })
    foreach ($n in (Select-DumpsToDelete -Names $names -KeepDaily $KeepDaily -KeepWeekly $KeepWeekly)) {
        Remove-Item -LiteralPath (Join-Path $OutDir $n) -Force
        $record.pruned += $n
    }
    $record.result = 'ok'
    Write-Log "backup ok $dump bytes=$($record.bytes) pruned=$(@($record.pruned).Count)"
} catch {
    $record.error = Hide-Password "$_"
    $exitCode = 1
    Write-Log "BACKUP FAILED: $_"
    # A dump that could not be verified must not count as a backup in a later run (size, retention).
    if ($record.path -and -not $record.verified -and (Test-Path -LiteralPath $record.path)) {
        Move-Item -LiteralPath $record.path -Destination "$($record.path).unverified"
        $record.path = "$($record.path).unverified"
    }
}

$files = [ordered]@{ result = 'failed'; started = (Get-Date).ToString('s'); finished = $null; settings = $null; uploads = $null; contents_compared = $null; error = $null }
try {
    # Once a week the contents are compared as well; it reads every file twice.
    $last = Read-Json $filesStatus
    $compare = -not ($last -and $last.contents_compared) -or ((Get-Date) - [datetime]$last.contents_compared).TotalDays -ge 6.5
    if ($last) { $files.contents_compared = $last.contents_compared }
    Write-Log "file copy start contents_compared=$compare"
    $fout = & (Join-Path $PSScriptRoot 'backup_files.ps1') -StorageDir $StorageDir -OutDir $OutDir -KeepDaily $KeepDaily -KeepWeekly $KeepWeekly -FreeSpaceMarginGB $FreeSpaceMarginGB -CompareContents:$compare
    $copied = Get-ScriptResult -Output $fout -Kind 'cip-files'
    if (-not $copied) { throw 'backup_files.ps1 did not report a result' }
    $files.settings = $copied.Settings; $files.uploads = $copied.Uploads
    $problems = @()
    if ($copied.Settings.result -ne 'ok') { $problems += "Settings: $($copied.Settings.error)" }
    if ($compare -and $copied.Uploads.result -eq 'ok') { $files.contents_compared = $files.started }
    if ($copied.Uploads.result -ne 'ok') { $problems += "Uploaded files: $($copied.Uploads.error)" }
    if ($problems.Count) { throw ($problems -join ' ') }
    $files.result = 'ok'
    Write-Log "file copy ok settings=$($copied.Settings.path) uploads new=$($copied.Uploads.new) replaced=$($copied.Uploads.replaced) of $($copied.Uploads.files)"
} catch {
    $files.error = Hide-Password "$_"
    $exitCode = 1
    Write-Log "FILE COPY FAILED: $_"
}
$files.finished = (Get-Date).ToString('s')
try { Write-Json $filesStatus $files } catch {
    # The result of the database backup must still be recorded. The old file result goes stale and shows.
    $exitCode = 1
    Write-Log "RESULT OF THE FILE COPY NOT RECORDED: $_"
}

if ($record.result -eq 'ok' -and -not $NoRestore) {
    $last = Read-Json $restoreStatus
    $target = [Environment]::GetEnvironmentVariable($RestoreTargetUrlEnv)
    if ([string]::IsNullOrWhiteSpace($target)) {
        $record.restore = "not configured ($RestoreTargetUrlEnv unset)"
    } elseif ($refusal = (Get-RestoreTargetRefusal -TargetUrl $target -SourceUrl $url)) {
        # Review fix: never let the schedule wipe a real database (cip_test, the source, a URL whose
        # query string overrides the database, ...). The reason never contains the URL (password).
        $record.restore = "refused: $RestoreTargetUrlEnv is not a safe disposable restore target. $refusal"
        $exitCode = 1
        Write-Log "RESTORE REFUSED: $refusal"
        # Surface the refusal on the health card too; do not leave an older successful restore green.
        Write-Json $restoreStatus ([ordered]@{
            result = 'failed'; started = (Get-Date).ToString('s'); finished = (Get-Date).ToString('s')
            dump = $record.path; detail = $record.restore
        })
    } elseif (-not (Test-RestoreDue $last (Get-Date) $RestoreEveryDays)) {
        $record.restore = 'not due'
    } else {
        $r = [ordered]@{ result = 'failed'; started = (Get-Date).ToString('s'); finished = $null; dump = $record.path; detail = $null }
        try {
            Write-Log 'disposable restore start'
            # Review fix: good only with exit code 0 AND a complete result for the expected database. The
            # helper ends with an explicit exit 0 on success and throws on any failed native step, so a
            # missing or non-zero code means the restore did not complete.
            $global:LASTEXITCODE = $null
            $rout = & (Join-Path $PSScriptRoot 'restore_cip_smoke.ps1') -DumpPath $record.path -TargetUrl $target -SourceUrl $url -PgBin $PgBin
            $smokeExit = $LASTEXITCODE
            $ok = Test-RestoreSmokeResult -ExitCode $smokeExit -Output $rout -ExpectedDatabase (Get-EffectiveDatabaseName $target)
            if (-not $ok) { throw "restore_cip_smoke.ps1 did not succeed (exit code '$smokeExit'; it returned no complete result for the target database)" }
            $r.detail = $ok; $r.result = 'ok'
            Write-Log "restore ok: $($r.detail)"
        } catch {
            $r.detail = Hide-Password "$_"; $exitCode = 1
            Write-Log "RESTORE FAILED: $_"
        }
        $r.finished = (Get-Date).ToString('s')
        Write-Json $restoreStatus $r
        $record.restore = $r.result
    }
}

$record.finished = (Get-Date).ToString('s')
Write-Json $backupStatus $record
exit $exitCode
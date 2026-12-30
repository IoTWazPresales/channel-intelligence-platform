# Pure helpers for scripts/ops/nightly_backup_cip.ps1 (Wave 3 Phase C). No side effects, so
# scripts/ops/nightly_backup_cip.Tests.ps1 can check them without Postgres or the file system.

function Get-DumpStamp {
    # cip_YYYYMMDD_HHMMSS.dump (backup_cip.ps1's name) -> [datetime], or $null for any other name.
    param([string]$Name)
    if ($Name -match '^cip_(\d{8})_(\d{6})\.dump$') {
        return [datetime]::ParseExact($matches[1] + $matches[2], 'yyyyMMddHHmmss', [Globalization.CultureInfo]::InvariantCulture)
    }
    return $null
}

function Get-IsoWeekKey {
    param([datetime]$Date)
    $cal = [Globalization.CultureInfo]::InvariantCulture.Calendar
    # ISO 8601 week: shift to the Thursday of the same week, then take the year and week of that day.
    $dow = [int]$Date.DayOfWeek; if ($dow -eq 0) { $dow = 7 }
    $thu = $Date.Date.AddDays(4 - $dow)
    $week = $cal.GetWeekOfYear($thu, [Globalization.CalendarWeekRule]::FirstFourDayWeek, [DayOfWeek]::Monday)
    return ('{0}-W{1:D2}' -f $thu.Year, $week)
}

function Select-DumpsToDelete {
    # Keep the newest -KeepDaily dumps (one per calendar day, newest of that day) and the newest dump of
    # each of the newest -KeepWeekly ISO weeks. Everything else that matches the dump name is deleted.
    # Files with other names are never selected. The newest dump is always kept.
    param([string[]]$Names, [int]$KeepDaily = 14, [int]$KeepWeekly = 8)
    $dumps = @()
    foreach ($n in @($Names)) {
        $t = Get-DumpStamp $n
        if ($t) { $dumps += [pscustomobject]@{ Name = $n; At = $t } }
    }
    if ($dumps.Count -eq 0) { return ,@() }
    $sorted = @($dumps | Sort-Object At -Descending)
    $keep = @{}
    $keep[$sorted[0].Name] = $true
    $days = @{}
    foreach ($d in $sorted) {
        $k = $d.At.ToString('yyyy-MM-dd')
        if (-not $days.ContainsKey($k) -and $days.Count -lt $KeepDaily) { $days[$k] = $true; $keep[$d.Name] = $true }
    }
    $weeks = @{}
    foreach ($d in $sorted) {
        $k = Get-IsoWeekKey $d.At
        if (-not $weeks.ContainsKey($k) -and $weeks.Count -lt $KeepWeekly) { $weeks[$k] = $true; $keep[$d.Name] = $true }
    }
    $delete = @($sorted | Where-Object { -not $keep.ContainsKey($_.Name) } | ForEach-Object { $_.Name })
    return ,$delete
}

function Select-SettingsToDelete {
    # The same rule as for the dumps, for the dated settings folders (settings_YYYYMMDD_HHMMSS).
    param([string[]]$Names, [int]$KeepDaily = 14, [int]$KeepWeekly = 8)
    $asDumps = @(@($Names) | Where-Object { $_ -match '^settings_\d{8}_\d{6}$' } | ForEach-Object { $_ -replace '^settings_(.*)$', 'cip_$1.dump' })
    $delete = Select-DumpsToDelete -Names $asDumps -KeepDaily $KeepDaily -KeepWeekly $KeepWeekly
    return ,@(@($delete) | ForEach-Object { $_ -replace '^cip_(.*)\.dump$', 'settings_$1' })
}

function Test-RestoreDue {
    # A disposable restore is due when none was recorded, the last one failed, or it is older than -EveryDays.
    param($LastRestore, [datetime]$Now, [int]$EveryDays = 7)
    if (-not $LastRestore -or -not $LastRestore.finished) { return $true }
    if ($LastRestore.result -ne 'ok') { return $true }
    return (($Now - [datetime]$LastRestore.finished).TotalDays -ge $EveryDays)
}

function Test-DumpListing {
    # `pg_restore --list` output of a readable custom-format dump has a TOC header and at least one entry.
    param([string]$Text)
    if (-not $Text) { return $false }
    return ($Text -match '(?m)^;\s*Archive created at') -and ($Text -match '(?m)^\d+;\s')
}

# Both source and target use one restricted libpq URL grammar. Unsupported forms fail closed;
# reasons never echo URLs, credentials or untrusted query parameter names.
function Get-PgUrlParts {
    param([string]$Url)
    $r = [pscustomobject]@{ Ok = $false; Reason = $null; HostPort = $null; Database = $null; Query = @() }
    if ([string]::IsNullOrEmpty($Url)) { $r.Reason = 'the URL is empty'; return $r }
    if ($Url -match '[\s\x00-\x1f\x7f]') { $r.Reason = 'the URL contains whitespace or control characters'; return $r }
    if ($Url -cnotmatch '^postgres(ql)?://') { $r.Reason = 'it is not a plain postgresql:// or postgres:// URL (keyword=value strings and other forms are refused)'; return $r }
    if ($Url.Contains('#')) { $r.Reason = 'the URL contains a fragment or an unencoded #'; return $r }
    $rest = $Url.Substring($Url.IndexOf('://') + 3)
    $query = $null
    $q = $rest.IndexOf('?')
    if ($q -ge 0) { $query = $rest.Substring($q + 1); $rest = $rest.Substring(0, $q) }
    $slash = $rest.IndexOf('/')
    if ($slash -lt 0) { $r.Reason = 'the URL has no /database path'; return $r }
    $authority = $rest.Substring(0, $slash)
    $path = $rest.Substring($slash + 1)
    if (($authority.Length - $authority.Replace('@', '').Length) -gt 1) { $r.Reason = 'the URL has more than one @ in its authority'; return $r }
    # libpq repeats a token it cannot decode in its error text, and that token holds the password.
    if ($authority -match '%(?![0-9A-Fa-f]{2})|%00') { $r.Reason = 'the user name or password has a % that is not followed by two hex digits'; return $r }
    $hostPort = $authority.Substring($authority.LastIndexOf('@') + 1)
    if ($hostPort -notmatch '^(?:[A-Za-z0-9_.-]+|\[[0-9A-Fa-f:.]+\])(?::([0-9]{1,5}))?$') {
        $r.Reason = 'the URL host or port is not a plain single connection target'; return $r
    }
    if ($matches[1] -and ([int]$matches[1] -lt 1 -or [int]$matches[1] -gt 65535)) {
        $r.Reason = 'the URL port is outside 1..65535'; return $r
    }
    if ($path.Contains('%')) { $r.Reason = 'the database name is percent-encoded and could decode to a different database'; return $r }
    if ($path -cnotmatch '^[A-Za-z0-9_-]{1,63}$') {
        $r.Reason = 'the database must be one plain path segment (letters, digits, underscore or hyphen)'; return $r
    }
    if ($null -ne $query) {
        $seen = @{}
        foreach ($pair in @($query -split '&')) {
            $kv = $pair -split '=', 2
            $key = $kv[0]
            if (@('sslmode', 'connect_timeout', 'application_name') -cnotcontains $key) {
                $r.Reason = 'query parameter is not allowed (only sslmode, connect_timeout and application_name)'; return $r
            }
            if ($kv.Count -ne 2 -or $seen.ContainsKey($key)) {
                $r.Reason = 'query parameter is valueless or repeated'; return $r
            }
            $seen[$key] = $true
        }
        $r.Query = @($query -split '&')
    }
    $r.HostPort = $hostPort
    $r.Database = $path
    $r.Ok = $true
    return $r
}

function Get-RestoreTargetRefusal {
    # $null only when both URLs are supported and the disposable target differs from the source.
    param([string]$TargetUrl, [string]$SourceUrl)
    $p = Get-PgUrlParts $TargetUrl
    if (-not $p.Ok) { return "target refused: $($p.Reason)" }
    $refusal = Get-DisposableDatabaseNameRefusal -Database $p.Database -SourceUrl $SourceUrl
    if ($refusal) { return "target refused: $refusal" }
    return $null
}

function Get-EffectiveDatabaseName {
    # No partial interpretation of source overrides: the same URL grammar applies to both.
    param([string]$Url)
    $p = Get-PgUrlParts $Url
    if (-not $p.Ok) { return $null }
    return $p.Database.ToLowerInvariant()
}

function Get-DisposableDatabaseNameRefusal {
    # Shared by URL validation and the standalone helper's actual current_database() check.
    param([string]$Database, [string]$SourceUrl)
    if ([string]::IsNullOrWhiteSpace($Database)) { return 'the database name is empty' }
    $name = $Database.Trim().ToLowerInvariant()
    if (@('cip', 'cip_test', 'postgres', 'template0', 'template1') -contains $name) { return "'$name' is a protected database (cip, cip_test, postgres and the templates are never restored onto)" }
    if ([string]::IsNullOrWhiteSpace($SourceUrl)) { return 'the source URL is required to protect the backed-up database' }
    $src = Get-EffectiveDatabaseName $SourceUrl
    if (-not $src) { return 'the backed-up database could not be read from the source URL, so the target cannot be shown to differ from it' }
    if ($name -eq $src) { return "'$name' is the database being backed up" }
    if ($name -notmatch 'restore|smoke|scratch|disposable') { return "'$name' does not say it is disposable (name must contain restore, smoke, scratch or disposable)" }
    return $null
}

function Get-DatabaseName {
    param([string]$Url)
    return (Get-EffectiveDatabaseName $Url)
}

function Test-DisposableRestoreTarget {
    param([string]$TargetUrl, [string]$SourceUrl)
    return ($null -eq (Get-RestoreTargetRefusal -TargetUrl $TargetUrl -SourceUrl $SourceUrl))
}

# backup_cip.ps1 and restore_cip_smoke.ps1 return their result as an object with a Kind, beside whatever
# they print. Windows PowerShell 5.1 breaks captured text at the width of the window (80, or 120 without
# one), so a long printed line cannot be read back reliably.
function Get-ScriptResult {
    # The one result object of -Kind among everything a script returned; $null when there is none or more.
    param([object[]]$Output, [string]$Kind)
    $found = @(@($Output) | Where-Object { $_ -is [psobject] -and $_.PSObject.Properties['Kind'] -and $_.Kind -eq $Kind })
    if ($found.Count -ne 1) { return $null }
    return $found[0]
}

function Test-RestoreSmokeResult {
    # Both exit zero and a complete result for the expected target are required. Returns a summary line.
    param($ExitCode, [object[]]$Output, [string]$ExpectedDatabase)
    if ($null -eq $ExitCode -or $ExitCode -ne 0) { return $null }
    if ([string]::IsNullOrWhiteSpace($ExpectedDatabase)) { return $null }
    $r = Get-ScriptResult -Output $Output -Kind 'cip-restore-smoke'
    if ($null -eq $r) { return $null }
    $counts = @('Tables', 'SourceTables', 'DimProduct', 'SourceDimProduct', 'ImportJob', 'CporCase', 'SourceCporCase', 'PaymentEvidence', 'SourcePaymentEvidence')
    foreach ($name in $counts) {
        $p = $r.PSObject.Properties[$name]
        if (-not $p -or $p.Value -isnot [long] -or $p.Value -lt 0) { return $null }
    }
    if (-not $r.PSObject.Properties['Alembic'] -or "$($r.Alembic)" -notmatch '^\S+$') { return $null }
    if (-not $r.PSObject.Properties['Database'] -or "$($r.Database)" -ne $ExpectedDatabase) { return $null }
    $line = "database=$($r.Database) alembic=$($r.Alembic) tables=$($r.Tables)/$($r.SourceTables) dim_product=$($r.DimProduct)/$($r.SourceDimProduct) import_job=$($r.ImportJob) cpor_case=$($r.CporCase)/$($r.SourceCporCase) cpor_payment_evidence=$($r.PaymentEvidence)/$($r.SourcePaymentEvidence) (copy/source)"
    foreach ($note in @($r.Notes)) { if ($note) { $line += "; NOTE: $note" } }
    return $line
}

function ConvertTo-TableMap {
    # 'a:1,b:0' (table:has rows) -> @{ a = $true; b = $false }. Throws on anything else.
    param([string]$Text, [string]$What)
    $map = @{}
    foreach ($item in ($Text -split ',')) {
        if ($item -notmatch '^([^:,]+):([01])$') { throw "$What returned text that is not a table list." }
        $map[$matches[1]] = ($matches[2] -eq '1')
    }
    return $map
}

function Compare-RestoredTables {
    # A table that has rows in the source and is missing or empty in the copy is a failure. Any other
    # difference is a note: the source can change after the dump.
    param([hashtable]$Source, [hashtable]$Copy)
    $missing = @(); $empty = @(); $notes = @()
    foreach ($t in ($Source.Keys | Sort-Object)) {
        if (-not $Source[$t]) { continue }
        if (-not $Copy.ContainsKey($t)) { $missing += $t } elseif (-not $Copy[$t]) { $empty += $t }
    }
    $failures = @()
    if ($missing.Count) { $failures += "missing from the copy, with rows in the source: $($missing -join ', ')" }
    if ($empty.Count) { $failures += "empty in the copy, with rows in the source: $($empty -join ', ')" }
    if ($Source.Count -ne $Copy.Count) { $notes += "the copy has $($Copy.Count) tables, the source $($Source.Count)" }
    return [pscustomobject]@{ Failures = $failures; Notes = $notes }
}

function Get-PgDisplayName {
    # What may be printed about a connection: the database and the server, never the user or password.
    param([string]$Url)
    $p = Get-PgUrlParts $Url
    if (-not $p.Ok) { return 'a database whose URL is not supported' }
    return "database $($p.Database) on $($p.HostPort)"
}

function Split-PgPassword {
    # The URL without its password, and the password itself ($null when the URL has none).
    param([string]$Url)
    if ($Url -notmatch '^(postgres(?:ql)?://[^:/@]*):([^@/]*)(@.*)$') { return [pscustomobject]@{ Url = $Url; Password = $null } }
    return [pscustomobject]@{ Url = $matches[1] + $matches[3]; Password = [Uri]::UnescapeDataString($matches[2]) }
}

function Invoke-PgProgram {
    # Runs pg_dump, pg_restore or psql against -Url. The password goes in the environment of the program,
    # so it is in no error text and no process list. The caller checks $LASTEXITCODE.
    param($Program, [string]$Url, [string[]]$Arguments)
    $p = Split-PgPassword $Url
    $before = $env:PGPASSWORD
    $global:LASTEXITCODE = $null
    try {
        if ($null -ne $p.Password) { $env:PGPASSWORD = $p.Password }
        & $Program -d $p.Url @Arguments
    } finally { $env:PGPASSWORD = $before }
}

function Hide-Password {
    # Text safe to log: the password of any connection URL or password= setting in it is replaced.
    param([string]$Text)
    $t = [regex]::Replace("$Text", '(?i)(postgres(?:ql)?://[^:/@\s]*):\S*@', '$1:***@')
    return [regex]::Replace($t, "(?i)(password\s*=\s*)('[^']*'|[^\s&;]+)", '$1***')
}

function Get-FreeBytes {
    # Free bytes for the current user on the drive of -Path, or $null when it cannot be read (a network path).
    param([string]$Path)
    try { return ([System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($Path)))).AvailableFreeSpace } catch { return $null }
}

function Get-FreeSpaceRefusal {
    # $null when the next dump fits: free space must cover the newest dump plus the margin.
    param([long]$FreeBytes, [long]$NewestDumpBytes, [double]$MarginGB)
    $needed = $NewestDumpBytes + [long]($MarginGB * 1GB)
    if ($FreeBytes -ge $needed) { return $null }
    $inv = [Globalization.CultureInfo]::InvariantCulture
    $gb = { param($b) ($b / 1GB).ToString('0.0', $inv) + ' GB' }
    return "Not enough free disk space for the backup: $(& $gb $FreeBytes) free, $(& $gb $needed) needed (the newest dump is $(& $gb $NewestDumpBytes), plus $(& $gb ([long]($MarginGB * 1GB))) margin). No dump was made and nothing was deleted."
}

function New-BackupTaskSettings {
    # Starts and keeps running on battery, and starts as soon as possible after a missed time. Two hours
    # is about eight times the run of 2026-12-29 (dump 4.1 GB in 7 minutes, restore in 8).
    return New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
}

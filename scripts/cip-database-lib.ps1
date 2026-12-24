# Which database the live stack must use, and whether it does (24 Dec 2026: a supervisor started from a shell
# pointed at cip_test ran the public API and worker on cip_test, because process variables override
# apps/api/.env). Used by cip-supervisor.ps1 and cip-deploy.ps1; tests in cip-database.Tests.ps1.
# Never returns or prints a URL: only names.

$script:InheritedSettingPatterns = @('DATABASE_URL*', 'REDIS_URL', 'CELERY_*', 'LOCAL_STORAGE_PATH', 'CIP_*')

function Clear-InheritedSettings {
    # Removes app settings from THIS process, so that every child reads apps/api/.env. Returns the names removed.
    $names = @([Environment]::GetEnvironmentVariables('Process').Keys | Where-Object {
        $n = [string]$_
        @($script:InheritedSettingPatterns | Where-Object { $n -like $_ }).Count -gt 0
    } | Sort-Object)
    foreach ($n in $names) { [Environment]::SetEnvironmentVariable($n, $null, 'Process') }
    return $names
}

function Get-DatabaseNameFromUrl {
    # Plain string steps, so an unescaped character in a password cannot make a URI parser throw (and echo it).
    param([string]$Url)
    if (-not $Url) { return $null }
    $scheme = $Url.IndexOf('://')
    if ($scheme -lt 0) { return $null }
    $rest = $Url.Substring($scheme + 3)
    $rest = $rest.Substring($rest.LastIndexOf('@') + 1)
    $slash = $rest.IndexOf('/')
    if ($slash -lt 0) { return $null }
    $name = $rest.Substring($slash + 1).Split('?')[0].Split('#')[0]
    if (-not $name) { return $null }
    return [Uri]::UnescapeDataString($name)
}

function Get-EnvFileDatabase {
    # The one database apps/api/.env names. DATABASE_URL and DATABASE_URL_SYNC are required and must agree
    # (as must DATABASE_URL_SYNC_WRITABLE when set). Returns Name, or Name = $null and why in Problem.
    param([string]$EnvFile)
    $keys = @('DATABASE_URL', 'DATABASE_URL_SYNC', 'DATABASE_URL_SYNC_WRITABLE')
    $urls = @{}
    try { $lines = @(Get-Content -LiteralPath $EnvFile -ErrorAction Stop) } catch {
        return [pscustomobject]@{ Name = $null; Problem = 'apps/api/.env cannot be read' }
    }
    foreach ($line in $lines) {
        $t = $line.Trim()
        if ($t.StartsWith('export ')) { $t = $t.Substring(7).Trim() }
        $eq = $t.IndexOf('=')
        if ($eq -lt 1 -or $t.StartsWith('#')) { continue }
        $key = $t.Substring(0, $eq).Trim().ToUpperInvariant()
        if ($keys -notcontains $key) { continue }
        $v = $t.Substring($eq + 1).Trim()
        if ($v.Length -gt 1 -and ($v[0] -eq '"' -or $v[0] -eq "'") -and $v.IndexOf($v[0], 1) -gt 0) {
            $v = $v.Substring(1, $v.IndexOf($v[0], 1) - 1)
        } else {
            $hash = $v.IndexOf(' #')
            if ($hash -ge 0) { $v = $v.Substring(0, $hash).Trim() }
        }
        $urls[$key] = $v   # the last line wins, as in python-dotenv
    }
    $names = @()
    foreach ($key in $keys) {
        if ($key -eq 'DATABASE_URL_SYNC_WRITABLE' -and -not $urls[$key]) { continue }
        $n = Get-DatabaseNameFromUrl $urls[$key]
        if (-not $n) { return [pscustomobject]@{ Name = $null; Problem = "apps/api/.env names no database in $key" } }
        $names += $n
    }
    foreach ($n in $names) {
        if ($n -cne $names[0]) {
            return [pscustomobject]@{ Name = $null; Problem = "apps/api/.env names different databases ($($names -join ', '))" }
        }
    }
    return [pscustomobject]@{ Name = $names[0]; Problem = $null }
}

function Get-DatabaseProblem {
    # $null when Actual is the database .env names, or when Actual is not known and -RequireKnown is not given.
    # Names are compared case-sensitively, as Postgres does.
    param($Expected, [string]$Actual, [string]$What, [switch]$RequireKnown)
    if (-not $Expected.Name) { return $Expected.Problem }
    if (-not $Actual) {
        if ($RequireKnown) { return "$What database is not known, expected $($Expected.Name)" }
        return $null
    }
    if ($Actual -cne $Expected.Name) { return "WRONG DATABASE: $What uses $Actual, apps/api/.env names $($Expected.Name)" }
    return $null
}

function Get-ReadyDatabase {
    # Database name from the body of /health/ready; $null when the body does not carry one.
    param([string]$Body)
    if (-not $Body) { return $null }
    try { $name = ($Body | ConvertFrom-Json).database } catch { return $null }
    if ($name) { return [string]$name }
    return $null
}

function Select-WorkerDatabase {
    # Database reported by the heartbeat (python -m app.worker.liveness_check) of one of these worker pids.
    param([string]$Json, [int[]]$WorkerPids)
    foreach ($line in @($Json -split "`r?`n" | Where-Object { $_.Trim().StartsWith('{') })) {
        try { $parsed = $line | ConvertFrom-Json } catch { continue }
        foreach ($beat in @($parsed.beats)) {
            if ($beat -and $null -ne $beat.pid -and $WorkerPids -contains [int]$beat.pid -and $beat.database) { return [string]$beat.database }
        }
    }
    return $null
}

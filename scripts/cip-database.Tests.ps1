# Pester 3 tests: the live stack uses the database apps/api/.env names, whatever shell started it.
#   Invoke-Pester .\scripts\cip-database.Tests.ps1
# Nothing here contacts the live stack, a database or Redis. Supervisor functions are taken from the script's
# syntax tree and run with stand-ins, because running cip-supervisor.ps1 itself starts its main loop.
. (Join-Path $PSScriptRoot 'cip-database-lib.ps1')

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$apiDir = Join-Path $repo 'apps\api'
$venvPython = Join-Path $apiDir '.venv\Scripts\python.exe'
$tokens = $null; $supErrors = $null; $depErrors = $null
$supAst = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'cip-supervisor.ps1'), [ref]$tokens, [ref]$supErrors)
$depAst = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'cip-deploy.ps1'), [ref]$tokens, [ref]$depErrors)

function Get-FunctionText {
    param($Ast, [string[]]$Names)
    foreach ($name in $Names) {
        $f = $Ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true)
        if (-not $f) { throw "function $name not found" }
        $f.Extent.Text
    }
}

function New-EnvFile {
    param([string[]]$Lines)
    $path = Join-Path $TestDrive ([guid]::NewGuid().ToString('N') + '.env')
    [System.IO.File]::WriteAllLines($path, $Lines)
    return $path
}

Describe 'Get-EnvFileDatabase' {
    It 'reads the name from both URLs, with quotes, comments, queries and odd passwords' {
        $f = New-EnvFile @('# DATABASE_URL=postgresql://u:p@h/old', 'DATABASE_URL="postgresql+asyncpg://u:p/w#x@h:5432/cip?ssl=1"', "export DATABASE_URL_SYNC = postgresql://u:p@h/cip # note")
        (Get-EnvFileDatabase $f).Name | Should Be 'cip'
    }
    It 'uses the last line of a repeated key' {
        (Get-EnvFileDatabase (New-EnvFile @('DATABASE_URL=a://h/one', 'DATABASE_URL=a://h/two', 'DATABASE_URL_SYNC=a://h/two'))).Name | Should Be 'two'
    }
    It 'names no database, and never shows a URL, when the keys disagree or one is missing or the file is' {
        $r = Get-EnvFileDatabase (New-EnvFile @('DATABASE_URL=a://u:secret@h/cip', 'DATABASE_URL_SYNC=a://u:secret@h/cip_test'))
        $r.Name | Should Be $null
        $r.Problem | Should Match 'different databases \(cip, cip_test\)'
        $r.Problem | Should Not Match 'secret'
        (Get-EnvFileDatabase (New-EnvFile @('DATABASE_URL=a://h/cip'))).Problem | Should Match 'DATABASE_URL_SYNC'
        (Get-EnvFileDatabase (Join-Path $TestDrive 'none.env')).Problem | Should Match 'cannot be read'
    }
}

Describe 'Get-DatabaseProblem and the readers' {
    $cip = [pscustomobject]@{ Name = 'cip'; Problem = $null }
    It 'reports a mismatch, accepts a match, and treats unknown as a problem only when asked' {
        Get-DatabaseProblem $cip 'cip' 'the API' | Should Be $null
        Get-DatabaseProblem $cip 'cip_test' 'the API' | Should Match 'WRONG DATABASE: the API uses cip_test'
        Get-DatabaseProblem $cip $null 'the API' | Should Be $null
        Get-DatabaseProblem $cip $null 'the API' -RequireKnown | Should Match 'not known'
        Get-DatabaseProblem ([pscustomobject]@{ Name = $null; Problem = 'bad env' }) 'cip' 'the API' | Should Be 'bad env'
    }
    It 'reads the API database and only the heartbeat of this worker' {
        Get-ReadyDatabase '{"status":"ready","database":"cip"}' | Should Be 'cip'
        Get-ReadyDatabase '{"status":"not_ready","database":null}' | Should Be $null
        Get-ReadyDatabase 'junk' | Should Be $null
        $json = "log`n" + '{"ok":true,"beats":[{"pid":7,"database":"cip_test"},{"pid":42,"database":"cip"}]}'
        Select-WorkerDatabase $json @(41, 42) | Should Be 'cip'
        Select-WorkerDatabase $json @(99) | Should Be $null
        Select-WorkerDatabase '{"ok":true,"beats":[{"pid":42,"database":null}]}' @(42) | Should Be $null
    }
}

Describe 'a supervisor started from a shell pointed at another database' {
    It 'clears inherited settings before it can start anything' {
        @($supErrors).Count | Should Be 0
        $clear = @($supAst.EndBlock.Statements | Where-Object { $_.Extent.Text -match '^\$DroppedSettings = @\(Clear-InheritedSettings\)' })
        $clear.Count | Should Be 1
        $loop = $supAst.Find({ param($n) $n -is [System.Management.Automation.Language.WhileStatementAst] -and $n.Condition.Extent.Text -eq '-not $exitRequested' }, $true)
        $clear[0].Extent.StartOffset | Should BeLessThan $loop.Extent.StartOffset
    }
    It "gives the API's and the worker's real settings the database in .env" {
        # A separate process stands in for the bad shell. It uses the supervisor's own Start-Component and the
        # app's own Settings; the child only prints names and opens no connection.
        $probe = Join-Path $TestDrive 'probe.py'
        [System.IO.File]::WriteAllText($probe, @'
import os
from sqlalchemy.engine import make_url
from app.core.config import get_settings
from app.db.sync_url import resolve_sync_engine_url
s = get_settings()
print("api=" + make_url(s.database_url).database, "worker=" + make_url(resolve_sync_engine_url(s)).database,
      "leaked=" + str("CIP_LEAK_TEST" in os.environ), "given=" + os.environ.get("CIP_GIVEN", ""))
'@)
        $child = Join-Path $TestDrive 'bad-shell.ps1'
        $out = Join-Path $TestDrive 'probe.out'
        $text = @(
            'param([switch]$Clean)'
            ". '$(Join-Path $PSScriptRoot 'cip-database-lib.ps1')'"
            'function New-LogPair { @{ Out = $OutFile; Err = "$OutFile.err" } }'
            'function Register-Launch {}; function Write-Log {}; function Set-State {}'
            (Get-FunctionText $supAst @('Start-Component'))
            "`$OutFile = '$out'"
            'if ($Clean) { [void](Clear-InheritedSettings) }'
            "`$env:PYTHONPATH = '$apiDir'"
            '$c = @{ Name = "probe"; Launches = @() }'
            "Start-Component `$c '$venvPython' @('$probe') '$apiDir' @{ CIP_GIVEN = '1' }"
            'Wait-Process -Id $c.Pid -Timeout 60 -ErrorAction SilentlyContinue'
        ) -join "`r`n"
        [System.IO.File]::WriteAllText($child, $text)
        $bad = @{ DATABASE_URL = 'postgresql+asyncpg://x:x@127.0.0.1:1/cip_test'; DATABASE_URL_SYNC = 'postgresql://x:x@127.0.0.1:1/cip_test'; CIP_LEAK_TEST = '1' }
        $saved = @{}
        foreach ($k in $bad.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k, 'Process'); [Environment]::SetEnvironmentVariable($k, $bad[$k], 'Process') }
        try {
            powershell.exe -NoProfile -ExecutionPolicy Bypass -File $child | Out-Null
            $before = "$(Get-Content $out -Raw)".Trim()
            powershell.exe -NoProfile -ExecutionPolicy Bypass -File $child -Clean | Out-Null
            $after = "$(Get-Content $out -Raw)".Trim()
        } finally {
            foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k], 'Process') }
        }
        $expected = (Get-EnvFileDatabase (Join-Path $apiDir '.env')).Name
        $before | Should Be 'api=cip_test worker=cip_test leaked=True given=1'   # the 23 Dec fault, reproduced
        $after | Should Be "api=$expected worker=$expected leaked=False given=1"
    }
}

Describe 'supervisor behaviour on a mismatch' {
    . ([scriptblock]::Create((Get-FunctionText $supAst @('New-Component', 'Set-State', 'Set-Healthy', 'Clear-Process', 'Get-LiveDatabaseProblem', 'Invoke-Api', 'Get-TunnelGate', 'Invoke-Tunnel', 'Write-Status')) -join "`n"))
    # Stand-ins for everything that would look at or touch the machine.
    function Write-Log { param($Message) }
    function Get-HttpStatus { param($Url, $TimeoutSec) if ($Url -like '*/auth/me') { 401 } else { 200 } }
    function Get-HttpResult { param($Url, [switch]$ReadBody) @{ Status = 200; Body = $script:readyBody } }
    function Test-CompAlive { param($Comp) $Comp.Name -eq 'api' }
    function Test-SessionMode { $true }
    function Get-AuthOpenEvidence { $null }
    function Get-NamedTunnels { param($All) if ($script:tunnelUp) { @{ ProcessId = 1 } } }
    function Get-QuickTunnels { param($All) }
    function Test-NamedTunnelWanted { $true }
    function Stop-AllTunnels { param($Why) $script:stopped = $Why; $script:tunnelUp = $false }
    function Start-Component { $script:started = $true }
    function Test-MayStart { param($Comp) $script:asked = $true; $false }
    function Format-Time { param($Value) }
    function Get-RecentLaunches { param($Comp) 0 }
    function Get-LinkHtml { param($Status) '' }
    function Write-TextFile { param($Path, $Text) if ($Path -eq 'status') { $script:statusText = $Text } }
    $envFile = New-EnvFile @('DATABASE_URL=a://h/cip', 'DATABASE_URL_SYNC=a://h/cip')
    $statusFile = 'status'; $linkFile = 'link'

    BeforeEach {
        $Components = [ordered]@{ worker = New-Component 'worker' 2 60; api = New-Component 'api' 3 90; tunnel = New-Component 'tunnel' 1 60 }
        $tunnel = @{ Hostname = 'h'; ClosedReason = $null }
        $script:readyBody = '{"database":"cip"}'; $script:tunnelUp = $true
        $script:stopped = $null; $script:started = $false; $script:asked = $false; $script:statusText = $null
    }

    It 'marks the API unhealthy, closes the tunnel and says so in status.json' {
        $script:readyBody = '{"database":"cip_test"}'
        Invoke-Api
        Invoke-Tunnel @()
        Write-Status
        $Components.api.State | Should Be 'unhealthy'
        $script:stopped | Should Match 'WRONG DATABASE: the API uses cip_test'
        $Components.tunnel.State | Should Be 'closed'
        $script:started | Should Be $false
        $s = $script:statusText | ConvertFrom-Json
        $s.database.expected | Should Be 'cip'
        $s.database.api | Should Be 'cip_test'
        $s.database.problem | Should Match 'WRONG DATABASE'
        $s.components.api.state | Should Be 'unhealthy'
    }
    It 'closes the tunnel when only the worker is on another database' {
        Invoke-Api
        $Components.worker.Database = 'cip_test'
        Invoke-Tunnel @()
        $Components.api.State | Should Be 'healthy'
        $script:stopped | Should Match 'the worker uses cip_test'
        $Components.tunnel.State | Should Be 'closed'
    }
    It 'keeps going, and lets the tunnel open, when both are right' {
        Invoke-Api
        $Components.worker.Database = 'cip'
        $script:tunnelUp = $false
        Get-TunnelGate | Should Be $null
        Invoke-Tunnel @()
        $Components.api.State | Should Be 'healthy'
        $Components.api.Detail | Should Match 'database cip$'
        $script:asked | Should Be $true
        $script:stopped | Should Be $null
    }
    It 'does not open the tunnel, or close an open one, while the API database is not known' {
        $script:readyBody = $null
        Invoke-Api
        Get-TunnelGate | Should Match 'not known'
        Get-LiveDatabaseProblem | Should Be $null
    }
}

Describe 'supervisor worker check' {
    . ([scriptblock]::Create((Get-FunctionText $supAst @('New-Component', 'Set-State', 'Set-Healthy', 'Clear-Process', 'Invoke-Worker')) -join "`n"))
    function Write-Log { param($Message) }
    function Find-Procs { param($All, $Name, $Contains) @{ ProcessId = 42 } }
    function Get-RootProcs { param($Found) $Found }
    function Test-CompAlive { param($Comp) $true }
    function Update-WorkerDatabase { param($Comp, $All) $Comp.Database = $script:workerDb }
    $envFile = New-EnvFile @('DATABASE_URL=a://h/cip', 'DATABASE_URL_SYNC=a://h/cip')
    foreach ($case in @(@('cip_test', 'unhealthy'), @('cip', 'healthy'))) {
        It "is $($case[1]) on $($case[0])" {
            $Components = [ordered]@{ redis = New-Component 'redis' 2 0; worker = New-Component 'worker' 2 60 }
            $Components.redis.State = 'healthy'
            $script:workerDb = $case[0]
            Invoke-Worker @()
            $Components.worker.State | Should Be $case[1]
        }
    }
}

Describe 'cip-deploy.ps1 fails on a mismatch' {
    . (Join-Path $PSScriptRoot 'cip-deploy-lib.ps1')
    # Run the real statements of the two database steps, taken from the deploy body.
    function Get-StepBlock {
        param([string]$Step)
        $body = $depAst.Find({ param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$deployBody' }, $true)
        $stmts = @($body.Right.Find({ param($n) $n -is [System.Management.Automation.Language.ScriptBlockExpressionAst] }, $true).ScriptBlock.EndBlock.Statements)
        $on = $false; $text = @()
        foreach ($s in $stmts) {
            if ($s.Extent.Text -match '^Set-DeployStep') { $on = $s.Extent.Text -eq "Set-DeployStep `$record '$Step'" }
            if ($on) { $text += $s.Extent.Text }
        }
        if (-not $text) { throw "step $Step not found" }
        return [scriptblock]::Create($text -join "`n")
    }
    function Stop-Deploy { param([string]$Why) Set-DeployFailure $record $Why; throw $Why }
    function Get-HttpBody { param($Url) $script:body }
    $savedApiDir = $apiDir
    $apiDir = Join-Path $TestDrive 'api'
    New-Item -ItemType Directory -Path $apiDir -Force | Out-Null
    [System.IO.File]::WriteAllLines((Join-Path $apiDir '.env'), @('DATABASE_URL=a://h/cip', 'DATABASE_URL_SYNC=a://h/cip'))
    $expectedDb = Get-EnvFileDatabase (Join-Path $apiDir '.env')
    $beat = [pscustomobject]@{ pid = 42 }

    foreach ($case in @(@('cip', $true), @('cip_test', $false), @('', $false))) {
        It "API on '$($case[0])': passes = $($case[1])" {
            $record = New-DeployRecord -Mode 'execute' -Branch 't'
            $script:body = '{"database":"' + $case[0] + '"}'
            Invoke-DeployGuarded -Record $record -Body (Get-StepBlock 'API database') -Save {} 6>$null | Should Be $case[1]
            if (-not $case[1]) { $record.failed_step | Should Be 'API database' }
        }
        It "worker on '$($case[0])': passes = $($case[1])" {
            $record = New-DeployRecord -Mode 'execute' -Branch 't'
            $lastOut = '{"ok":true,"beats":[{"pid":42,"database":"' + $case[0] + '"}]}'
            Invoke-DeployGuarded -Record $record -Body (Get-StepBlock 'worker database') -Save {} 6>$null | Should Be $case[1]
            if (-not $case[1]) { $record.failed_step | Should Be 'worker database' }
        }
    }
    $apiDir = $savedApiDir
}

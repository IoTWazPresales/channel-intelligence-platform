# Windows hook launcher. Cursor runs this as the right-hand side of
#   Get-Content -LiteralPath <temp.json> -Raw | & { $input | .cursor/hooks/eif_guard.ps1 }
# The payload stays in that temp file and on this process's pipeline. It is
# never placed on a command line. python.exe is started with CreateProcess
# (no cmd.exe), and the payload is written to python's stdin.
#
# cmd.exe is not used: an 8,191-character command line makes cmd exit 1, and
# CreateProcess itself raises spawn ENAMETOOLONG near 32,766 bytes. A .cmd
# hooks.json command forces PowerShell to start cmd.exe.
$ErrorActionPreference = 'Continue'

function Join-ProcessArgs {
    param([string[]]$Parts)
    ($Parts | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' '
}

function Resolve-GuardPython {
    # Get-Command does the same search in about 180 ms, on every tool call; it is
    # kept below for anything this plain walk over PATH does not find.
    foreach ($folder in ([string]$env:PATH).Split(';')) {
        $folder = $folder.Trim().Trim('"')
        try {
            if (-not $folder -or -not [IO.Path]::IsPathRooted($folder)) { continue }
            foreach ($ext in @('.com', '.exe', '.bat', '.cmd')) {
                $file = [IO.Path]::Combine($folder, 'python' + $ext)
                if ([IO.File]::Exists($file)) { return @{ Exe = $file; Prefix = @() } }
            }
        } catch { }
    }
    foreach ($name in @('python', 'py', 'python3')) {
        $cmd = Get-Command -Name $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source) {
            $prefix = @()
            if ($name -eq 'py') { $prefix = @('-3') }
            return @{ Exe = $cmd.Source; Prefix = $prefix }
        }
    }
    $rootPy = Join-Path $env:SystemRoot 'py.exe'
    if (Test-Path -LiteralPath $rootPy) {
        return @{ Exe = $rootPy; Prefix = @('-3') }
    }
    return $null
}

function Start-GuardProcess {
    param(
        [string]$Exe,
        [string[]]$ArgumentList,
        [string]$StdinText,
        [string]$WorkingDirectory
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = Join-ProcessArgs $ArgumentList
    $psi.WorkingDirectory = $WorkingDirectory
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $psi.EnvironmentVariables['EIF_HOOK_CHILD'] = '1'
    # Cursor allows this hook 30 s; the guard then answers for itself within 25 s.
    $psi.EnvironmentVariables['EIF_HOOK_HOST'] = 'cursor'
    # No child runs a git.exe or python.exe placed in the project root.
    $psi.EnvironmentVariables['NoDefaultCurrentDirectoryInExePath'] = '1'
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    try {
        $utf8 = New-Object System.Text.UTF8Encoding $false
        $bytes = $utf8.GetBytes([string]$StdinText)
        # One limit for the whole exchange: a child that never reads its input must not hold it.
        $clock = [System.Diagnostics.Stopwatch]::StartNew()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        $sent = $true
        if ($bytes.Length -gt 0) {
            $sent = $proc.StandardInput.BaseStream.WriteAsync($bytes, 0, $bytes.Length).Wait(27000)
        }
        if ($sent) { $proc.StandardInput.Close() }
        if (-not $sent -or -not $proc.WaitForExit([int][Math]::Max(100, 27500 - $clock.ElapsedMilliseconds))) {
            try { $proc.Kill() } catch { }
            return @{ ExitCode = 1; Stdout = ''; Stderr = 'timeout' }
        }
        [void]$proc.WaitForExit()
        return @{ ExitCode = $proc.ExitCode; Stdout = $outTask.Result; Stderr = $errTask.Result }
    } finally {
        $proc.Dispose()
    }
}

# One JSON object with the decision fields, matching the exit code. Checked here
# rather than in a second Python process, which cost as much as the guard's start.
# ConvertFrom-Json accepts more than JSON (NaN, bare words), so the text left
# after removing strings must also be plain JSON punctuation, numbers and literals.
function Test-GuardReply {
    param([string]$Text, [int]$Code)
    $body = $Text.Trim()
    if (-not $body.StartsWith('{') -or -not $body.EndsWith('}')) { return $false }
    $rest = [regex]::Replace($body, '"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"', '0')
    if ($rest -cnotmatch '^(?:[\[\]{}:,\s]|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)+$') { return $false }
    try { $reply = ConvertFrom-Json -InputObject $body -ErrorAction Stop } catch { return $false }
    if ($null -eq $reply -or $reply -is [array]) { return $false }
    if (@('allow', 'deny') -cnotcontains $reply.permission) { return $false }
    if (@('policy', 'harness_fault') -cnotcontains $reply.decision_kind) { return $false }
    if ($reply.reason_code -isnot [string] -or -not $reply.reason_code) { return $false }
    $blocked = ($reply.permission -ceq 'deny' -and $reply.decision_kind -ceq 'policy')
    return (($Code -eq 2) -eq $blocked)
}

function Write-LauncherDeny {
    param([string]$Code, [string]$Root)
    $logDir = Join-Path $Root '.eif'
    try {
        if (-not (Test-Path -LiteralPath $logDir)) {
            New-Item -ItemType Directory -Path $logDir -Force | Out-Null
        }
        $line = '{"decision_kind":"harness_fault","reason_code":"' + $Code + '","permission":"deny"}'
        Add-Content -LiteralPath (Join-Path $logDir 'hook-guard.log') -Value $line -Encoding ascii
    } catch {
        [Console]::Error.WriteLine('EIF harness fault HOOK_LOG_FAILURE: launcher could not write hook-guard.log')
    }
    [Console]::Error.WriteLine("EIF harness fault ${Code}: launcher could not obtain a valid permission decision")
    $json = '{"permission":"deny","decision_kind":"harness_fault","reason_code":"' + $Code + '","user_message":"' + $Code + ': guard launcher failed","agent_message":"EIF harness fault: launcher could not obtain a valid permission decision; repair before retrying"}'
    $bytes = [System.Text.Encoding]::ASCII.GetBytes($json + "`n")
    $stdout = [Console]::OpenStandardOutput()
    $stdout.Write($bytes, 0, $bytes.Length)
    $stdout.Flush()
}

$chunks = New-Object System.Collections.Generic.List[string]
foreach ($item in $input) {
    if ($null -ne $item) { [void]$chunks.Add([string]$item) }
}
if ($chunks.Count -gt 0) {
    $payload = [string]::Join("`n", $chunks.ToArray())
} elseif ([Console]::IsInputRedirected) {
    $payload = [Console]::In.ReadToEnd()
} else {
    $payload = ''
}

if ($env:CURSOR_PROJECT_DIR) { $eifRoot = $env:CURSOR_PROJECT_DIR } else { $eifRoot = (Get-Location).Path }
$scriptPath = [IO.Path]::Combine($PSScriptRoot, 'eif_guard.py')
$exitCode = 0
$emitting = $false

try {
    $python = Resolve-GuardPython
    if ($null -eq $python) {
        Write-LauncherDeny -Code 'HOOK_LAUNCHER_ERROR' -Root $eifRoot
    } else {
        $guardArgs = @()
        $guardArgs += $python.Prefix
        $guardArgs += @('-u', '-X', 'utf8', $scriptPath)
        $ran = Start-GuardProcess -Exe $python.Exe -ArgumentList $guardArgs -StdinText $payload -WorkingDirectory $eifRoot
        $rc = [int]$ran.ExitCode
        if ($rc -ne 0 -and $rc -ne 2) {
            if ($ran.Stderr) {
                Add-Content -LiteralPath (Join-Path $eifRoot '.eif\hook-guard.log') -Value ([string]$ran.Stderr) -Encoding utf8 -ErrorAction SilentlyContinue
            }
            Write-LauncherDeny -Code 'HOOK_INTERNAL_ERROR' -Root $eifRoot
        } elseif (-not (Test-GuardReply -Text ([string]$ran.Stdout) -Code $rc)) {
            Write-LauncherDeny -Code 'HOOK_INTERNAL_ERROR' -Root $eifRoot
        } else {
            $emitting = $true
            $bytes = (New-Object System.Text.UTF8Encoding $false).GetBytes([string]$ran.Stdout)
            $stdout = [Console]::OpenStandardOutput()
            $stdout.Write($bytes, 0, $bytes.Length)
            $stdout.Flush()
            $exitCode = $rc
        }
    }
} catch {
    if ($emitting) {
        [Console]::Error.WriteLine('EIF harness fault HOOK_EMIT_FAILURE: validated response could not be delivered')
        $exitCode = 1
    } else {
        Write-LauncherDeny -Code 'HOOK_LAUNCHER_ERROR' -Root $eifRoot
        $exitCode = 0
    }
}
exit $exitCode

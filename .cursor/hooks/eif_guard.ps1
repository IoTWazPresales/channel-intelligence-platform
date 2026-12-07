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
    if ($psi.EnvironmentVariables['EIF_HOOK_CHILD'] -ne $null -or $true) {
        $psi.EnvironmentVariables['EIF_HOOK_CHILD'] = '1'
    }
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    try {
        $utf8 = New-Object System.Text.UTF8Encoding $false
        $bytes = $utf8.GetBytes([string]$StdinText)
        if ($bytes.Length -gt 0) {
            $proc.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
        }
        $proc.StandardInput.Close()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(25000)) {
            try { $proc.Kill() } catch { }
            return @{ ExitCode = 1; Stdout = ''; Stderr = 'timeout' }
        }
        [void]$proc.WaitForExit()
        return @{ ExitCode = $proc.ExitCode; Stdout = $outTask.Result; Stderr = $errTask.Result }
    } finally {
        $proc.Dispose()
    }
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
$scriptPath = Join-Path $PSScriptRoot 'eif_guard.py'
$captureDir = $null
$exitCode = 0
$emitting = $false

try {
    $python = Resolve-GuardPython
    if ($null -eq $python) {
        Write-LauncherDeny -Code 'HOOK_LAUNCHER_ERROR' -Root $eifRoot
    } else {
        $captureDir = Join-Path (Join-Path (Join-Path $eifRoot '.eif') 'runtime\hook-launcher') ([guid]::NewGuid().ToString('n'))
        New-Item -ItemType Directory -Path $captureDir -Force | Out-Null
        $capture = Join-Path $captureDir 'response.json'
        $guardArgs = @()
        $guardArgs += $python.Prefix
        $guardArgs += @('-u', '-X', 'utf8', $scriptPath)
        $ran = Start-GuardProcess -Exe $python.Exe -ArgumentList $guardArgs -StdinText $payload -WorkingDirectory $eifRoot
        $rc = [int]$ran.ExitCode
        $utf8 = New-Object System.Text.UTF8Encoding $false
        [System.IO.File]::WriteAllText($capture, [string]$ran.Stdout, $utf8)
        if ($rc -ne 0 -and $rc -ne 2) {
            if ($ran.Stderr) {
                Add-Content -LiteralPath (Join-Path $eifRoot '.eif\hook-guard.log') -Value ([string]$ran.Stderr) -Encoding utf8 -ErrorAction SilentlyContinue
            }
            Write-LauncherDeny -Code 'HOOK_INTERNAL_ERROR' -Root $eifRoot
        } else {
            $validator = Join-Path $captureDir 'validate.py'
            Set-Content -LiteralPath $validator -Encoding ascii -Value @'
import json, sys
path, rc = sys.argv[1], int(sys.argv[2])
d = json.load(open(path, encoding="utf-8"))
valid = (
    isinstance(d, dict)
    and d.get("permission") in ("allow", "deny")
    and d.get("decision_kind") in ("policy", "harness_fault")
    and isinstance(d.get("reason_code"), str)
    and bool(d["reason_code"])
    and ((rc == 2) == (d["permission"] == "deny" and d["decision_kind"] == "policy"))
)
json.dumps(d, allow_nan=False)
sys.stdout.write("EIF_VALID\n" if valid else "INVALID\n")
'@
            $valid = $false
            for ($attempt = 1; $attempt -le 8; $attempt++) {
                if ($attempt -gt 1) { Start-Sleep -Milliseconds 50 }
                $checkArgs = @()
                $checkArgs += $python.Prefix
                $checkArgs += @('-u', '-X', 'utf8', '-I', '-B', $validator, $capture, "$rc")
                $checked = Start-GuardProcess -Exe $python.Exe -ArgumentList $checkArgs -StdinText '' -WorkingDirectory $eifRoot
                if ($checked.ExitCode -eq 0 -and ([string]$checked.Stdout).Trim() -eq 'EIF_VALID') {
                    $valid = $true
                    break
                }
            }
            if (-not $valid) {
                Write-LauncherDeny -Code 'HOOK_INTERNAL_ERROR' -Root $eifRoot
            } else {
                $emitting = $true
                $bytes = [System.IO.File]::ReadAllBytes($capture)
                $stdout = [Console]::OpenStandardOutput()
                $stdout.Write($bytes, 0, $bytes.Length)
                $stdout.Flush()
                $exitCode = $rc
            }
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
} finally {
    if ($captureDir -and (Test-Path -LiteralPath $captureDir)) {
        Remove-Item -LiteralPath $captureDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
exit $exitCode

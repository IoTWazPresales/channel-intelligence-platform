# Copies the live settings and the uploaded files beside the database dumps (docs/BACKUP_AND_DR.md).
# nightly_backup_cip.ps1 runs it after the dump; it is safe to run by hand. It only reads -StorageDir.
#
#   <OutDir>\settings\settings_YYYYMMDD_HHMMSS\   every night a full copy of the settings folder. As many
#                                                 days are kept as of the dumps.
#   <OutDir>\uploads\...                          the uploaded files. Only new and changed ones are copied:
#                                                 another size or date, or with -CompareContents another content.
#   <OutDir>\uploads_replaced\<stamp>\...         the copy that was there before a changed file was copied.
#
# A copy of an uploaded file is never deleted, also when the original is gone. Problems are collected and
# returned, so one locked file does not stop the others. Returns one object with Kind 'cip-files'.
param(
    [Parameter(Mandatory = $true)][string]$StorageDir,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [int]$KeepDaily = 14,
    [int]$KeepWeekly = 8,
    [double]$FreeSpaceMarginGB = 5,
    # Compare the contents of every uploaded file with its copy, not only the size and the date.
    [switch]$CompareContents
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'nightly_backup_lib.ps1')

$stamp = (Get-Date).ToString('yyyyMMdd_HHmmss')
$settings = [ordered]@{ result = 'failed'; path = $null; files = 0; pruned = @(); error = $null }
$uploads = [ordered]@{ result = 'failed'; files = 0; new = 0; replaced = 0; bytes = [long]0; failed = 0; contents_compared = [bool]$CompareContents; error = $null }

function Copy-Checked {
    # A half-written copy never gets the real name: it is written beside it and checked first.
    param([System.IO.FileInfo]$File, [string]$Target)
    $partial = "$Target.partial"
    New-Item -ItemType Directory -Path (Split-Path -Parent $Target) -Force | Out-Null
    try {
        Copy-Item -LiteralPath $File.FullName -Destination $partial -Force
        if ((Get-FileHash -LiteralPath $partial).Hash -ne (Get-FileHash -LiteralPath $File.FullName).Hash) { throw 'the copy is not the same as the file' }
    } catch {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
        throw
    }
    return $partial
}

try {
    if (-not (Test-Path -LiteralPath $StorageDir -PathType Container)) { throw "the folder of the uploaded files does not exist: $StorageDir" }
    $from = (Get-Item -LiteralPath $StorageDir).FullName.TrimEnd('\')
    $to = [System.IO.Path]::GetFullPath($OutDir).TrimEnd('\')
    if ("$to\".StartsWith("$from\", 'OrdinalIgnoreCase') -or "$from\".StartsWith("$to\", 'OrdinalIgnoreCase')) { throw "the backup folder and the folder of the uploaded files lie inside each other: $to and $from" }
} catch {
    $settings.error = $uploads.error = "$_"
    return [pscustomobject]@{ Kind = 'cip-files'; Settings = $settings; Uploads = $uploads }
}

# 1. The settings: small, so a full copy every night.
$made = $null
try {
    $source = Join-Path $from 'tenant_profiles'
    $live = @(Get-ChildItem -LiteralPath $source -Filter '*.json' -File)
    if ($live.Count -eq 0) { throw "there is no settings file in $source" }
    $root = Join-Path $to 'settings'
    $made = Join-Path $root "settings_$stamp"
    foreach ($f in @(Get-ChildItem -LiteralPath $source -Recurse -File -Force)) {
        $target = "$made.partial" + $f.FullName.Substring($source.Length)
        Move-Item -LiteralPath (Copy-Checked $f $target) -Destination $target
        $settings.files++
    }
    $bad = @(foreach ($f in $live) {
        $ok = $false
        try { $ok = $null -ne ([System.IO.File]::ReadAllText((Join-Path "$made.partial" $f.Name)) | ConvertFrom-Json) } catch { }
        if (-not $ok) { $f.Name }
    })
    # An unreadable file is kept too, under another name: it never counts as the copy of its day.
    if ($bad.Count) { $made = "${made}_unreadable" }
    Move-Item -LiteralPath (Join-Path $root "settings_$stamp.partial") -Destination $made
    $settings.path = $made
    if ($bad.Count) { throw "the settings file $($bad -join ', ') cannot be read as settings. It was copied as it is, and no older copy was deleted." }
    $names = @(Get-ChildItem -LiteralPath $root -Directory | ForEach-Object { $_.Name })
    foreach ($n in (Select-SettingsToDelete -Names $names -KeepDaily $KeepDaily -KeepWeekly $KeepWeekly)) {
        Remove-Item -LiteralPath (Join-Path $root $n) -Recurse -Force
        $settings.pruned += $n
    }
    $settings.result = 'ok'
} catch {
    $settings.error = "$_"
    if ($made -and (Test-Path -LiteralPath "$made.partial")) { Remove-Item -LiteralPath "$made.partial" -Recurse -Force }
}

# 2. The uploaded files: only what is new or changed.
try {
    $root = Join-Path $to 'uploads'
    $problems = New-Object System.Collections.Generic.List[string]
    $unread = @()
    $all = @(Get-ChildItem -LiteralPath $from -Recurse -File -Force -ErrorAction SilentlyContinue -ErrorVariable unread |
        Where-Object { -not $_.FullName.StartsWith("$from\tenant_profiles\", 'OrdinalIgnoreCase') })
    foreach ($e in @($unread)) { $problems.Add("$e") }
    $todo = @(foreach ($f in $all) {
        $copy = Get-Item -LiteralPath ($root + $f.FullName.Substring($from.Length)) -Force -ErrorAction SilentlyContinue
        if (-not $copy -or $copy.Length -ne $f.Length -or $copy.LastWriteTimeUtc -ne $f.LastWriteTimeUtc) { $f; continue }
        if (-not $CompareContents) { continue }
        try { $same = (Get-FileHash -LiteralPath $copy.FullName).Hash -eq (Get-FileHash -LiteralPath $f.FullName).Hash } catch { $same = $false }
        if (-not $same) { $f }
    })
    $uploads.files = $all.Count
    $needed = [long](($todo | Measure-Object -Property Length -Sum).Sum)
    $free = Get-FreeBytes $to
    if ($todo.Count -and $null -ne $free -and $free -lt ($needed + [long]($FreeSpaceMarginGB * 1GB))) {
        throw "not enough free disk space for the uploaded files: $([Math]::Round($free / 1GB, 1)) GB free, $([Math]::Round($needed / 1GB, 1)) GB to copy plus $FreeSpaceMarginGB GB margin. None was copied."
    }
    foreach ($f in $todo) {
        $rel = $f.FullName.Substring($from.Length)
        try {
            $target = $root + $rel
            $partial = Copy-Checked $f $target
            if (Test-Path -LiteralPath $target) {
                if ((Get-FileHash -LiteralPath $target).Hash -eq (Get-FileHash -LiteralPath $partial).Hash) {
                    # Only the date changed.
                    Move-Item -LiteralPath $partial -Destination $target -Force
                    continue
                }
                $before = (Join-Path $to "uploads_replaced\$stamp") + $rel
                New-Item -ItemType Directory -Path (Split-Path -Parent $before) -Force | Out-Null
                Move-Item -LiteralPath $target -Destination $before
                $uploads.replaced++
            } else { $uploads.new++ }
            Move-Item -LiteralPath $partial -Destination $target
            $uploads.bytes += $f.Length
        } catch { $problems.Add("$($rel.TrimStart('\')): $_") }
    }
    $uploads.failed = $problems.Count
    if ($problems.Count) { throw "$($problems.Count) of $($all.Count) uploaded files could not be copied. The first: $(@($problems)[0])" }
    $uploads.result = 'ok'
} catch { $uploads.error = "$_" }

return [pscustomobject]@{ Kind = 'cip-files'; Settings = $settings; Uploads = $uploads }

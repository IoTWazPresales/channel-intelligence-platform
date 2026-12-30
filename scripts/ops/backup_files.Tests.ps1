# Pester 3 tests for scripts/ops/backup_files.ps1, all in the test drive. No live folder is read or written.
#   Invoke-Pester .\scripts\ops\backup_files.Tests.ps1
. (Join-Path $PSScriptRoot 'nightly_backup_lib.ps1')
$script:Copy = Join-Path $PSScriptRoot 'backup_files.ps1'

function New-Store {
    $dir = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path "$dir\uploads\tenant_profiles", "$dir\uploads\imports\7", "$dir\backups" | Out-Null
    [IO.File]::WriteAllText("$dir\uploads\tenant_profiles\default.json", '{"currency_code": "ZAR"}')
    [IO.File]::WriteAllText("$dir\uploads\tenant_profiles\default.json.previous_20261230_174400_000001", '{}')
    [IO.File]::WriteAllText("$dir\uploads\imports\7\week [1] 'a'.csv", 'one')
    [IO.File]::WriteAllText("$dir\uploads\plan.xlsx", 'two')
    return $dir
}

function Invoke-Copy {
    param([string]$Dir, [double]$MarginGB = 0)
    return Get-ScriptResult -Kind 'cip-files' -Output (& $script:Copy -StorageDir "$Dir\uploads" -OutDir "$Dir\backups" -FreeSpaceMarginGB $MarginGB)
}

Describe 'the settings' {
    It 'get a dated copy with the kept earlier versions, every run' {
        $d = New-Store
        $r = Invoke-Copy $d
        $r.Settings.result | Should Be 'ok'
        $r.Settings.files | Should Be 2
        (Split-Path -Leaf $r.Settings.path) | Should Match '^settings_\d{8}_\d{6}$'
        [IO.File]::ReadAllText("$($r.Settings.path)\default.json") | Should Be '{"currency_code": "ZAR"}'
        Test-Path "$d\backups\uploads\tenant_profiles" | Should Be $false
    }
    It 'keep as many days as the dumps, and never delete other folders' {
        $d = New-Store
        $names = 1..90 | ForEach-Object { 'settings_{0}_023000' -f (Get-Date).AddDays(-$_).ToString('yyyyMMdd') }
        foreach ($n in $names + 'settings_by_hand') { New-Item -ItemType Directory -Path "$d\backups\settings\$n" | Out-Null }
        $r = Invoke-Copy $d
        $left = @(Get-ChildItem "$d\backups\settings" -Directory | ForEach-Object { $_.Name })
        $dumps = @($left | Where-Object { $_ -ne 'settings_by_hand' } | ForEach-Object { $_ -replace '^settings_(.*)$', 'cip_$1.dump' })
        $all = @($names + (Split-Path -Leaf $r.Settings.path) | ForEach-Object { $_ -replace '^settings_(.*)$', 'cip_$1.dump' })
        $gone = Select-DumpsToDelete -Names $all
        $dumps.Count | Should Be ($all.Count - @($gone).Count)
        @($r.Settings.pruned).Count | Should Be @($gone).Count
        $left -contains 'settings_by_hand' | Should Be $true
        $left -contains $names[12] | Should Be $true
    }
    It 'are a failure when the file cannot be read, and then no older copy is deleted' {
        $d = New-Store
        foreach ($k in 1..40) { New-Item -ItemType Directory -Path ("$d\backups\settings\settings_{0}_023000" -f (Get-Date).AddDays(-$k).ToString('yyyyMMdd')) | Out-Null }
        [IO.File]::WriteAllText("$d\uploads\tenant_profiles\default.json", '{"currency_code": "Z')
        $r = Invoke-Copy $d
        $r.Settings.result | Should Be 'failed'
        $r.Settings.error | Should Match 'default.json cannot be read as settings'
        $r.Uploads.result | Should Be 'ok'
        @(Get-ChildItem "$d\backups\settings" -Directory).Count | Should Be 41
        # The next good night does not take it for the newest copy of that day.
        $r.Settings.path | Should Match '_unreadable$'
        [IO.File]::WriteAllText("$d\uploads\tenant_profiles\default.json", '{"currency_code": "ZAR"}')
        (Invoke-Copy $d).Settings.result | Should Be 'ok'
        Test-Path "$($r.Settings.path)\default.json" | Should Be $true
        $left = @(Get-ChildItem "$d\backups\settings" -Directory | ForEach-Object { $_.Name })
        $left -contains ('settings_{0}_023000' -f (Get-Date).AddDays(-13).ToString('yyyyMMdd')) | Should Be $true
    }
}

Describe 'a settings file that is no list of settings' {
    foreach ($text in '42', '[1]', '[{}]', '"abc"', 'false', '') {
        It "is a failure: <$text>" {
            $d = New-Store
            [IO.File]::WriteAllText("$d\uploads\tenant_profiles\default.json", $text)
            $r = Invoke-Copy $d
            $r.Settings.result | Should Be 'failed'
            $r.Settings.path | Should Match '_unreadable$'
        }
    }
}

Describe 'the uploaded files' {
    It 'are copied once, and after that only what is new or changed' {
        $d = New-Store
        $r = Invoke-Copy $d
        "$($r.Uploads.result) $($r.Uploads.files) $($r.Uploads.new) $($r.Uploads.replaced)" | Should Be 'ok 2 2 0'
        [IO.File]::ReadAllText("$d\backups\uploads\imports\7\week [1] 'a'.csv") | Should Be 'one'
        $r = Invoke-Copy $d
        "$($r.Uploads.result) $($r.Uploads.files) $($r.Uploads.new) $($r.Uploads.replaced) $($r.Uploads.bytes)" | Should Be 'ok 2 0 0 0'
        [IO.File]::WriteAllText("$d\uploads\new.csv", 'three')
        (Invoke-Copy $d).Uploads.new | Should Be 1
    }
    It 'keep the older copy of a file that changed' {
        $d = New-Store
        Invoke-Copy $d | Out-Null
        [IO.File]::WriteAllText("$d\uploads\plan.xlsx", 'overwritten by mistake')
        $r = Invoke-Copy $d
        "$($r.Uploads.new) $($r.Uploads.replaced)" | Should Be '0 1'
        [IO.File]::ReadAllText("$d\backups\uploads\plan.xlsx") | Should Be 'overwritten by mistake'
        [IO.File]::ReadAllText((Get-ChildItem "$d\backups\uploads_replaced" -Recurse -Filter 'plan.xlsx').FullName) | Should Be 'two'
    }
    It 'are not kept twice when only their date changed' {
        $d = New-Store
        Invoke-Copy $d | Out-Null
        (Get-Item "$d\uploads\plan.xlsx").LastWriteTimeUtc = [datetime]'2026-01-02'
        $r = Invoke-Copy $d
        "$($r.Uploads.result) $($r.Uploads.new) $($r.Uploads.replaced)" | Should Be 'ok 0 0'
        Test-Path "$d\backups\uploads_replaced" | Should Be $false
        (Get-Item "$d\backups\uploads\plan.xlsx").LastWriteTimeUtc | Should Be ([datetime]'2026-01-02')
    }
    It 'with another content but the same size and date are copied' {
        $d = New-Store
        Invoke-Copy $d | Out-Null
        $date = (Get-Item "$d\uploads\plan.xlsx").LastWriteTimeUtc
        [IO.File]::WriteAllText("$d\uploads\plan.xlsx", 'TWO')
        (Get-Item "$d\uploads\plan.xlsx").LastWriteTimeUtc = $date
        $r = Invoke-Copy $d
        "$($r.Uploads.result) $($r.Uploads.new) $($r.Uploads.replaced)" | Should Be 'ok 0 1'
        [IO.File]::ReadAllText("$d\backups\uploads\plan.xlsx") | Should Be 'TWO'
        (Invoke-Copy $d).Uploads.replaced | Should Be 0
    }
    It 'stay in the backup when the original is gone' {
        $d = New-Store
        Invoke-Copy $d | Out-Null
        Remove-Item "$d\uploads\plan.xlsx"; Remove-Item "$d\uploads\imports" -Recurse
        $r = Invoke-Copy $d
        $r.Uploads.result | Should Be 'ok'
        Test-Path "$d\backups\uploads\plan.xlsx" | Should Be $true
        Test-Path -LiteralPath "$d\backups\uploads\imports\7\week [1] 'a'.csv" | Should Be $true
    }
    It 'are all tried when one is locked, and the run is a failure that names it' {
        $d = New-Store
        $lock = [IO.File]::Open("$d\uploads\imports\7\week [1] 'a'.csv", 'Open', 'Read', 'None')
        try { $r = Invoke-Copy $d } finally { $lock.Close() }
        $r.Settings.result | Should Be 'ok'
        $r.Uploads.result | Should Be 'failed'
        $r.Uploads.failed | Should Be 1
        $r.Uploads.error | Should Match '^1 of 2 uploaded files could not be copied\. The first: imports\\7\\week \[1\]'
        Test-Path "$d\backups\uploads\plan.xlsx" | Should Be $true
        @(Get-ChildItem "$d\backups" -Recurse -Filter '*.partial').Count | Should Be 0
        (Invoke-Copy $d).Uploads.result | Should Be 'ok'
    }
    It 'are not started when the disk is too full' {
        $d = New-Store
        $r = Invoke-Copy $d -MarginGB 9000000
        $r.Uploads.error | Should Match '^not enough free disk space for the uploaded files'
        Test-Path "$d\backups\uploads" | Should Be $false
        $r.Settings.result | Should Be 'ok'
    }
}

Describe 'the folders' {
    It 'must not lie inside each other' {
        $d = New-Store
        $r = Get-ScriptResult -Kind 'cip-files' -Output (& $script:Copy -StorageDir "$d\uploads" -OutDir "$d\uploads\backups")
        $r.Settings.error | Should Match 'inside each other'
        $r.Uploads.result | Should Be 'failed'
        Test-Path "$d\uploads\backups" | Should Be $false
    }
    It 'only read the live one' {
        $d = New-Store
        $list = { @(Get-ChildItem "$d\uploads" -Recurse -Force -File | ForEach-Object { "$($_.FullName) $($_.LastWriteTimeUtc.Ticks) $((Get-FileHash -LiteralPath $_.FullName).Hash)" }) -join "`n" }
        $before = & $list
        Invoke-Copy $d | Out-Null
        (& $list) | Should Be $before
    }
}

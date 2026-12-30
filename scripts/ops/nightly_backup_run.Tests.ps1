# Pester 3 tests that run the whole nightly script in its own powershell.exe 5.1 with a window of 80
# characters, as a scheduled task can have. The backup and restore scripts are the real ones. pg_dump,
# pg_restore and psql are one small stand-in program compiled here, so no database is ever reached.
#   Invoke-Pester .\scripts\ops\nightly_backup_run.Tests.ps1

$script:Stub = @'
using System;
using System.IO;
class Stub {
    static string Env(string n) { return Environment.GetEnvironmentVariable("CIP_STUB_" + n) ?? ""; }
    static string After(string[] a, string f) { int i = Array.IndexOf(a, f); return i < 0 ? "" : a[i + 1]; }
    static int Main(string[] a) {
        string me = Path.GetFileNameWithoutExtension(Environment.GetCommandLineArgs()[0]).ToLowerInvariant();
        string step = me;
        bool list = me == "pg_restore" && a[0] == "--list";
        if (!list && Environment.GetEnvironmentVariable("PGPASSWORD") != "S3cret-Pw!") { Console.Error.WriteLine("no password supplied"); return 9; }
        if (list) {
            if (Env("BAD_DUMP") != "") { Console.WriteLine("not an archive"); return 1; }
            Console.WriteLine(";\n; Archive created at 2026-12-29 22:40:46\n;\n215; 1259 16385 TABLE public dim_product cip");
            return 0;
        }
        File.AppendAllText(Env("CALLS"), me + "\r\n");
        if (me == "pg_dump") { File.WriteAllText(After(a, "-f"), "dump"); }
        if (me == "psql") {
            string url = After(a, "-d"), sql = After(a, "-tAc"), db = url.Substring(url.LastIndexOf('/') + 1);
            bool copy = db != "cip";
            if (sql == "") { step = "wipe"; Console.WriteLine("DROP SCHEMA"); }
            else if (sql.Contains("current_database")) Console.WriteLine(db);
            else if (sql.Contains("version_num")) Console.WriteLine("20261229_0073_a_long_revision_name");
            else if (sql.Contains("query_to_xml")) Console.WriteLine(Env(copy ? "COPY_TABLES" : "SOURCE_TABLES"));
            else if (sql.Contains("cpor_case")) Console.WriteLine(Env(copy ? "COPY_CASES" : "SOURCE_CASES"));
            else Console.WriteLine("18177");
        }
        if (Env("FAIL") == step) { Console.Error.WriteLine(step + ": error: stand-in failure of " + string.Join(" ", a)); return 3; }
        return 0;
    }
}
'@

$script:Password = 'S3cret-Pw'  # written S3cret-Pw%21 in the URLs, which is S3cret-Pw!
$script:Bin = Join-Path ([IO.Path]::GetTempPath()) ('cip_ops_bin_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $script:Bin | Out-Null
Add-Type -TypeDefinition $script:Stub -OutputAssembly (Join-Path $script:Bin 'psql.exe') -OutputType ConsoleApplication
Copy-Item (Join-Path $script:Bin 'psql.exe') (Join-Path $script:Bin 'pg_dump.exe')
Copy-Item (Join-Path $script:Bin 'psql.exe') (Join-Path $script:Bin 'pg_restore.exe')

function Invoke-Nightly {
    # Runs a copy of the scripts; -Change edits the copied restore script. Returns what the run left behind.
    param([int]$Width = 80, [hashtable]$Stub = @{}, [double]$MarginGB = 0, [string[]]$OldDumps = @(), [scriptblock]$Change, [scriptblock]$Storage, [string]$LastFiles)
    $dir = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
    $ops = Join-Path $dir 'ops'
    $out = Join-Path $dir ('a-long-folder-name-' * 4 + 'backups')
    New-Item -ItemType Directory -Path $ops, $out | Out-Null
    # The settings and the uploaded files; -Storage changes them before the run.
    $store = Join-Path $dir 'uploads'
    New-Item -ItemType Directory -Path "$store\tenant_profiles", "$store\imports\1" | Out-Null
    [IO.File]::WriteAllText("$store\tenant_profiles\default.json", '{"currency_code": "ZAR"}')
    [IO.File]::WriteAllText("$store\imports\1\week.csv", 'a,b')
    foreach ($f in @('nightly_backup_cip.ps1', 'nightly_backup_lib.ps1', 'backup_cip.ps1', 'backup_files.ps1', 'restore_cip_smoke.ps1')) {
        Copy-Item (Join-Path $PSScriptRoot $f) $ops
    }
    if ($Change) {
        $p = Join-Path $ops 'restore_cip_smoke.ps1'
        $old = [IO.File]::ReadAllText($p); $new = & $Change $old
        if ($new -eq $old) { throw 'the change did not apply' }
        [IO.File]::WriteAllText($p, $new)
    }
    if ($LastFiles) { [IO.File]::WriteAllText("$out\last_files.json", $LastFiles) }
    if ($Storage) { & $Storage $store }
    foreach ($n in $OldDumps) { [IO.File]::WriteAllText((Join-Path $out $n), 'old') }
    $run = Join-Path $dir 'run.ps1'
    [IO.File]::WriteAllText($run, @"
`$ui = `$Host.UI.RawUI
`$w = `$ui.WindowSize; `$w.Width = [Math]::Min($Width, `$w.Width); `$ui.WindowSize = `$w
`$b = `$ui.BufferSize; `$b.Width = $Width; `$ui.BufferSize = `$b
'width=' + `$ui.BufferSize.Width | Set-Content '$dir\width.txt'
& '$ops\nightly_backup_cip.ps1' -DatabaseUrlEnv CIP_STUB_SRC -RestoreTargetUrlEnv CIP_STUB_DST -OutDir '$out' -StorageDir '$store' -PgBin '$($script:Bin)' -FreeSpaceMarginGB $MarginGB 6>&1 > '$dir\printed.txt'
exit `$LASTEXITCODE
"@)
    $values = @{
        SRC = "postgresql://cip_backup:$($script:Password)%21@127.0.0.1:5432/cip"
        DST = "postgresql://cip_backup:$($script:Password)%21@127.0.0.1:5432/cip_restore_smoke"
        CALLS = "$dir\calls.txt"; FAIL = ''; BAD_DUMP = ''; SOURCE_CASES = '1200'; COPY_CASES = '1200'
        SOURCE_TABLES = 'cpor_case:1,cpor_payment_evidence:1,dim_product:1,import_job:1,never_used:0'
        COPY_TABLES = 'cpor_case:1,cpor_payment_evidence:1,dim_product:1,import_job:1,never_used:0'
    }
    foreach ($k in $Stub.Keys) { $values[$k] = $Stub[$k] }
    foreach ($k in $values.Keys) { [Environment]::SetEnvironmentVariable("CIP_STUB_$k", $values[$k]) }
    try {
        # Error text is captured by cmd: redirected inside Windows PowerShell 5.1 it would stop the script,
        # which it does not do in a scheduled task.
        $p = Start-Process cmd.exe -ArgumentList "/c powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$run`" 2> `"$dir\errors.txt`"" -WindowStyle Hidden -Wait -PassThru
    } finally {
        foreach ($k in $values.Keys) { [Environment]::SetEnvironmentVariable("CIP_STUB_$k", $null) }
    }
    $json = { param($n) $f = Join-Path $out $n; if (Test-Path $f) { Get-Content $f -Raw | ConvertFrom-Json } }
    $text = { param($f) if (Test-Path $f) { [IO.File]::ReadAllText($f) } else { '' } }
    return [pscustomobject]@{
        Exit = $p.ExitCode; Width = (& $text "$dir\width.txt").Trim(); Calls = (& $text "$dir\calls.txt")
        Backup = (& $json 'last_backup.json'); Restore = (& $json 'last_restore.json'); Files = (& $json 'last_files.json')
        Dumps = @(Get-ChildItem $out -Filter '*.dump' | ForEach-Object { $_.Name }); Out = $out
        Everything = (& $text "$dir\printed.txt") + (& $text "$dir\errors.txt") + (& $text "$out\nightly_backup.log") + (& $text "$out\last_backup.json") + (& $text "$out\last_restore.json") + (& $text "$out\last_files.json")
    }
}

Describe 'the nightly result does not depend on the width of the window (29 December 2026)' {
    It 'records a good backup and restore with long names in a window of <Width>' -TestCases @(@{ Width = 80 }, @{ Width = 120 }) {
        param($Width)
        $r = Invoke-Nightly -Width $Width
        $r.Width | Should Be "width=$Width"
        $r.Exit | Should Be 0
        $r.Backup.result | Should Be 'ok'
        $r.Backup.path.Length | Should BeGreaterThan 120
        Test-Path -LiteralPath $r.Backup.path | Should Be $true
        $r.Restore.result | Should Be 'ok'
        $r.Restore.detail.Length | Should BeGreaterThan 120
        $r.Restore.detail | Should Match '^database=cip_restore_smoke alembic=20261229_0073_a_long_revision_name tables=5/5 dim_product=18177/18177 '
        $r.Restore.detail | Should Not Match 'NOTE'
        $r.Everything.Contains($script:Password) | Should Be $false
    }
}

Describe 'a restore that did not succeed is recorded as failed' {
    It 'when the step <Step> fails' -TestCases @(@{ Step = 'pg_restore' }, @{ Step = 'wipe' }) {
        param($Step)
        $r = Invoke-Nightly -Stub @{ FAIL = $Step }
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'ok'
        $r.Restore.result | Should Be 'failed'
        $r.Restore.detail | Should Match 'exit 3'
        $r.Everything | Should Match 'stand-in failure'
        $r.Everything.Contains($script:Password) | Should Be $false
    }
    It 'when the script ends with exit 0 and returns no result, even if it prints the success line' {
        $r = Invoke-Nightly -Change { param($t) $t.Replace('Kind = "cip-restore-smoke"', 'Kind = "something else"') }
        $r.Exit | Should Be 1
        $r.Everything | Should Match 'RESTORE_SMOKE_OK'
        $r.Restore.result | Should Be 'failed'
        $r.Restore.detail | Should Match 'returned no complete result'
    }
    It 'when the result is for another database' {
        $r = Invoke-Nightly -Change { param($t) $t.Replace('Database = $db;', 'Database = "cip_scratch";') }
        $r.Exit | Should Be 1
        $r.Restore.result | Should Be 'failed'
        $r.Restore.detail | Should Match 'returned no complete result'
    }
    It 'when a result is complete but the exit code is not 0' {
        $r = Invoke-Nightly -Change { param($t) $t.TrimEnd() -replace 'exit 0$', 'exit 4' }
        $r.Exit | Should Be 1
        $r.Restore.result | Should Be 'failed'
        $r.Restore.detail | Should Match "exit code '4'"
    }
}

Describe 'the restored copy is compared with the source' {
    It 'fails on a table that is <What> in the copy and has rows in the source' -TestCases @(
        @{ What = 'empty'; Copy = 'cpor_case:0,cpor_payment_evidence:1,dim_product:1,import_job:1,never_used:0' }
        @{ What = 'missing'; Copy = 'cpor_payment_evidence:1,dim_product:1,import_job:1,never_used:0' }
    ) {
        param($What, $Copy)
        $r = Invoke-Nightly -Stub @{ COPY_TABLES = $Copy }
        $r.Exit | Should Be 1
        $r.Restore.result | Should Be 'failed'
        $r.Restore.detail | Should Match "$What.*with rows in the source: cpor_case\."
    }
    It 'fails when a counted table is empty in the copy, whatever the table list says' {
        $r = Invoke-Nightly -Stub @{ COPY_CASES = '0' }
        $r.Exit | Should Be 1
        $r.Restore.result | Should Be 'failed'
        $r.Restore.detail | Should Match 'cpor_case is empty in the copy and has 1200 rows in the source'
        $r.Everything | Should Not Match 'RESTORE_SMOKE_OK'
    }
    It 'notes other differences and stays ok' {
        $r = Invoke-Nightly -Stub @{ SOURCE_CASES = '1203'; SOURCE_TABLES = 'a_new_table:0,cpor_case:1,cpor_payment_evidence:1,dim_product:1,import_job:1,never_used:0' }
        $r.Exit | Should Be 0
        $r.Restore.result | Should Be 'ok'
        $r.Restore.detail | Should Match 'NOTE: the copy has 5 tables, the source 6'
        $r.Restore.detail | Should Match 'NOTE: cpor_case has 1200 rows in the copy and 1203 in the source'
    }
}

Describe 'a backup that cannot be made' {
    $old = @(1..40 | ForEach-Object { 'cip_{0}_023000.dump' -f ([datetime]'2026-12-28').AddDays(-$_).ToString('yyyyMMdd') })
    It 'stops before the dump when the disk is too full, and deletes nothing' {
        $r = Invoke-Nightly -MarginGB 9000000 -OldDumps $old
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'failed'
        $r.Backup.error | Should Match '^Not enough free disk space for the backup: .* free, .* needed'
        $r.Calls | Should Be ''
        $r.Dumps.Count | Should Be 40
        @($r.Backup.pruned).Count | Should Be 0
        $r.Restore | Should BeNullOrEmpty
    }
    It 'goes on and prunes when there is room' {
        $r = Invoke-Nightly -OldDumps $old
        $r.Backup.result | Should Be 'ok'
        $r.Dumps.Count | Should BeLessThan 41
        @($r.Backup.pruned).Count | Should BeGreaterThan 0
    }
    It 'refuses a URL that names the database <Name>' -TestCases @(@{ Name = 'cip_test' }, @{ Name = 'CIP' }) {
        param($Name)
        $r = Invoke-Nightly -Stub @{ SRC = "postgresql://cip_backup:$($script:Password)%21@127.0.0.1:5432/$Name" } -OldDumps $old
        $r.Exit | Should Be 1
        $r.Backup.error | Should Be "CIP_STUB_SRC names the database '$Name', not 'cip'. No dump was made."
        $r.Calls | Should Be ''
        $r.Dumps.Count | Should Be 40
    }
    It 'does not count a dump that cannot be read as a backup' {
        $r = Invoke-Nightly -Stub @{ BAD_DUMP = '1' } -OldDumps $old
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'failed'
        $r.Backup.path | Should Match '\.dump\.unverified$'
        $r.Dumps.Count | Should Be 40
        @($r.Backup.pruned).Count | Should Be 0
        $r.Restore | Should BeNullOrEmpty
    }
    It 'records a failed pg_dump without the password, and deletes and restores nothing' {
        $r = Invoke-Nightly -Stub @{ FAIL = 'pg_dump' } -OldDumps $old
        $r.Exit | Should Be 1
        $r.Backup.error | Should Be 'pg_dump failed with exit 3'
        $r.Everything | Should Match 'stand-in failure of -d postgresql://cip_backup@127.0.0.1:5432/cip '
        $r.Dumps.Count | Should Be 40
        @(Get-ChildItem $r.Out -Filter '*.partial').Count | Should Be 0
        @($r.Backup.pruned).Count | Should Be 0
        $r.Restore | Should BeNullOrEmpty
        $r.Everything.Contains($script:Password) | Should Be $false
    }
}

Describe 'the settings and the uploaded files' {
    It 'are copied after the dump, with their own result' {
        $r = Invoke-Nightly
        $r.Exit | Should Be 0
        $r.Files.result | Should Be 'ok'
        $r.Files.finished | Should Not BeNullOrEmpty
        $r.Files.uploads.new | Should Be 1
        [IO.File]::ReadAllText("$($r.Out)\uploads\imports\1\week.csv") | Should Be 'a,b'
        [IO.File]::ReadAllText((Join-Path $r.Files.settings.path 'default.json')) | Should Be '{"currency_code": "ZAR"}'
    }
    It 'fail as a file copy, and the database backup and its restore test stay ok' {
        $r = Invoke-Nightly -Storage { param($s) Remove-Item "$s\tenant_profiles\default.json" }
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'ok'
        $r.Backup.error | Should BeNullOrEmpty
        $r.Restore.result | Should Be 'ok'
        $r.Files.result | Should Be 'failed'
        $r.Files.error | Should Match '^Settings: there is no settings file in '
        $r.Files.uploads.result | Should Be 'ok'
    }
    It 'are recorded as failed when the whole folder is gone, and no older copy is deleted' {
        $r = Invoke-Nightly -Storage { param($s) Remove-Item $s -Recurse }
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'ok'
        $r.Files.error | Should Match 'Settings: the folder of the uploaded files does not exist.*Uploaded files: the folder'
    }
    It 'do not keep the result of the database backup from being recorded' {
        # Someone has the result file open: it can be read, not replaced.
        $hold = { param($s) $script:Held = [IO.File]::Open("$((Get-ChildItem (Split-Path $s) -Filter '*backups').FullName)\last_files.json", 'Open', 'Read', 'Read') }
        try { $r = Invoke-Nightly -LastFiles '{"result": "ok"}' -Storage $hold } finally { $script:Held.Close() }
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'ok'
        $r.Restore.result | Should Be 'ok'
        $r.Everything | Should Match 'RESULT OF THE FILE COPY NOT RECORDED'
    }
    It 'have their contents compared once a week' {
        $r = Invoke-Nightly
        $r.Files.uploads.contents_compared | Should Be $true
        $r.Files.contents_compared | Should Be $r.Files.started
        $recent = (Get-Date).AddDays(-3).ToString('s')
        $r = Invoke-Nightly -LastFiles "{`"contents_compared`": `"$recent`"}"
        $r.Files.uploads.contents_compared | Should Be $false
        $r.Files.contents_compared | Should Be $recent
        $r = Invoke-Nightly -LastFiles "{`"contents_compared`": `"$((Get-Date).AddDays(-7).ToString('s'))`"}"
        $r.Files.uploads.contents_compared | Should Be $true
    }
    It 'are copied also when the database backup fails' {
        $r = Invoke-Nightly -Stub @{ FAIL = 'pg_dump' }
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'failed'
        $r.Files.result | Should Be 'ok'
    }
    It 'are recorded as failed when the copy script breaks' {
        $r = Invoke-Nightly -Storage { param($s) [IO.File]::WriteAllText("$(Split-Path $s)\ops\backup_files.ps1", 'param($StorageDir, $OutDir, $KeepDaily, $KeepWeekly, $FreeSpaceMarginGB)') }
        $r.Exit | Should Be 1
        $r.Backup.result | Should Be 'ok'
        $r.Files.error | Should Be 'backup_files.ps1 did not report a result'
    }
}

Remove-Item -LiteralPath $script:Bin -Recurse -Force -ErrorAction SilentlyContinue

# Pester 3 behavioral tests. Every native command and filesystem probe is mocked.
# A mock wiring failure throws before any executable can be launched.
function psql.exe { throw 'Unmocked psql is forbidden in restore unit tests' }
function pg_restore.exe { throw 'Unmocked pg_restore is forbidden in restore unit tests' }

. (Join-Path $PSScriptRoot 'nightly_backup_lib.ps1')

Describe 'restore smoke native failures and identity checks' {
    $smoke = Join-Path $PSScriptRoot 'restore_cip_smoke.ps1'

    BeforeEach {
        $global:CipSmokeCase = @{
            Calls = @(); Messages = @(); Fail = ''; Bad = ''
            Source = 'cip'; Target = 'cip_scratch'; SourceCases = '7'; Evidence = '9'
            SourceTables = 'cpor_case:1,cpor_payment_evidence:1,dim_product:1,unused:0'; CopyTables = 'cpor_case:1,cpor_payment_evidence:1,dim_product:1,unused:0'
        }
        Mock Test-Path { $true }
        Mock Join-Path { $ChildPath } -ParameterFilter { $Path -eq 'cip-test-native' }
        Mock Write-Host { $global:CipSmokeCase.Messages += "$Object" }
        Mock psql.exe {
            $given = @{}; for ($i = 0; $i -lt $args.Count - 1; $i += 2) { $given["$($args[$i])"] = $args[$i + 1] }
            $c = $given['-c']; $tAc = $given['-tAc']
            if ($env:PGPASSWORD -ne 'p' -or "$args" -match 'u:p@') { throw 'the password belongs in the environment, not in the arguments' }
            $isSource = $given['-d'] -eq 'postgresql://u@h/cip'
            if ($c) {
                $step = 'wipe'; $value = ''
            } elseif ($tAc -eq 'SELECT current_database();') {
                if ($isSource) { $step = 'source identity'; $value = $global:CipSmokeCase.Source }
                else { $step = 'target identity'; $value = $global:CipSmokeCase.Target }
            } elseif ($tAc -eq 'SELECT count(*) FROM dim_product;') {
                if ($isSource) { $step = 'source count' } else { $step = 'product count' }
                $value = '4'
            } elseif ($tAc -eq 'SELECT count(*) FROM import_job;') {
                $step = 'job count'; $value = '2'
            } elseif ($tAc -like '*query_to_xml*' -and $isSource) {
                $step = 'source tables'; $value = $global:CipSmokeCase.SourceTables
            } elseif ($tAc -like '*query_to_xml*') {
                $step = 'copy tables'; $value = $global:CipSmokeCase.CopyTables
            } elseif ($tAc -eq 'SELECT count(*) FROM cpor_case;') {
                if ($isSource) { $step = 'source cases'; $value = $global:CipSmokeCase.SourceCases } else { $step = 'cases'; $value = '7' }
            } elseif ($tAc -eq 'SELECT count(*) FROM cpor_payment_evidence;') {
                if ($isSource) { $step = 'source evidence' } else { $step = 'evidence' }
                $value = $global:CipSmokeCase.Evidence
            } elseif ($tAc -eq 'SELECT version_num FROM alembic_version LIMIT 1;') {
                $step = 'alembic'; $value = 'unit_revision'
            } else {
                throw "Unexpected SQL in restore test: $tAc $c"
            }
            $global:CipSmokeCase.Calls += $step
            $global:LASTEXITCODE = 0
            if ($global:CipSmokeCase.Fail -eq $step) { $global:LASTEXITCODE = 9 }
            if ($global:CipSmokeCase.Bad -eq $step) { $value = 'invalid result' }
            $value
        }
        Mock pg_restore.exe {
            $global:CipSmokeCase.Calls += 'restore'
            $global:LASTEXITCODE = 0
            if ($global:CipSmokeCase.Fail -eq 'restore') { $global:LASTEXITCODE = 9 }
        }
    }

    AfterEach { Remove-Variable CipSmokeCase -Scope Global -ErrorAction SilentlyContinue }

    It 'prints success only after every native step succeeds' {
        $result = & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native'
        $LASTEXITCODE | Should Be 0
        ($global:CipSmokeCase.Calls -join ',') | Should Be 'source identity,target identity,wipe,restore,product count,job count,alembic,source count,source tables,copy tables,cases,source cases,evidence,source evidence'
        @($global:CipSmokeCase.Messages | Where-Object { $_ -match '^RESTORE_SMOKE_OK ' }).Count | Should Be 1
        Test-RestoreSmokeResult -ExitCode $LASTEXITCODE -Output $result -ExpectedDatabase 'cip_scratch' | Should Be 'database=cip_scratch alembic=unit_revision tables=4/4 dim_product=4/4 import_job=2 cpor_case=7/7 cpor_payment_evidence=9/9 (copy/source)'
    }

    It 'fails without a result when a table with rows in the source is <What> in the copy' -TestCases @(
        @{ What = 'empty'; Copy = 'cpor_case:0,cpor_payment_evidence:1,dim_product:1,unused:0' }, @{ What = 'missing'; Copy = 'cpor_payment_evidence:1,dim_product:1,unused:0' }
    ) {
        param($What, $Copy)
        $global:CipSmokeCase.CopyTables = $Copy
        { & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native' } | Should Throw "$What"
        @($global:CipSmokeCase.Messages | Where-Object { $_ -match '^RESTORE_SMOKE_OK ' }).Count | Should Be 0
    }

    It 'notes a different count or number of tables and still succeeds' {
        $global:CipSmokeCase.SourceCases = '8'
        $global:CipSmokeCase.SourceTables = 'cpor_case:1,cpor_payment_evidence:1,dim_product:1,newer:0,unused:0'
        $result = & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native'
        $LASTEXITCODE | Should Be 0
        ($result.Notes -join ' | ') | Should Be 'the copy has 4 tables, the source 5 | cpor_case has 7 rows in the copy and 8 in the source'
    }

    It 'notes a CPOR table that is not in the copy and has no rows in the source' {
        $global:CipSmokeCase.Evidence = '0'
        $global:CipSmokeCase.SourceTables = 'cpor_case:1,cpor_payment_evidence:0,dim_product:1,unused:0'
        $global:CipSmokeCase.CopyTables = 'cpor_case:1,dim_product:1,unused:0'
        $result = & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native'
        ($result.Notes -join ' | ') | Should Be 'the copy has 3 tables, the source 4'
        $global:CipSmokeCase.Calls -contains 'evidence' | Should Be $false
    }

    It 'stops without a success marker when <Step> fails, even if output looks valid' -TestCases @(
        @{ Step = 'source identity' }, @{ Step = 'target identity' }, @{ Step = 'wipe' },
        @{ Step = 'restore' }, @{ Step = 'product count' }, @{ Step = 'job count' },
        @{ Step = 'alembic' }, @{ Step = 'source count' }, @{ Step = 'source tables' }, @{ Step = 'copy tables' },
        @{ Step = 'cases' }, @{ Step = 'source cases' }, @{ Step = 'evidence' }, @{ Step = 'source evidence' }
    ) {
        param($Step)
        $global:CipSmokeCase.Fail = $Step
        { & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native' } | Should Throw
        $global:CipSmokeCase.Calls[-1] | Should Be $Step
        @($global:CipSmokeCase.Messages | Where-Object { $_ -match '^RESTORE_SMOKE_OK ' }).Count | Should Be 0
    }

    It 'refuses an unexpected or protected actual target before wiping' -TestCases @(
        @{ Database = 'cip_test' }, @{ Database = 'cip' }, @{ Database = 'other_scratch' }
    ) {
        param($Database)
        $global:CipSmokeCase.Target = $Database
        { & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native' } | Should Throw 'Refusing to restore'
        $global:CipSmokeCase.Calls -contains 'wipe' | Should Be $false
        $global:CipSmokeCase.Calls -contains 'restore' | Should Be $false
    }

    It 'refuses a source server whose identity differs from its URL before wiping' {
        $global:CipSmokeCase.Source = 'cip_scratch'
        { & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native' } | Should Throw 'Refusing to restore'
        $global:CipSmokeCase.Calls -contains 'wipe' | Should Be $false
    }

    It 'does not print success for malformed verification output' -TestCases @(
        @{ Step = 'product count' }, @{ Step = 'job count' }, @{ Step = 'alembic' },
        @{ Step = 'source count' }, @{ Step = 'source tables' }, @{ Step = 'copy tables' },
        @{ Step = 'cases' }, @{ Step = 'source cases' }, @{ Step = 'evidence' }, @{ Step = 'source evidence' }
    ) {
        param($Step)
        $global:CipSmokeCase.Bad = $Step
        { & $smoke -DumpPath 'not-a-real-dump' -TargetUrl 'postgresql://u:p@h/cip_scratch' -SourceUrl 'postgresql://u:p@h/cip' -PgBin 'cip-test-native' } | Should Throw
        @($global:CipSmokeCase.Messages | Where-Object { $_ -match '^RESTORE_SMOKE_OK ' }).Count | Should Be 0
    }
}

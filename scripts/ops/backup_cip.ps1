# Backup local cip database (custom format). Returns an object with Kind 'cip-backup', Path and Bytes.
# Never prints the user or password. A URL that is not plain is refused. The dump is written under a
# .partial name and gets its own name only when pg_dump succeeded, so a broken file never counts as a backup.
param(
  [string]$DatabaseUrl,
  [string]$OutDir = "",
  [string]$PgBin = "C:\Program Files\PostgreSQL\18\bin"
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "nightly_backup_lib.ps1")
if ([string]::IsNullOrWhiteSpace($DatabaseUrl)) { throw "Pass -DatabaseUrl explicitly; there is no default database." }
$urlParts = Get-PgUrlParts $DatabaseUrl
if (-not $urlParts.Ok) { throw "Refusing to back up: $($urlParts.Reason)." }
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
if (-not $OutDir) {
  $OutDir = Join-Path $root ".tmp\backups"
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$out = Join-Path $OutDir "cip_$stamp.dump"

$pgDump = Join-Path $PgBin "pg_dump.exe"
if (-not (Test-Path $pgDump)) {
  $cmd = Get-Command pg_dump -ErrorAction SilentlyContinue
  if ($cmd) { $pgDump = $cmd.Source } else { throw "pg_dump not found. Set -PgBin to your PostgreSQL bin directory." }
}

Write-Host "Dumping $(Get-PgDisplayName $DatabaseUrl) -> $out"
$partial = "$out.partial"
Invoke-PgProgram $pgDump $DatabaseUrl @("-Fc", "-f", $partial)
if ($LASTEXITCODE -ne 0) {
  $code = $LASTEXITCODE
  if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
  throw "pg_dump failed with exit $code"
}
Move-Item -LiteralPath $partial -Destination $out
$bytes = (Get-Item -LiteralPath $out).Length
Write-Host "OK dump size=$bytes bytes path=$out"
[pscustomobject]@{ Kind = "cip-backup"; Path = $out; Bytes = $bytes }

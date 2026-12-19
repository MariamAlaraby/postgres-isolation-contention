# Starts the portable database, then runs tests, experiments and analysis.
# Usage:  .\scripts\run_all.ps1 [-Quick]
# -Tools is the folder that holds pg\, pgdata\ and venv\ (see README, setup).
param(
    [string]$Tools = (Join-Path $PSScriptRoot "..\..\dbtools"),
    [switch]$Quick
)
$Tools = (Resolve-Path $Tools).Path
$bin = Join-Path $Tools "pg\pgsql\bin"
$py = Join-Path $Tools "venv\Scripts\python.exe"
$data = Join-Path $Tools "pgdata"
Set-Location (Join-Path $PSScriptRoot "..")

& "$bin\pg_isready.exe" -h 127.0.0.1 -p 55432 | Out-Null
if ($LASTEXITCODE -ne 0) {
    # No -Wait here: it would also wait for the server process itself.
    Start-Process "$bin\pg_ctl.exe" -WindowStyle Hidden -ArgumentList `
        "-D `"$data`" -l `"$Tools\pg.log`" start"
    $deadline = (Get-Date).AddSeconds(60)
    do {
        Start-Sleep -Milliseconds 300
        & "$bin\pg_isready.exe" -h 127.0.0.1 -p 55432 | Out-Null
    } while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $deadline)
    if ($LASTEXITCODE -ne 0) { Write-Error "PostgreSQL did not start, see $Tools\pg.log"; exit 1 }
}

& $py -m pytest -q
if ($LASTEXITCODE -ne 0) { exit 1 }
& $py -m isobench.anomalies
if ($Quick) { & $py -m isobench.experiments --quick; exit $LASTEXITCODE }
& $py -m isobench.experiments
if ($LASTEXITCODE -ne 0) { exit 1 }
$env:PGBENCH = "$bin\pgbench.exe"
& $py -m isobench.crosscheck
& $py -m isobench.analyze

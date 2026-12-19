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
    # Start-Process keeps the server from holding on to this console.
    Start-Process "$bin\pg_ctl.exe" -WindowStyle Hidden -Wait -ArgumentList `
        "-D `"$data`" -l `"$Tools\pg.log`" -w start"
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

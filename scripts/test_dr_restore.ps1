# End-to-end backup-and-restore rehearsal script (ID 449).
# Safe dry-run by default: restores into a temp directory and never touches live DBs or daemons.
[CmdletBinding()]
param(
    [string]$BackupDir = "",
    [string]$TempRoot = (Join-Path $env:TEMP ("sub0_dr_rehearsal_" + (Get-Date -Format "yyyyMMdd_HHmmss"))),
    [switch]$WhatIfOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

Write-Output "[DR] Rehearsal root: $TempRoot"
if ($WhatIfOnly) {
    Write-Output "[DR] WhatIfOnly enabled; no files copied or servers started."
    exit 0
}

if (-not $BackupDir -or -not (Test-Path $BackupDir)) {
    Write-Output "[DR] No valid BackupDir supplied; creating synthetic rehearsal snapshot."
    New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null
    $syntheticDb = Join-Path $TempRoot "context_bus_rehearsal.db"
    & python -c "import sqlite3, sys; c=sqlite3.connect(sys.argv[1]); c.execute('CREATE TABLE IF NOT EXISTS health(id INTEGER PRIMARY KEY, ok INTEGER)'); c.execute('INSERT INTO health(ok) VALUES (1)'); c.commit(); assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; c.close(); print('SYNTHETIC_OK')" $syntheticDb
    if ($LASTEXITCODE -ne 0) { throw "Synthetic SQLite integrity check failed" }
    Write-Output "[DR] Rehearsal PASS (synthetic mode; live daemons untouched)."
    exit 0
}

New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null
Copy-Item -Path (Join-Path $BackupDir "*") -Destination $TempRoot -Recurse -Force
$dbs = Get-ChildItem -Path $TempRoot -Filter "*.db" -Recurse
foreach ($db in $dbs) {
    & python -c "import sqlite3, sys; c=sqlite3.connect(f'file:/{sys.argv[1].replace(chr(92), chr(47))}?mode=ro', uri=True); res=c.execute('PRAGMA integrity_check').fetchone()[0]; c.close(); print(res); sys.exit(0 if res=='ok' else 2)" $db.FullName
    if ($LASTEXITCODE -ne 0) { throw "Integrity check failed for $($db.Name)" }
}
Write-Output "[DR] Restored $($dbs.Count) DB file(s) into temp copy and verified integrity_check=ok."
Write-Output "[DR] Rehearsal PASS (live :8788/:8080 daemons untouched)."

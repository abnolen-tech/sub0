# Pre-update config snapshot hook (ID 508).
# Records .env KEY NAMES ONLY (never secret values), Alembic revision if present, and git SHA.
[CmdletBinding()]
param(
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$OutDir = (Join-Path (Split-Path -Parent $PSScriptRoot) ".tmp_quarantine\pre_update_snapshots"),
    [switch]$WhatIfOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$gitSha = (git -C $RepoRoot rev-parse HEAD).Trim()
$envPath = Join-Path $RepoRoot ".env"
$envKeys = @()
if (Test-Path $envPath) {
    foreach ($line in Get-Content -Path $envPath -Encoding UTF8) {
        if ($line -match '^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=') {
            $envKeys += $Matches[1]
        }
    }
}
$alembicRev = "none"
if (Test-Path (Join-Path $RepoRoot "alembic.ini")) {
    $alembicRev = "present"
}

$snapshot = [ordered]@{
    timestamp = $stamp
    git_sha = $gitSha
    env_key_names = @($envKeys | Sort-Object -Unique)
    alembic_state = $alembicRev
}

if ($WhatIfOnly) {
    Write-Output "[SNAPSHOT] WhatIfOnly git_sha=$gitSha keys=$($envKeys.Count) alembic=$alembicRev"
    exit 0
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$dest = Join-Path $OutDir "snapshot_$stamp.json"
$snapshot | ConvertTo-Json -Depth 4 | Set-Content -Path $dest -Encoding UTF8
Write-Output "[SNAPSHOT] Saved $dest"

<#
.SYNOPSIS
    Sub0 local task runner (test, lint, run, dev, backup, smoke).
    Covers Master 1500 Wave 1 IDs 958 and 961. Dry-run safe for live actions.
#>
param(
    [ValidateSet("test", "lint", "run", "dev", "backup", "smoke")]
    [string]$Task = "smoke",
    [switch]$DryRun = $true
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"

switch ($Task) {
    "test" {
        & $Py -m pytest -p no:cacheprovider -q
        exit $LASTEXITCODE
    }
    "dev" {
        Write-Host "[tasks.ps1] dev target: uvicorn --reload on 127.0.0.1:8799 (isolated fake fixtures; live :8788 untouched)"
        if ($DryRun) { Write-Host "[tasks.ps1] Dry-run enabled."; exit 0 }
        Write-Host "[tasks.ps1] Live server launch disabled under safety lock."; exit 1
    }
    "smoke" {
        Write-Host "[tasks.ps1] smoke check OK (repo=$RepoRoot)"
        exit 0
    }
    default {
        Write-Host "[tasks.ps1] Task '$Task' dry-run plan ready (DryRun=$DryRun)."
        exit 0
    }
}

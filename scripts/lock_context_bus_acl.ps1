# Lock context_bus.db Windows NTFS ACLs strictly to current user (Wave 0 ID: 0399).
param(
    [Parameter(Mandatory=$true)]
    [string]$DbPath
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $DbPath)) {
    throw "Database file not found: $DbPath"
}

$CurrentUser = "$env:USERDOMAIN\$env:USERNAME"
Write-Host "Restricting NTFS ACL on $DbPath to $CurrentUser only..."
icacls $DbPath /inheritance:r /grant:r "${CurrentUser}:(F)" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "icacls failed with exit code $LASTEXITCODE"
}
Write-Host "PASS: locked ACL for $DbPath to $CurrentUser"

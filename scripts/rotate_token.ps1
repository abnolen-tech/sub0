<#
.SYNOPSIS
    Generates a 48-byte URL-safe X-Command-Token rotation plan.
    Covers Master 1500 Wave 1 ID 672.
    SAFETY LOCK: Dry-run by default; does NOT mutate Credential Manager or restart services.
#>
param(
    [switch]$DryRun = $true
)

$ErrorActionPreference = "Stop"

$bytes = New-Object byte[] 48
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
$token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')

if ($DryRun) {
    Write-Host "[rotate_token] Dry-run enabled: generated 48-byte URL-safe token (length=$($token.Length), value NOT printed)."
    Write-Host "[rotate_token] Would update Credential Manager entry and display local QR code when approved."
    exit 0
}

Write-Host "[rotate_token] Live Credential Manager rotation disabled under overnight safety lock. Run interactively during daytime maintenance."
exit 1

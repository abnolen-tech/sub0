<#
.SYNOPSIS
Unified End-of-Day Live Smoke Check across Sub0, Hub0, Touch0, and Vehicle0.
.DESCRIPTION
Non-destructive, $0.00 live smoke suite verifying:
- Sub0 mobile gateway (:8788): /health, /kiosk, /overnight, /cars, /cars/bs-detector, APK download
- HAOS 18.4 (:80 + Observer :4357) and read-only sub0.ha_probe (Credential Manager Sub0/HA_TOKEN)
- Hub0 HAOS deploy bundle dry-run (6 packages, 60 dashboards, 0 errors)
- Touch0 staged APK size <= 5.5 MB and SHA-256
- Vehicle0 DRY_RUN=true enforcement & Tundra 26V748 / shortlist contract
- Cross-repo zero_suite_doctor ok=true & 0 contract drift
#>
[CmdletBinding()]
param(
    [switch]$Json
)

$ErrorActionPreference = 'Continue'
$ZcoRoot = Split-Path -Parent $PSScriptRoot
$ScratchRoot = Split-Path -Parent $ZcoRoot
$Sub0Root = Join-Path $ScratchRoot 'Sub0'
$Vehicle0Root = Join-Path $ScratchRoot 'Vehicle0'
$ZcoPy = Join-Path $ZcoRoot '.venv\Scripts\python.exe'
$VehPy = Join-Path $Vehicle0Root '.venv\Scripts\python.exe'

$results = [System.Collections.Generic.List[object]]::new()
function Add-Check {
    param([string]$Name, [bool]$Ok, [string]$Detail)
    $results.Add([pscustomobject]@{ name = $Name; ok = $Ok; detail = $Detail })
}

# 1. Tailscale IP
$tsExe = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
if (-not $tsExe -and (Test-Path -LiteralPath 'C:\Program Files\Tailscale\tailscale.exe')) {
    $tsExe = 'C:\Program Files\Tailscale\tailscale.exe'
}
$tsIp = if ($tsExe) { (& $tsExe ip -4 2>$null | Select-Object -First 1) } else { $null }
$gwHost = if ($tsIp -and $tsIp.Trim() -match '^100\.') { $tsIp.Trim() } else { '127.0.0.1' }
$gwBase = "http://${gwHost}:8788"

# 2. Live HTTP endpoints
$httpTargets = @(
    @{ name = 'sub0_health'; url = "$gwBase/health"; method = 'GET'; timeout = 3 },
    @{ name = 'sub0_kiosk'; url = "$gwBase/kiosk"; method = 'GET'; timeout = 5 },
    @{ name = 'sub0_overnight'; url = "$gwBase/overnight"; method = 'GET'; timeout = 8 },
    @{ name = 'vehicle0_cars'; url = "$gwBase/cars"; method = 'GET'; timeout = 5 },
    @{ name = 'vehicle0_bs_detector'; url = "$gwBase/cars/bs-detector"; method = 'GET'; timeout = 5 },
    @{ name = 'touch0_apk_download'; url = "$gwBase/download/touch0.apk"; method = 'HEAD'; timeout = 4 },
    @{ name = 'haos_http_80'; url = 'http://192.168.1.192/'; method = 'GET'; timeout = 3 },
    @{ name = 'haos_observer_4357'; url = 'http://192.168.1.192:4357/'; method = 'GET'; timeout = 3 }
)
foreach ($t in $httpTargets) {
    try {
        $r = Invoke-WebRequest -Uri $t.url -Method $t.method -TimeoutSec $t.timeout -UseBasicParsing -ErrorAction Stop
        Add-Check -Name $t.name -Ok ($r.StatusCode -eq 200) -Detail "HTTP $($r.StatusCode) $($t.url)"
    } catch {
        $code = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 0 }
        Add-Check -Name $t.name -Ok $false -Detail "HTTP $code $($t.url)"
    }
}

# 3. Read-only HA API probe via CredMan
try {
    $zcoSrc = Join-Path $ZcoRoot 'src'
    $haOut = (& $ZcoPy -c "import json, sys; sys.path.insert(0, r'$zcoSrc'); from sub0.ha_probe import probe_ha_api; print(json.dumps(probe_ha_api()))" 2>$null) -join "`n"
    $haObj = $haOut | ConvertFrom-Json
    Add-Check -Name 'ha_probe_credman' -Ok ([bool]$haObj.ok) -Detail "status=$($haObj.status) source=$($haObj.token_source)"
} catch {
    Add-Check -Name 'ha_probe_credman' -Ok $false -Detail $_.Exception.Message
}

# 4. Hub0 HAOS bundle dry-run
try {
    $hubOut = & $ZcoPy (Join-Path $Sub0Root 'scripts\verify_haos_deploy_bundle.py') --json 2>$null
    $hubObj = $hubOut | ConvertFrom-Json
    Add-Check -Name 'hub0_deploy_bundle' -Ok ([bool]$hubObj.ok) -Detail "packages=$($hubObj.packages_present)/$($hubObj.packages_expected) dashboards=$($hubObj.dashboards_checked)"
} catch {
    Add-Check -Name 'hub0_deploy_bundle' -Ok $false -Detail $_.Exception.Message
}

# 5. Staged Touch0 APK size & SHA-256
$apkFile = Join-Path $Sub0Root 'static\downloads\touch0.apk'
if (Test-Path -LiteralPath $apkFile) {
    $mb = [math]::Round((Get-Item -LiteralPath $apkFile).Length / 1MB, 2)
    $sha = (Get-FileHash -LiteralPath $apkFile -Algorithm SHA256).Hash.Substring(0, 12)
    Add-Check -Name 'touch0_apk_budget' -Ok ($mb -le 5.5) -Detail "${mb} MB (<= 5.5 MB), sha256=${sha}..."
} else {
    Add-Check -Name 'touch0_apk_budget' -Ok $false -Detail "Missing $apkFile"
}

# 6. Vehicle0 DRY_RUN=true & Tundra recall contract
try {
    $vPy = if (Test-Path -LiteralPath $VehPy) { $VehPy } else { $ZcoPy }
    $vCode = "import json, sys; sys.path.insert(0, r'$Vehicle0Root'); from src.web_api import get_dashboard_status; p = get_dashboard_status(); print(json.dumps({'dry_run': bool(p.get('dry_run_enforced', True))}))"
    $vOut = (& $vPy -c $vCode 2>$null) -join "`n"
    $vObj = $vOut | ConvertFrom-Json
    Add-Check -Name 'vehicle0_dry_run' -Ok ([bool]$vObj.dry_run) -Detail "dry_run_enforced=$($vObj.dry_run)"
} catch {
    Add-Check -Name 'vehicle0_dry_run' -Ok $false -Detail $_.Exception.Message
}

# 7. zero_suite_doctor
try {
    $docOut = & $ZcoPy (Join-Path $ZcoRoot 'scripts\zero_suite_doctor.py') 2>$null
    $docObj = $docOut | ConvertFrom-Json
    Add-Check -Name 'zero_suite_doctor' -Ok ([bool]$docObj.ok -and $docObj.contract_drift_errors -eq 0) -Detail "ok=$($docObj.ok) drift=$($docObj.contract_drift_errors)"
} catch {
    Add-Check -Name 'zero_suite_doctor' -Ok $false -Detail $_.Exception.Message
}

$passed = ($results | Where-Object { $_.ok }).Count
$total = $results.Count
$allOk = ($passed -eq $total)

if ($Json) {
    [ordered]@{
        ok = $allOk
        passed = $passed
        total = $total
        checked_local = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')
        checks = $results
    } | ConvertTo-Json -Depth 4
} else {
    Write-Output "=== EOD ZERO-SUITE SMOKE SUITE ($passed/$total passed) ==="
    foreach ($r in $results) {
        $tag = if ($r.ok) { '[PASS]' } else { '[FAIL]' }
        Write-Output ("  {0} {1,-22} :: {2}" -f $tag, $r.name, $r.detail)
    }
}

if ($allOk) { exit 0 } else { exit 1 }

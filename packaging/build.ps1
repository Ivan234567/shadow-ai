param(
    [switch]$Fast,
    [switch]$Clean,
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$python = if ($env:SHADOW_PY) { $env:SHADOW_PY }
    elseif (Test-Path (Join-Path $repo ".venv\Scripts\python.exe")) { Join-Path $repo ".venv\Scripts\python.exe" }
    elseif (Test-Path "C:\ShadowAI\venv\Scripts\python.exe") { "C:\ShadowAI\venv\Scripts\python.exe" }
    else { "python" }
$env:PYTHONUTF8 = "1"

if (-not $Version) {
    $issText = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot "shadow-ai.iss")
    $match = [regex]::Match($issText, '#define MyAppVersion "([^"]+)"')
    if (-not $match.Success) { throw "MyAppVersion not found in shadow-ai.iss" }
    $baseVersion = $match.Groups[1].Value
    if ($Fast) {
        $Version = "$baseVersion-fast-" + (Get-Date -Format "HHmm")
    } else {
        $Version = $baseVersion
    }
}

Write-Host "[build] PyInstaller ($Version)" -ForegroundColor Cyan
$pyiArgs = @("-m", "PyInstaller", "packaging\shadow-ai.spec", "--noconfirm")
if ($Clean) { $pyiArgs += "--clean" }
& $python @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: $LASTEXITCODE" }

Write-Host "[build] bundle PostgreSQL" -ForegroundColor Cyan
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File "packaging\bundle-pg.ps1"
if ($LASTEXITCODE -ne 0) { throw "bundle-pg failed: $LASTEXITCODE" }

Write-Host "[build] Inno Setup ($Version)" -ForegroundColor Cyan
$iscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"
if (-not (Test-Path -LiteralPath $iscc)) { throw "ISCC.exe not found: $iscc" }
$isccArgs = @("packaging\shadow-ai.iss", "/DMyAppVersion=$Version")
if ($Fast) { $isccArgs += "/DFAST" }
& $iscc @isccArgs
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed: $LASTEXITCODE" }

$setup = Join-Path $repo "dist\ShadowAI-Setup-$Version.exe"
if (-not (Test-Path -LiteralPath $setup)) { throw "Setup not found: $setup" }
Write-Host "[build] OK: $setup" -ForegroundColor Green

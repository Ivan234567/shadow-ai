# Дополняет сборку PyInstaller встроенным Postgres.
# Запуск после PyInstaller:
#   powershell -ExecutionPolicy Bypass -File packaging\bundle-pg.ps1

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$dist = Join-Path $root "dist\ShadowAI"
$internal = Join-Path $dist "_internal"

if (-not (Test-Path $dist)) {
    throw "Сборка не найдена: $dist (сначала запустите PyInstaller)"
}

$python = $env:SHADOW_PY
if (-not $python -or -not (Test-Path $python)) {
    foreach ($candidate in @(
        (Join-Path $root ".venv\Scripts\python.exe"),
        "C:\ShadowAI\venv\Scripts\python.exe"
    )) {
        if (Test-Path $candidate) { $python = $candidate; break }
    }
}
if (-not $python) {
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) { $python = $pyCmd.Source }
}
if (-not $python) {
    throw "Python venv не найден. Задайте SHADOW_PY или установите зависимости."
}

$pgSrc = & $python -c "import pgserver, os; print(os.path.dirname(pgserver.__file__))"
if (-not $pgSrc -or -not (Test-Path $pgSrc)) {
    throw "Не найден пакет pgserver (py -3.11 -m pip install pgserver)"
}

$pgDst = Join-Path $internal "pgserver"
if (Test-Path $pgDst) { Remove-Item -Recurse -Force $pgDst }

robocopy $pgSrc $pgDst /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy завершился с кодом $LASTEXITCODE" }

$sizeMb = [math]::Round((Get-ChildItem $pgDst -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "pgserver -> $pgDst ($sizeMb MB)"

# Create "Shadow AI" shortcut on the Desktop.
#   powershell -ExecutionPolicy Bypass -File packaging\create-shortcut.ps1

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$exe = Join-Path $root "dist\ShadowAI\ShadowAI.exe"

if (-not (Test-Path $exe)) {
    throw "Not found: $exe (build with PyInstaller first)"
}

$desktop = [Environment]::GetFolderPath("Desktop")
$linkPath = Join-Path $desktop "Shadow AI.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($linkPath)
$shortcut.TargetPath = $exe
$shortcut.WorkingDirectory = Split-Path -Parent $exe
$shortcut.IconLocation = "$exe,0"
$shortcut.Description = "Shadow AI"
$shortcut.Save()

Write-Host "Shortcut created: $linkPath"

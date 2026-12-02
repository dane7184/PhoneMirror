# Builds dist\PhoneMirror\PhoneMirror.exe (a folder you can copy to another Windows PC).
# Run from desktop-app:   .\build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "No .venv found. Create it first, see the README (Desktop app > Install)." }

& $python -m pip install --quiet -e ".[build]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# --windowed: no console window. --paths src: the entry script imports the "mirror" package.
# The folder build (not --onefile) starts faster and is flagged less often by antivirus tools.
& $python -m PyInstaller --noconfirm --clean --windowed --name PhoneMirror `
    --paths src --specpath build --workpath build\pyinstaller --distpath dist `
    --exclude-module tkinter --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml `
    src\mirror\main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host ""
Write-Host "Built: $PSScriptRoot\dist\PhoneMirror\PhoneMirror.exe"

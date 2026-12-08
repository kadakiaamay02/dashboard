# Starts the Laezy Dashboard and opens it in your browser.
#   Right-click > Run with PowerShell, or from a terminal:  .\start-dashboard.ps1
# First run creates a private Python environment (.venv) and installs Flask into it.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Test-Path .\.venv\Scripts\python.exe)) {
    Write-Host 'First run: setting up a Python environment...'
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv .venv } else { python -m venv .venv }
}
& .\.venv\Scripts\python.exe -m pip install --quiet --disable-pip-version-check -r requirements.txt
& .\.venv\Scripts\python.exe app.py --open

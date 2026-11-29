# One-shot setup for the Claude WhatsApp inbox (Windows). All the logic is in setup.py; this is the
# PowerShell entry point:   .\setup.ps1 [-backend bridge] [--accept-bridge-risk] [--no-voice] [--name X] [--check]
# If scripts are blocked: powershell -ExecutionPolicy Bypass -File .\setup.ps1
Set-Location -Path $PSScriptRoot
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
  Write-Host "Python 3.9+ is needed to start: winget install Python.Python.3.12  (then open a new terminal)"
  exit 1
}
& $py.Source setup.py @args
exit $LASTEXITCODE

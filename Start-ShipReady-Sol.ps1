param([switch]$Verify)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
# Explicit SOL entrypoint shares the ordinary personal launcher and data
# scope. Never change an explicit provider or operator's SOL opt-out.
if (!$env:SHIPREADY_MODEL_MODE) { $env:SHIPREADY_MODEL_MODE = 'sol' }
if ($Verify) { & (Join-Path $PSScriptRoot 'Start-ShipReady.ps1') --verify-sol; exit $LASTEXITCODE }
& (Join-Path $PSScriptRoot 'Start-ShipReady.ps1') --personal @args
exit $LASTEXITCODE

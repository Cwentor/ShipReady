$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$runtime = Join-Path $env:USERPROFILE 'Downloads\FlowPilot-Local\runtime'
$ollama = Join-Path $runtime 'ollama\ollama.exe'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$model = 'qwen3.5:9b-q4_K_M'
$owned = $null
$code = 0
try {
    if (!(Test-Path -LiteralPath $python)) { throw 'ShipReady Python environment missing.' }
    $env:OLLAMA_HOST = '127.0.0.1:11434'
    $env:OLLAMA_MODELS = Join-Path $runtime 'models'
    $env:OLLAMA_NUM_PARALLEL = '1'
    $env:OLLAMA_CONTEXT_LENGTH = '4096'
    $env:OLLAMA_MAX_LOADED_MODELS = '1'
    $env:OLLAMA_KEEP_ALIVE = '15m'
    $env:SHIPREADY_LIVE_ENABLED = '1'
    $env:SHIPREADY_API_BASE_URL = 'http://127.0.0.1:11434/v1'
    $env:SHIPREADY_MODEL = $model
    $env:SHIPREADY_API_KEY = 'ollama-local-placeholder'
    $env:SHIPREADY_MODEL_ALLOW_LOOPBACK_HTTP = '1'
    $env:SHIPREADY_MODEL_TIMEOUT_S = '90'
    $env:SHIPREADY_MODEL_MAX_TOKENS = '2048'
    $env:SHIPREADY_MODEL_MAX_RETRIES = '0'
    $env:SHIPREADY_MODEL_CALL_BUDGET = '1'
    # V6 dedicated lane keeps generic API configuration independent.
    $env:SHIPREADY_QWEN_ENABLED = '1'
    $env:SHIPREADY_QWEN_BASE_URL = 'http://127.0.0.1:11434/v1'
    $env:SHIPREADY_QWEN_MODEL = $model
    $env:SHIPREADY_QWEN_TIMEOUT_S = '90'
    $env:SHIPREADY_QWEN_MAX_TOKENS = '2048'
    try { $tags = Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 } catch { $tags = $null }
    if (!$tags) {
        if (!(Test-Path -LiteralPath $ollama)) { throw 'Local Ollama runtime missing. Keep Downloads\FlowPilot-Local\runtime.' }
        if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) { throw 'Port 11434 is occupied by another service.' }
        $logs = Join-Path $PSScriptRoot 'var\qwen-launch'
        New-Item -ItemType Directory -Path $logs -Force | Out-Null
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $owned = Start-Process -FilePath $ollama -ArgumentList 'serve' -WorkingDirectory (Split-Path $ollama) -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs "$stamp.out.log") -RedirectStandardError (Join-Path $logs "$stamp.err.log")
        for ($i = 0; $i -lt 60; $i++) {
            try { $tags = Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2; break } catch { if ($owned.HasExited) { throw 'Ollama exited.' }; Start-Sleep -Seconds 1 }
        }
    }
    if (!($tags.models | Where-Object name -CEQ $model)) { throw 'Local Qwen model not found. No model is downloaded automatically.' }
    Write-Host "Local Qwen ready: $model"
    Write-Host 'Open http://127.0.0.1:7860 and choose the actual model option for the built-in fixture.'
    & $python -m scripts.launch
    $code = $LASTEXITCODE
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $code = 1
} finally {
    if ($owned -and !$owned.HasExited) { Stop-Process -InputObject $owned -ErrorAction SilentlyContinue }
}
if ($code -ne 0) { Read-Host 'Press Enter to close' | Out-Null }
exit $code

# Clean and archive everything in Private Intake with a model on this computer.
param(
    [string]$Root = (Join-Path $PSScriptRoot "..\..\private-data"),
    [string]$Model = "qwen/qwen3.5-9b",
    [string]$ModelFile = (Join-Path $HOME ".lmstudio\models\lmstudio-community\Qwen3.5-9B-GGUF\Qwen3.5-9B-Q8_0.gguf"),
    [int]$Port = 1234
)
$repo = Split-Path $PSScriptRoot -Parent
$env:PYTHONPATH = Join-Path $repo "src"
$python = Join-Path $repo ".venv\pkv-mcp\Scripts\python.exe"
$loaded = $false
$started = $false

# LM Studio can write prompts to its log. Stop unless that is switched off.
$settings = Join-Path $HOME ".lmstudio\.internal\http-server-config.json"
if (-not (Test-Path $settings) -or (Get-Content $settings -Raw | ConvertFrom-Json).logSensitiveData -ne $false) {
    throw "Turn off prompt logging in LM Studio's server settings before processing private files."
}
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $Port is already in use. Stop that server first."
}
try {
    lms server start --port $Port --bind 127.0.0.1
    if ($LASTEXITCODE) { throw "The local model server did not start." }
    $started = $true
    lms load $Model -c 32768 --gpu max --identifier $Model --parallel 1 -y
    if ($LASTEXITCODE) { throw "The local model did not load." }
    $loaded = $true
    & $python -B -m pkv --root $Root intake process --zone private --port $Port --model $Model --model-file $ModelFile
}
finally {
    if ($loaded) { lms unload $Model }
    if ($started) { lms server stop }
}

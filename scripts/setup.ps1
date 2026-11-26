[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoModels
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$SantroHome = if ($env:SANTRO_HOME) { $env:SANTRO_HOME } else { Join-Path $HOME ".santro" }

function Invoke-SetupStep([string]$Title, [scriptblock]$Action) {
    Write-Host "`n==> $Title" -ForegroundColor Cyan
    if ($DryRun) { Write-Host "DRY RUN: skipped" -ForegroundColor Yellow; return }
    & $Action
}

Write-Host "Santro setup (Windows)" -ForegroundColor Green
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if ($DryRun) {
        Write-Host "DRY RUN: would install uv using the official Astral installer."
    } else {
        Write-Host "Installing uv from Astral's official installer..."
        powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw "uv installation did not add uv to PATH. Restart PowerShell and rerun setup." }
    }
} else { Write-Host "uv: $((uv --version).Trim())" }

if (Get-Command ollama -ErrorAction SilentlyContinue) {
    Write-Host "Ollama: installed"
} else {
    Write-Warning "Ollama is not installed. Install it from https://ollama.com/download and rerun setup to pull local models."
}

Invoke-SetupStep "Create Santro home and starter config" {
    New-Item -ItemType Directory -Force -Path $SantroHome | Out-Null
    $config = Join-Path $SantroHome "santro.toml"
    if (-not (Test-Path $config)) { Copy-Item (Join-Path $RepoRoot "santro.example.toml") $config }
    else { Write-Host "Existing config kept: $config" }
}

$voice = $false
if (-not $DryRun -and -not [Console]::IsInputRedirected) {
    $answer = Read-Host "Install the optional voice dependencies? (y/N)"
    $voice = $answer -match '^(y|yes)$'
}
Invoke-SetupStep "Sync Python environment" {
    Push-Location $RepoRoot
    try { if ($voice) { uv sync --extra voice } else { uv sync } }
    finally { Pop-Location }
}
Invoke-SetupStep "Initialize Santro Core" {
    Push-Location $RepoRoot
    try { $env:SANTRO_HOME = $SantroHome; uv run python -m santro init }
    finally { Pop-Location }
}
Invoke-SetupStep "Install Playwright Chromium" {
    Push-Location (Join-Path $RepoRoot "app")
    try { pnpm exec playwright install chromium }
    finally { Pop-Location }
}
Invoke-SetupStep "Detect hardware and recommend a profile" {
    Push-Location $RepoRoot
    try {
        $env:SANTRO_HOME = $SantroHome
        $benchmarkArgs = @()
        if ($NoModels -or $DryRun) { $benchmarkArgs += "--no-models" }
        uv run python scripts/benchmark.py @benchmarkArgs
    }
    finally { Pop-Location }
}

if (-not $NoModels -and (Get-Command ollama -ErrorAction SilentlyContinue)) {
    if ($DryRun) {
        Write-Host "DRY RUN: would pull main/router/embed Ollama models for the recommended profile."
    } else {
        $benchmark = Get-Content (Join-Path $SantroHome "benchmark.json") -Raw | ConvertFrom-Json
        $profileModels = @{
            turbo = @("qwen3:14b", "qwen3:1.7b", "bge-m3")
            balanced = @("qwen3:8b", "qwen3:1.7b", "bge-m3")
            lite = @("qwen3:4b", "nomic-embed-text")
        }
        foreach ($model in $profileModels[$benchmark.recommended_profile]) { ollama pull $model }
    }
} elseif (-not $NoModels) {
    Write-Host "Model download skipped until Ollama is installed."
}

Write-Host "`nSantro setup summary" -ForegroundColor Green
Write-Host "Repository : $RepoRoot"
Write-Host "Santro home: $SantroHome"
Write-Host "Config     : $(Join-Path $SantroHome 'santro.toml')"
Write-Host "Benchmark : $(Join-Path $SantroHome 'benchmark.json')"
Write-Host "Next       : uv run python -m santro serve"

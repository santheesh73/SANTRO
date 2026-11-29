<#
.SYNOPSIS
Set up Santro on Windows. Safe to run again: every step checks before it changes anything.

.DESCRIPTION
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1             # interactive
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Voice      # also install voice
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -DryRun     # change nothing
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -NoModels   # no Ollama test or downloads

It installs uv (Astral's official installer) if it's missing. It never installs system software
such as Ollama: it tells you where to get it instead.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$NoModels,
    [switch]$Voice,
    [switch]$NoVoice
)

# Works on Windows PowerShell 5.1 and PowerShell 7. Kept ASCII-only: 5.1 reads BOM-less files as ANSI.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$SantroHome = if ($env:SANTRO_HOME) { $env:SANTRO_HOME } else { Join-Path $HOME ".santro" }
$env:SANTRO_HOME = $SantroHome
$Summary = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Status, [string]$Name, [string]$Detail = "") {
    $Summary.Add([pscustomobject]@{ Status = $Status; Name = $Name; Detail = $Detail })
}
function Write-Step([string]$Title) { Write-Host "`n==> $Title" -ForegroundColor Cyan }
function Write-Would([string]$What) { Write-Host "dry run: would $What" -ForegroundColor Yellow }

# Run a native command; $true if it exited 0. Optional steps report failures instead of stopping.
function Invoke-Native([scriptblock]$Command) {
    try {
        & $Command | Out-Host  # shown, not returned: a function's output would join the bool
        return ($LASTEXITCODE -eq 0 -or $null -eq $LASTEXITCODE)
    } catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
        return $false
    }
}

Write-Host "Santro setup (Windows, home: $SantroHome)" -ForegroundColor Green

# ----------------------------------------------------------------------------- uv
Write-Step "uv (Python package manager)"
if (Get-Command uv -ErrorAction SilentlyContinue) {
    $uvVersion = (uv --version | Out-String).Trim()
    Write-Host "found $uvVersion"
    Add-Result ok "uv" $uvVersion
} elseif ($DryRun) {
    Write-Would "install uv with https://astral.sh/uv/install.ps1"
    Add-Result skipped "uv" "dry run"
} else {
    Write-Host "Installing uv with Astral's official installer..."
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$HOME\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv was installed but isn't on PATH. Open a new PowerShell window and run setup again."
    }
    Add-Result ok "uv" "installed $((uv --version | Out-String).Trim())"
}

# ----------------------------------------------------------------------------- Ollama
Write-Step "Ollama (runs the local models)"
$ollamaUp = $false
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 2 | Out-Null
        $ollamaUp = $true
        Write-Host "installed and running"
        Add-Result ok "Ollama" "running"
    } catch {
        Write-Host "installed but not running. Open the Ollama app (or run 'ollama serve')," -ForegroundColor Yellow
        Write-Host "then run setup again to download the models." -ForegroundColor Yellow
        Add-Result warn "Ollama" "installed, not running"
    }
} else {
    Write-Host "not installed. Install it from https://ollama.com/download, then run setup again." -ForegroundColor Yellow
    Add-Result warn "Ollama" "not installed: https://ollama.com/download"
}

# ----------------------------------------------------------------------------- home
Write-Step "Santro home and settings"
$config = Join-Path $SantroHome "santro.toml"
if (Test-Path $config) {
    Write-Host "keeping your settings: $config"
    Add-Result ok "Settings" "kept existing santro.toml"
} elseif ($DryRun) {
    Write-Would "create $config from santro.example.toml"
    Add-Result skipped "Settings" "dry run"
} else {
    New-Item -ItemType Directory -Force -Path $SantroHome | Out-Null
    Copy-Item (Join-Path $Root "santro.example.toml") $config
    Write-Host "created $config (edit it, or use the app's Settings)"
    Add-Result ok "Settings" "created santro.toml"
}

# ----------------------------------------------------------------------------- Python
Write-Step "Python environment"
$withVoice = $Voice.IsPresent
if (-not $Voice -and -not $NoVoice -and -not $DryRun -and -not [Console]::IsInputRedirected) {
    $answer = Read-Host "Install voice (microphone, wake word, speech)? It's about 1 GB. [y/N]"
    $withVoice = $answer -match '^(y|yes)$'
}
$syncArgs = @("sync", "--project", $Root)
if ($withVoice) { $syncArgs += @("--extra", "voice") }
if ($DryRun) {
    Write-Would "run: uv $($syncArgs -join ' ')"
    Add-Result skipped "Python packages" "dry run"
    Write-Would "run: uv run santro init"
    Add-Result skipped "Santro init" "dry run"
} else {
    if (-not (Invoke-Native { uv @syncArgs })) { throw "uv sync failed; see the output above." }
    $detail = if ($withVoice) { "with voice" } else { "without voice (rerun with -Voice to add it)" }
    Add-Result ok "Python packages" $detail
    if (Invoke-Native { uv run --project $Root santro init }) {
        Add-Result ok "Santro init" "database, auth token, folders"
    } else { Add-Result failed "Santro init" "see the output above" }
}

# ----------------------------------------------------------------------------- browser
Write-Step "Chromium for the browser tools"
if ($DryRun) {
    Write-Would "run: uv run playwright install chromium"
    Add-Result skipped "Chromium" "dry run"
} elseif (Invoke-Native { uv run --project $Root playwright install chromium }) {
    Add-Result ok "Chromium"
} else { Add-Result failed "Chromium" "see the output above" }

# ----------------------------------------------------------------------------- benchmark
Write-Step "Hardware benchmark"
$benchmark = Join-Path $Root "scripts\benchmark.py"
$benchArgs = @("run", "--project", $Root, "python", $benchmark)
if ($NoModels -or -not $ollamaUp) { $benchArgs += "--no-models" }
if ($DryRun) {
    # Detecting hardware changes nothing, so a dry run still shows the recommendation.
    if ((Get-Command uv -ErrorAction SilentlyContinue) -and (Test-Path (Join-Path $Root ".venv"))) {
        uv run --no-sync --project $Root python $benchmark --no-models --dry-run | Select-Object -Last 1
    } else { Write-Would "run: uv $($benchArgs -join ' ')" }
    Add-Result skipped "Benchmark" "dry run (benchmark.json not written)"
} elseif (Invoke-Native { uv @benchArgs }) {
    $profileName = "?"
    try {
        $profileName = (Get-Content (Join-Path $SantroHome "benchmark.json") -Raw | ConvertFrom-Json).recommended_profile
    } catch { }
    Add-Result ok "Benchmark" "recommended profile: $profileName"
} else { Add-Result failed "Benchmark" "see the output above" }

# ----------------------------------------------------------------------------- models
Write-Step "Local models"
if ($NoModels) {
    Write-Host "skipped (-NoModels)"
    Add-Result skipped "Models" "-NoModels"
} elseif (-not $ollamaUp) {
    Write-Host "skipped until Ollama is running"
    Add-Result warn "Models" "needs Ollama running"
} elseif ($DryRun) {
    Write-Would "ollama pull the models for your profile"
    Add-Result skipped "Models" "dry run"
} else {
    $models = @(uv run --project $Root python $benchmark --models | Where-Object { $_.Trim() })
    $pulled = @()
    foreach ($model in $models) {
        Write-Host "ollama pull $model"
        if (Invoke-Native { ollama pull $model }) { $pulled += $model }
        else { Add-Result failed "Model $model" "ollama pull failed" }
    }
    $detail = if ($pulled.Count) { $pulled -join " " } else { "none" }
    Add-Result ok "Models" $detail
}

# ----------------------------------------------------------------------------- summary
Write-Host "`nSummary" -ForegroundColor Green
$failed = $false
foreach ($row in $Summary) {
    switch ($row.Status) {
        "ok" { $mark = "[ok]"; $color = "Green" }
        "warn" { $mark = "[!!]"; $color = "Yellow" }
        "skipped" { $mark = "[--]"; $color = "Gray" }
        default { $mark = "[xx]"; $color = "Red"; $failed = $true }
    }
    Write-Host ("  {0} {1,-16} {2}" -f $mark, $row.Name, $row.Detail) -ForegroundColor $color
}
Write-Host "`nStart Santro: uv run santro   (then open the app)"
if ($failed) { exit 1 }
exit 0

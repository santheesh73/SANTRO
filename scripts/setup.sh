#!/usr/bin/env bash
set -euo pipefail

DRY_RUN=0
NO_MODELS=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --no-models) NO_MODELS=1 ;;
    -h|--help) echo "Usage: scripts/setup.sh [--dry-run] [--no-models]"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANTRO_HOME="${SANTRO_HOME:-$HOME/.santro}"
export SANTRO_HOME

run_step() {
  local title="$1"; shift
  printf '\n==> %s\n' "$title"
  if (( DRY_RUN )); then printf 'DRY RUN: skipped\n'; return 0; fi
  "$@"
}

echo "Santro setup ($(uname -s))"
if ! command -v uv >/dev/null 2>&1; then
  if (( DRY_RUN )); then
    echo "DRY RUN: would install uv using Astral's official installer."
  else
    echo "Installing uv from Astral's official installer..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    command -v uv >/dev/null 2>&1 || { echo "uv was installed but is not on PATH; open a new shell and rerun setup." >&2; exit 1; }
  fi
else
  echo "uv: $(uv --version)"
fi

if command -v ollama >/dev/null 2>&1; then
  echo "Ollama: installed"
else
  echo "Ollama is not installed. Install from https://ollama.com/download; setup will not install system software."
fi

setup_home() {
  mkdir -p "$SANTRO_HOME"
  if [[ ! -e "$SANTRO_HOME/santro.toml" ]]; then
    cp "$ROOT/santro.example.toml" "$SANTRO_HOME/santro.toml"
  else
    echo "Existing config kept: $SANTRO_HOME/santro.toml"
  fi
}
run_step "Create Santro home and starter config" setup_home

VOICE=0
if (( ! DRY_RUN )) && [[ -t 0 ]]; then
  read -r -p "Install the optional voice dependencies? (y/N) " answer || answer=""
  [[ "$answer" =~ ^([yY]|[yY][eE][sS])$ ]] && VOICE=1 || true
fi
sync_python() {
  cd "$ROOT"
  if (( VOICE )); then uv sync --extra voice; else uv sync; fi
}
run_step "Sync Python environment" sync_python

initialize_core() { cd "$ROOT"; uv run python -m santro init; }
run_step "Initialize Santro Core" initialize_core

install_browser() { cd "$ROOT/app"; pnpm exec playwright install chromium; }
run_step "Install Playwright Chromium" install_browser

benchmark() {
  cd "$ROOT"
  if (( NO_MODELS || DRY_RUN )); then uv run python scripts/benchmark.py --no-models
  else uv run python scripts/benchmark.py
  fi
}
run_step "Detect hardware and recommend a profile" benchmark

if (( ! NO_MODELS )) && command -v ollama >/dev/null 2>&1; then
  if (( DRY_RUN )); then
    echo "DRY RUN: would pull main/router/embed Ollama models for the recommended profile."
  else
    PROFILE="$(python3 -c 'import json,os; print(json.load(open(os.path.join(os.environ["SANTRO_HOME"],"benchmark.json")))["recommended_profile"])')"
    case "$PROFILE" in
      turbo) MODELS=(qwen3:14b qwen3:1.7b bge-m3) ;;
      balanced) MODELS=(qwen3:8b qwen3:1.7b bge-m3) ;;
      *) MODELS=(qwen3:4b nomic-embed-text) ;;
    esac
    for model in "${MODELS[@]}"; do ollama pull "$model"; done
  fi
elif (( ! NO_MODELS )); then
  echo "Model download skipped until Ollama is installed."
fi

if [[ "$(uname -s)" == Linux* ]]; then
  echo "Linux voice/media packages (install with your distribution package manager): portaudio19-dev, espeak-ng, playerctl."
fi
printf '\nSantro setup summary\nRepository : %s\nSantro home: %s\nConfig     : %s\nBenchmark : %s\nNext       : uv run python -m santro serve\n' \
  "$ROOT" "$SANTRO_HOME" "$SANTRO_HOME/santro.toml" "$SANTRO_HOME/benchmark.json"

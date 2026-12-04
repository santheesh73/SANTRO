#!/usr/bin/env bash
# Set up Santro on macOS or Linux. Safe to run again: every step checks before it changes anything.
#
#   scripts/setup.sh                 # interactive
#   scripts/setup.sh --voice         # also install the voice extra, without asking
#   scripts/setup.sh --dry-run       # print what would happen, change nothing
#   scripts/setup.sh --no-models     # skip the Ollama speed test and model downloads
#
# It installs uv (Astral's official installer) if it's missing. It never installs system software
# such as Ollama or apt packages: it tells you the command instead.
set -euo pipefail

DRY_RUN=0
NO_MODELS=0
VOICE=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --no-models) NO_MODELS=1 ;;
    --voice) VOICE=1 ;;
    --no-voice) VOICE=0 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANTRO_HOME="${SANTRO_HOME:-$HOME/.santro}"
export SANTRO_HOME
OS="$(uname -s)"

if [[ -t 1 ]]; then BOLD=$'\e[1m'; GREEN=$'\e[32m'; YELLOW=$'\e[33m'; RED=$'\e[31m'; OFF=$'\e[0m'
else BOLD=""; GREEN=""; YELLOW=""; RED=""; OFF=""; fi

SUMMARY=()
note() { SUMMARY+=("$1|$2|$3"); }                # status|step|detail
say() { printf '%s\n' "$*"; }
step() { printf '\n%s==> %s%s\n' "$BOLD" "$1" "$OFF"; }
would() { say "${YELLOW}dry run:${OFF} would $*"; }

# Run an optional step: a failure is reported in the summary instead of stopping setup.
attempt() {
  local name="$1"; shift
  if "$@"; then note ok "$name" ""; else note failed "$name" "see the output above"; fi
}

say "${BOLD}Santro setup${OFF} ($OS, home: $SANTRO_HOME)"

# ----------------------------------------------------------------------------- uv
step "uv (Python package manager)"
if command -v uv >/dev/null 2>&1; then
  say "found $(uv --version)"; note ok "uv" "$(uv --version)"
elif (( DRY_RUN )); then
  would "install uv with https://astral.sh/uv/install.sh"; note skipped "uv" "dry run"
else
  say "Installing uv with Astral's official installer…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  if ! command -v uv >/dev/null 2>&1; then
    say "${RED}uv was installed but isn't on PATH. Open a new terminal and run setup again.${OFF}"
    exit 1
  fi
  note ok "uv" "installed $(uv --version)"
fi

# ----------------------------------------------------------------------------- Ollama
step "Ollama (runs the local models)"
OLLAMA_UP=0
if command -v ollama >/dev/null 2>&1; then
  if curl -fsS --max-time 2 http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
    OLLAMA_UP=1; say "installed and running"; note ok "Ollama" "running"
  else
    say "${YELLOW}installed but not running.${OFF} Start it (open the Ollama app, or run 'ollama serve'),"
    say "then run setup again to download the models."
    note warn "Ollama" "installed, not running"
  fi
else
  say "${YELLOW}not installed.${OFF} Install it from https://ollama.com/download, then run setup again."
  note warn "Ollama" "not installed: https://ollama.com/download"
fi

# ----------------------------------------------------------------------------- home
step "Santro home and settings"
if [[ -e "$SANTRO_HOME/santro.toml" ]]; then
  say "keeping your settings: $SANTRO_HOME/santro.toml"; note ok "Settings" "kept existing santro.toml"
elif (( DRY_RUN )); then
  would "create $SANTRO_HOME/santro.toml from santro.example.toml"; note skipped "Settings" "dry run"
else
  mkdir -p "$SANTRO_HOME"
  cp "$ROOT/santro.example.toml" "$SANTRO_HOME/santro.toml"
  say "created $SANTRO_HOME/santro.toml (edit it, or use the app's Settings)"
  note ok "Settings" "created santro.toml"
fi

# ----------------------------------------------------------------------------- Python
step "Python environment"
if [[ -z "$VOICE" ]]; then
  VOICE=0
  if (( ! DRY_RUN )) && [[ -t 0 ]]; then
    read -r -p "Install voice (microphone, wake word, speech)? It's about 1 GB. [y/N] " answer || answer=""
    [[ "$answer" =~ ^([yY]|[yY][eE][sS])$ ]] && VOICE=1
  fi
fi
SYNC=(uv sync --project "$ROOT")
(( VOICE )) && SYNC+=(--extra voice)
if (( DRY_RUN )); then
  would "run: ${SYNC[*]}"; note skipped "Python packages" "dry run"
else
  "${SYNC[@]}"
  note ok "Python packages" "$( (( VOICE )) && echo "with voice" || echo "without voice (rerun with --voice to add it)")"
fi

if (( DRY_RUN )); then
  would "run: uv run santro init"; note skipped "Santro init" "dry run"
else
  (cd "$ROOT" && uv run santro init) && note ok "Santro init" "database, auth token, folders" \
    || { note failed "Santro init" "see the output above"; }
fi

# ----------------------------------------------------------------------------- browser
step "Chromium for the browser tools"
if (( DRY_RUN )); then
  would "run: uv run playwright install chromium"; note skipped "Chromium" "dry run"
else
  attempt "Chromium" bash -c "cd '$ROOT' && uv run playwright install chromium"
fi

# ----------------------------------------------------------------------------- benchmark
step "Hardware benchmark"
BENCH=(uv run --project "$ROOT" python "$ROOT/scripts/benchmark.py")
(( NO_MODELS || ! OLLAMA_UP )) && BENCH+=(--no-models)
if (( DRY_RUN )); then
  # Detecting hardware changes nothing, so a dry run still shows the recommendation.
  if command -v uv >/dev/null 2>&1 && [[ -d "$ROOT/.venv" ]]; then
    uv run --no-sync --project "$ROOT" python "$ROOT/scripts/benchmark.py" --no-models --dry-run \
      | tail -n 1
  else
    would "run: ${BENCH[*]}"
  fi
  note skipped "Benchmark" "dry run (benchmark.json not written)"
else
  if "${BENCH[@]}"; then
    PROFILE="$(python3 -c 'import json,os,sys; print(json.load(open(os.path.join(os.environ["SANTRO_HOME"],"benchmark.json")))["recommended_profile"])' 2>/dev/null || echo "?")"
    note ok "Benchmark" "recommended profile: $PROFILE"
  else
    note failed "Benchmark" "see the output above"
  fi
fi

# ----------------------------------------------------------------------------- models
step "Local models"
if (( NO_MODELS )); then
  say "skipped (--no-models)"; note skipped "Models" "--no-models"
elif (( ! OLLAMA_UP )); then
  say "skipped until Ollama is running"; note warn "Models" "needs Ollama running"
elif (( DRY_RUN )); then
  would "ollama pull the models for your profile"; note skipped "Models" "dry run"
else
  pulled=""
  # (a while-read loop, not mapfile: macOS still ships bash 3.2)
  while IFS= read -r model; do
    [[ -z "$model" ]] && continue
    say "ollama pull $model"
    if ollama pull "$model" </dev/null; then pulled="$pulled $model"
    else note failed "Model $model" "ollama pull failed"; fi
  done < <(uv run --project "$ROOT" python "$ROOT/scripts/benchmark.py" --models)
  note ok "Models" "${pulled:- none}"
fi

# ----------------------------------------------------------------------------- system packages
if [[ "$OS" == Linux* ]]; then
  step "System packages (Linux)"
  missing=""
  if (( VOICE )); then
    ldconfig -p 2>/dev/null | grep -q libportaudio || missing="$missing portaudio19-dev"
    command -v espeak-ng >/dev/null 2>&1 || missing="$missing espeak-ng"
  fi
  command -v playerctl >/dev/null 2>&1 || missing="$missing playerctl"
  command -v wmctrl >/dev/null 2>&1 || missing="$missing wmctrl"
  if [[ -n "$missing" ]]; then
    say "Santro uses these; install them with your package manager, e.g.:"
    say "  sudo apt install${missing}"
    note warn "System packages" "missing:${missing}"
  else
    say "all present"; note ok "System packages" "all present"
  fi
fi

# ----------------------------------------------------------------------------- summary
printf '\n%sSummary%s\n' "$BOLD" "$OFF"
failed=0
for row in "${SUMMARY[@]}"; do
  IFS='|' read -r status name detail <<<"$row"
  case "$status" in
    ok) mark="${GREEN}✓${OFF}" ;;
    warn) mark="${YELLOW}!${OFF}" ;;
    skipped) mark="-" ;;
    *) mark="${RED}✗${OFF}"; failed=1 ;;
  esac
  printf '  %s %-16s %s\n' "$mark" "$name" "$detail"
done
printf '\nStart Santro: %suv run santro%s   (then open the app)\n' "$BOLD" "$OFF"
exit "$failed"

#!/usr/bin/env bash
# Starts the speech service on this machine's GPU, for the hub's [speech] url = "ws://127.0.0.1:8790".
# Extra arguments go to sufler-speech, e.g. --whisper medium or --device cuda:1.
set -euo pipefail
cd "$(dirname "$0")/../speech"

command -v uv >/dev/null || { echo "start-speech.sh needs 'uv' on PATH"; exit 1; }
command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1 \
    || { echo "No NVIDIA GPU found (nvidia-smi). Pass --device cpu to run without one, slowly."; \
         [[ " $* " == *" --device cpu "* ]] || exit 1; }

echo "== installing the models' libraries if needed (several GB the first time)"
uv sync --extra engine
echo "== starting sufler-speech; models download to ~/.local/share/sufler-speech on first run"
exec uv run --extra engine sufler-speech "$@"

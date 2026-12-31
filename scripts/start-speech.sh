#!/usr/bin/env bash
# Starts the speech service on this machine's GPU, or on its CPU with a smaller model, for the hub's [speech] url = "ws://127.0.0.1:8790".
# Extra arguments go to sufler-speech, e.g. --whisper medium or --device cuda:1.
# With no GPU the model is SUFLER_CPU_WHISPER (sufler serve sets it from settings.json), else small.
set -euo pipefail
cd "$(dirname "$0")/../speech"

command -v uv >/dev/null || { echo "start-speech.sh needs 'uv' on PATH"; exit 1; }
args=("$@")
if ! { command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; } \
    && [[ " $* " != *" --device "* ]]; then
    # The hub sends sound to the laptop's CPU only on mains power, and only with no server.
    whisper="${SUFLER_CPU_WHISPER:-small}"
    echo "No NVIDIA GPU found (nvidia-smi): starting on the CPU with the smaller model '$whisper'."
    args=(--device cpu --whisper "$whisper" "$@")
fi

echo "== installing the models' libraries if needed (several GB the first time)"
uv sync --extra engine
echo "== starting sufler-speech; models download to ~/.local/share/sufler-speech on first run"
exec uv run --extra engine sufler-speech "${args[@]}"

#!/usr/bin/env bash
# Starts a vision model that reads screenshots of a coding task, for a provider with a vision_model:
#   scripts/start-vision.sh server|laptop [extra llama-server arguments]
# server: Qwen3.8-27B UD-Q6_K (22 GB) on 0.0.0.0, for the network; clients must send the key in
#         SUFLER_VISION_TOKEN (the provider's key_env), which has to be set.
# laptop: Qwen3.8-27B UD-IQ2_XXS (7.2 GB, 9.5 GB of GPU memory), on 127.0.0.1, beside the speech
#         models on a 16 GB GPU.
# Both answer on port 8196 (PORT=...). The model and its image encoder (0.9 GB) download once into
# ~/.local/share/sufler-vision (VISION_DIR=...); GGUF=path uses a model file you already have.
# Needs llama.cpp's llama-server on PATH, or its path in LLAMA_SERVER.
# On 20 test pages the two read 0.4% and 0.7% of characters wrong (scripts/measure-vision.sh).
set -euo pipefail

REPO="unsloth/Qwen3.8-27B-GGUF"
REVISION="4af51b3542f775b0a8e4b310bfb3f17e01c306c9"
role="${1:-}"
[[ "$role" == server || "$role" == laptop ]] || { sed -n '2,11p' "$0"; exit 1; }
shift
server="${LLAMA_SERVER:-llama-server}"
dir="${VISION_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/sufler-vision}"
port="${PORT:-8196}"

echo "== checking prerequisites"
command -v "$server" >/dev/null || { echo "start-vision.sh needs llama.cpp's llama-server on PATH, or LLAMA_SERVER=/path/to/llama-server"; exit 1; }
command -v curl >/dev/null || { echo "start-vision.sh needs 'curl'"; exit 1; }
[[ -z "${GGUF:-}" || -f "${GGUF:-}" ]] || { echo "no such model file: $GGUF"; exit 1; }
# On the network the model would serve anyone who finds the port, as the speech service would.
[[ "$role" == laptop || -n "${SUFLER_VISION_TOKEN:-}" ]] || { echo "server mode needs a key in SUFLER_VISION_TOKEN"; exit 1; }

fetch() {
    local name="$1"
    if [[ ! -f "$dir/$name" ]]; then
        echo "== downloading $name into $dir"
        mkdir -p "$dir"
        curl -fL --progress-bar -o "$dir/$name.part" "https://huggingface.co/$REPO/resolve/$REVISION/$name"
        mv "$dir/$name.part" "$dir/$name"
    fi
}

if [[ "$role" == server ]]; then
    file="Qwen3.8-27B-UD-Q6_K.gguf" host="0.0.0.0" ctx=16384
else
    file="Qwen3.8-27B-UD-IQ2_XXS.gguf" host="127.0.0.1" ctx=8192
fi
model="${GGUF:-$dir/$file}"
[[ -n "${GGUF:-}" ]] || fetch "$file"
fetch "mmproj-F16.gguf"

args=(-m "$model" --mmproj "$dir/mmproj-F16.gguf" --host "$host" --port "$port" -c "$ctx" -ngl 99 -fa on
      --jinja --reasoning-budget 0 --parallel 1 --alias qwen3.8-27b)
[[ "$role" == laptop ]] || args+=(--api-key "$SUFLER_VISION_TOKEN")
echo "== starting $(basename "$model") on $host:$port (model name for config.toml: qwen3.8-27b)"
exec "$server" "${args[@]}" "$@"

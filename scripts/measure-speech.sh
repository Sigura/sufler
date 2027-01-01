#!/usr/bin/env bash
# One measured run of the speech service with the real models on this machine's GPU:
#   scripts/measure-speech.sh RECORDING [sufler-speech arguments, e.g. --whisper medium]
# Plays RECORDING into the service as the "others" stream at real time and prints, per piece,
# its length, the seconds from its end to its text, the language and the voice group; then the
# median and the worst delay and the GPU memory used. Languages: LANGUAGES=en,ru by default.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${MEASURE_PORT:-8799}"
START_TIMEOUT_S="${MEASURE_START_TIMEOUT_S:-1800}"
# How long the last pieces may take after the recording ends.
END_TIMEOUT_S="${MEASURE_END_TIMEOUT_S:-120}"

[[ $# -ge 1 ]] || { echo "usage: scripts/measure-speech.sh RECORDING [sufler-speech arguments]"; exit 1; }
# A path you give is taken from the folder you ran the script in ($OLDPWD after the cd).
recording="$(cd "$OLDPWD" && realpath -m -- "$1")"
shift

echo "== checking prerequisites"
for tool in uv ffmpeg nvidia-smi setsid; do
    command -v "$tool" >/dev/null || { echo "measure-speech.sh needs '$tool' on PATH"; exit 1; }
done
nvidia-smi -L >/dev/null || { echo "nvidia-smi finds no GPU: run this on the GPU host"; exit 1; }
[[ -f "$recording" ]] || { echo "no such recording: $recording"; exit 1; }
[[ -x scripts/start-speech.sh ]] || { echo "scripts/start-speech.sh is missing"; exit 1; }
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
    echo "port $PORT is taken: stop what listens there or set MEASURE_PORT"
    exit 1
fi

work="$(mktemp -d)"
service=""
sampler=""
cleanup() {
    if [[ -n "$sampler" ]] && kill -0 "$sampler" 2>/dev/null; then kill "$sampler"; fi
    # The service runs in its own session, so its children (uv, python) stop with it.
    if [[ -n "$service" ]] && kill -0 -- "-$service" 2>/dev/null; then kill -- "-$service"; fi
    rm -rf "$work"
}
trap cleanup EXIT

gpu_used() {
    nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | awk '{ sum += $1 } END { print sum }'
}

echo "== converting the recording to 16 kHz mono"
ffmpeg -nostdin -loglevel error -i "$recording" -ac 1 -ar 16000 -f s16le "$work/sound.pcm"
[[ -s "$work/sound.pcm" ]] || { echo "the recording has no sound: $recording"; exit 1; }

before="$(gpu_used)"
echo "== GPU memory in use before the service starts: $before MiB"

echo "== starting the speech service on port $PORT (the first run downloads the models)"
setsid scripts/start-speech.sh --port "$PORT" "$@" >"$work/service.log" 2>&1 &
service=$!
waited=0
until grep -q "sufler-speech listens" "$work/service.log"; do
    if ! kill -0 "$service" 2>/dev/null; then
        echo "the speech service stopped before it listened; its output:"
        cat "$work/service.log"
        exit 1
    fi
    if (( waited >= START_TIMEOUT_S )); then
        echo "the speech service did not listen within $START_TIMEOUT_S s; its last output:"
        tail -n 20 "$work/service.log"
        exit 1
    fi
    sleep 1
    waited=$((waited + 1))
done
echo "   listening after $waited s"

( while true; do gpu_used >>"$work/gpu.txt"; sleep 1; done ) &
sampler=$!

echo "== playing the recording at real time as the \"others\" stream"
played=0
(cd speech && uv run python - "$work/sound.pcm" "$PORT" "${LANGUAGES:-en,ru}" "$END_TIMEOUT_S") <<'PY' || played=$?
import asyncio
import json
import os
import statistics
import sys
import time

from websockets.asyncio.client import connect

RATE, CHUNK_S = 16000, 0.1
path, port, languages = sys.argv[1], sys.argv[2], sys.argv[3].split(",")
end_timeout = float(sys.argv[4])


async def main() -> None:
    with open(path, "rb") as f:
        sound = f.read()
    step = int(RATE * CHUNK_S) * 2
    print(f"   {len(sound) / 2 / RATE:.1f} s of sound, languages {languages}", flush=True)
    print(f"{'piece':>5} {'start':>8} {'length':>7} {'delay':>7}  lang  voice", flush=True)
    delays: list[float] = []
    async with connect(f"ws://127.0.0.1:{port}") as ws:
        token = os.environ.get("SUFLER_SPEECH_TOKEN", "")
        await ws.send(json.dumps({"hello": "hub", "token": token, "languages": languages}))
        began = time.monotonic()

        async def listen() -> None:
            async for message in ws:
                m = json.loads(message)
                if m["type"] == "ended":
                    return
                if m["type"] != "phrase":
                    continue
                # Stream time of the piece's end against the clock: the wait for its text.
                delay = time.monotonic() - began - m["end"]
                delays.append(delay)
                print(
                    f"{len(delays):>5} {m['start']:>8.2f} {m['end'] - m['start']:>7.2f} "
                    f"{delay:>7.2f}  {m['lang']:<4}  {m['voice']}",
                    flush=True,
                )

        listener = asyncio.create_task(listen())
        for n, at in enumerate(range(0, len(sound), step)):
            await asyncio.sleep(max(0.0, began + n * CHUNK_S - time.monotonic()))
            await ws.send(b"\x01" + sound[at : at + step])
        await asyncio.sleep(max(0.0, began + len(sound) / 2 / RATE - time.monotonic()))
        await ws.send(json.dumps({"type": "end"}))
        try:
            # A service whose worker died never answers "end".
            await asyncio.wait_for(listener, end_timeout)
        except TimeoutError:
            sys.exit(f"the service did not finish within {end_timeout:.0f} s after the recording")
    if not delays:
        sys.exit("the service sent no piece: is there speech in the recording?")
    print(f"pieces: {len(delays)}")
    print(f"median delay, piece end to text: {statistics.median(delays):.2f} s")
    print(f"worst delay, piece end to text: {max(delays):.2f} s")


asyncio.run(main())
PY
if (( played != 0 )); then
    echo "the run failed; the speech service's last output:"
    tail -n 30 "$work/service.log"
    exit 1
fi

peak="$(sort -n "$work/gpu.txt" | tail -n 1)"
echo "GPU memory, peak during the run: $peak MiB; before the service: $before MiB; the service's share: $((peak - before)) MiB"
echo "GPU: $(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -n 1)"
echo "measure-speech.sh: done"

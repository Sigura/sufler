#!/usr/bin/env bash
# Laptop check (Plasma 5.27, X11): what a screenshot of the bound task window every 2 seconds costs,
# and whether you notice it while you work in that window.
#   scripts/laptop-check-shot-interval.sh [WINDOW_ID] [SECONDS] [INTERVAL]
# Without WINDOW_ID you click the window (a browser with a code page, say). SECONDS defaults to 60,
# INTERVAL to 2. Type and scroll in the window during the run. Send back the lines after "== result".
# Each shot starts ImageMagick's import, so the times are an upper bound for the hub's own capture.
set -euo pipefail

duration="${2:-60}"
interval="${3:-2}"

echo "== checking prerequisites"
for tool in import compare identify xdotool awk cmp; do
    command -v "$tool" >/dev/null || { echo "needs '$tool': sudo apt install imagemagick xdotool"; exit 1; }
done
[[ -n "${DISPLAY:-}" ]] || { echo "DISPLAY is not set: run this in your desktop session"; exit 1; }
[[ "${XDG_SESSION_TYPE:-x11}" == x11 ]] || { echo "this session is ${XDG_SESSION_TYPE}, not X11"; exit 1; }

if [[ -n "${1:-}" ]]; then
    window="$1"
else
    echo "click the window that holds the task"
    window="$(xdotool selectwindow)"
fi
echo "window: $window, $(xdotool getwindowname "$window")"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

now_ms() { echo $(($(date +%s%N) / 1000000)); }
# CPU time of this script's finished children (import, compare), in clock ticks: fields 16 and 17.
child_ticks() { awk '{print $16 + $17}' "/proc/$$/stat"; }

echo "== taking a shot every ${interval} s for ${duration} s: type and scroll in the window now"
shots=()
compares=()
changed=0
start="$(now_ms)"
ticks_before="$(child_ticks)"
while (($(now_ms) - start < duration * 1000)); do
    t0="$(now_ms)"
    import -window "$window" "ppm:$tmp/cur.ppm"
    t1="$(now_ms)"
    shots+=($((t1 - t0)))
    if [[ -f "$tmp/prev.ppm" ]] && ! cmp -s "$tmp/cur.ppm" "$tmp/prev.ppm"; then
        changed=$((changed + 1))
        status=0
        compare -metric AE -fuzz 2% "$tmp/cur.ppm" "$tmp/prev.ppm" null: 2>/dev/null || status=$?
        # compare exits 1 when the pictures differ and 2 on an error.
        [[ $status -le 1 ]] || { echo "compare failed on shot ${#shots[@]}"; exit 1; }
        compares+=($(($(now_ms) - t1)))
    fi
    mv "$tmp/cur.ppm" "$tmp/prev.ppm"
    rest=$((interval * 1000 - ($(now_ms) - t0)))
    if ((rest > 0)); then sleep "$(awk -v r="$rest" 'BEGIN {print r / 1000}')"; fi
done
wall_ms=$(($(now_ms) - start))
cpu_ms=$((($(child_ticks) - ticks_before) * 1000 / $(getconf CLK_TCK)))
size="$(identify -format '%wx%h' "$tmp/prev.ppm")"

read -r -p "did typing or scrolling in that window stutter during the run? [y/n] " stutter

# Prints "median MS, worst MS" of its arguments, or "none".
stats() {
    (($#)) || { echo none; return; }
    printf '%s\n' "$@" | sort -n | awk '{a[NR] = $1} END {printf "median %d ms, worst %d ms\n", a[int((NR + 1) / 2)], a[NR]}'
}

echo "== result"
echo "window ${size}, ${#shots[@]} shots in $((wall_ms / 1000)) s, ${changed} changed"
echo "shot: $(stats "${shots[@]}")"
echo "compare of a changed shot: $(stats "${compares[@]}")"
echo "cpu: $((cpu_ms * 100 / wall_ms))% of one core"
echo "stutter noticed: $stutter"

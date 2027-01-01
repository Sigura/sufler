#!/usr/bin/env bash
# Laptop check (Plasma 5.27, X11): can Sufler capture the bound task window while another window
# covers it, or while it is minimized?
#   scripts/laptop-check-covered.sh
# Opens two test windows for about 10 seconds and closes them. Send back the lines after "== result".
set -euo pipefail

echo "== checking prerequisites"
for tool in convert compare import display wmctrl xdotool; do
    command -v "$tool" >/dev/null || { echo "needs '$tool': sudo apt install imagemagick wmctrl xdotool"; exit 1; }
done
[[ -n "${DISPLAY:-}" ]] || { echo "DISPLAY is not set: run this in your desktop session"; exit 1; }
[[ "${XDG_SESSION_TYPE:-x11}" == x11 ]] || { echo "this session is ${XDG_SESSION_TYPE}, not X11"; exit 1; }

tmp="$(mktemp -d)"
pids=()
cleanup() {
    for pid in "${pids[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then kill "$pid"; fi
    done
    rm -rf "$tmp"
}
trap cleanup EXIT

compositor="unknown (no qdbus)"
for q in qdbus qdbus-qt5; do
    if command -v "$q" >/dev/null; then
        compositor="$("$q" org.kde.KWin /Compositor org.kde.kwin.Compositing.active 2>&1)"
        break
    fi
done

echo "== making the test windows"
convert -size 800x500 gradient:'#ffcc00-#00aa44' -font DejaVu-Sans-Mono -pointsize 28 -fill black \
    -annotate +30+60 'def covered(window):' -annotate +30+110 '    return "sufler test"' "$tmp/target.png"
convert -size 1000x700 xc:'#0050ff' "$tmp/cover.png"

# Prints the id of the window titled $1 once it is mapped.
window_id() {
    local id
    for _ in $(seq 50); do
        id="$(wmctrl -l | awk -v t="$1" '$NF == t {print $1; exit}')"
        [[ -n "$id" ]] && { echo "$id"; return; }
        sleep 0.1
    done
    echo "window '$1' did not appear" >&2
    exit 1
}

# Captures window $1 and prints how far it is from the test picture: "same" or "different", with the
# normalized RMSE (0 is identical), or the error import gave.
capture() {
    local out err rmse status
    if ! err="$(import -window "$1" "$tmp/shot.png" 2>&1)"; then
        echo "no picture: ${err:-import failed}"
        return
    fi
    convert "$tmp/shot.png" -crop 800x500+0+0 +repage "$tmp/shot-crop.png"
    status=0
    out="$(compare -metric RMSE "$tmp/target.png" "$tmp/shot-crop.png" null: 2>&1)" || status=$?
    # compare exits 1 when the pictures differ and 2 on an error.
    [[ $status -le 1 ]] || { echo "compare failed: $out"; return; }
    rmse="$(sed -E 's/.*\(([0-9.e+-]+)\).*/\1/' <<<"$out")"
    if awk -v r="$rmse" 'BEGIN {exit !(r < 0.05)}'; then echo "same (rmse $rmse)"; else echo "different (rmse $rmse)"; fi
}

display -title sufler-target -geometry +100+100 "$tmp/target.png" &
pids+=($!)
target="$(window_id sufler-target)"
wmctrl -ia "$target"
sleep 1
uncovered="$(capture "$target")"

echo "== covering it"
display -title sufler-cover -geometry +50+50 "$tmp/cover.png" &
pids+=($!)
cover="$(window_id sufler-cover)"
wmctrl -ia "$cover"
sleep 1
covered="$(capture "$target")"

echo "== minimizing it"
xdotool windowminimize "$target"
sleep 1
minimized="$(capture "$target")"

echo "== result"
echo "session: ${XDG_SESSION_TYPE:-unset}, desktop: ${XDG_CURRENT_DESKTOP:-unset}, compositing active: $compositor"
echo "uncovered: $uncovered"
echo "covered:   $covered"
echo "minimized: $minimized"

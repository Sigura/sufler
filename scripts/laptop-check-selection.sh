#!/usr/bin/env bash
# Laptop check (Plasma 5.27, X11): after Ctrl+A in a Monaco editor, does the primary selection hold
# all of the code, lines off screen included? And is the clipboard left alone?
#   scripts/laptop-check-selection.sh
# Opens a page with 600 lines of code in Monaco (loaded from cdn.jsdelivr.net) in your default
# browser. Send back the lines after "== result".
set -euo pipefail

MONACO="https://cdn.jsdelivr.net/npm/monaco-editor@0.52.2/min/vs"

echo "== checking prerequisites"
for tool in xclip xdg-open python3 sha256sum; do
    command -v "$tool" >/dev/null || { echo "needs '$tool': sudo apt install xclip xdg-utils python3"; exit 1; }
done
[[ -n "${DISPLAY:-}" ]] || { echo "DISPLAY is not set: run this in your desktop session"; exit 1; }
[[ "${XDG_SESSION_TYPE:-x11}" == x11 ]] || { echo "this session is ${XDG_SESSION_TYPE}, not X11"; exit 1; }

# Kept, not in a temp folder that is gone before the browser reads it.
dir="${XDG_CACHE_HOME:-$HOME/.cache}/sufler-check-selection"
mkdir -p "$dir"
for i in $(seq 300); do
    printf 'def step_%d(x):\n    return x + %d\n' "$i" "$i"
done >"$dir/code.txt"

python3 - "$dir/code.txt" "$MONACO" >"$dir/page.html" <<'EOF'
import json, sys
code, base = open(sys.argv[1]).read(), sys.argv[2]
print(f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>sufler selection check</title>
<style>html, body, #ed {{ margin: 0; height: 100%; }}</style></head>
<body><div id="ed"></div>
<script src="{base}/loader.js"></script>
<script>
require.config({{ paths: {{ vs: {json.dumps(base)} }} }});
require(["vs/editor/editor.main"], () => {{
  monaco.editor.create(document.getElementById("ed"),
    {{ value: {json.dumps(code)}, language: "python", automaticLayout: true }});
}});
</script></body></html>""")
EOF

# xclip fails when a selection is empty; that is an answer here, not an error.
clipboard_sum() {
    local text
    if text="$(xclip -o -selection clipboard 2>&1)"; then sha256sum <<<"$text" | cut -c1-16; else echo empty; fi
}
before="$(clipboard_sum)"
browser="$(xdg-settings get default-web-browser 2>&1)"

echo "== opening the page in $browser"
xdg-open "$dir/page.html"
echo "In the page that opened: click inside the code, press Ctrl+A (not Ctrl+C),"
read -r -p "then come back here and press Enter. " _

if ! xclip -o -selection primary >"$dir/primary.txt" 2>"$dir/xclip.err"; then
    echo "primary selection is empty ($(cat "$dir/xclip.err"))"
fi
after="$(clipboard_sum)"
expected_lines="$(wc -l <"$dir/code.txt")"
got_lines="$(wc -l <"$dir/primary.txt")"
first_diff="none"
if ! cmp -s "$dir/code.txt" "$dir/primary.txt"; then
    first_diff="$(cmp "$dir/code.txt" "$dir/primary.txt" 2>&1)" || [[ $? -eq 1 ]]
fi

echo "== result"
echo "browser: $browser"
echo "primary selection: $got_lines of $expected_lines lines, first difference: $first_diff"
[[ "$before" == "$after" ]] && echo "clipboard: unchanged" || echo "clipboard: changed"

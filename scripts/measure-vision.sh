#!/usr/bin/env bash
# How well each vision model reads text off a screenshot:
#   scripts/measure-vision.sh LABEL=URL,MODEL[,KEY_ENV] ...
# URL is an OpenAI-style base (…/v1); KEY_ENV names the variable holding its Bearer key (none for
# a local llama-server started with --mmproj). Example:
#   scripts/measure-vision.sh q6=http://127.0.0.1:8196/v1,local \
#     giga=https://api.aistudio.giga.chat/v1,GigaChat-4-37B-A4B,GIGA_TOKEN
# Renders the made-up pages of tests/fixtures/vision-pages.json with ImageMagick (PAGES= to use
# another file), asks each model to copy the text, and prints per model the character error rate
# (edit distance over the expected length; line wraps, bullet signs and markdown fences ignored) for
# Russian, English and mixed pages, the median and worst seconds per page, and each page it got
# wrong with the words that differ. PAUSE=3 waits 3 s between a model's requests, to find how
# closely a cloud key takes images. SCREEN=4k draws each page at twice its size on a 3840 x 2160
# screen, as a 200% laptop screen shows it; with MAX_PIXELS=N the picture then goes as sufler
# sends it (one pixel per CSS pixel, fitted to N pixels, in strips when its text would drop
# under 10 px: provider.image_pieces), and without it as the raw 4K screenshot.
set -euo pipefail
cd "$(dirname "$0")/.."

# A path you give is taken from the folder you ran the script in ($OLDPWD after the cd).
PAGES="${PAGES:+$(cd "$OLDPWD" && realpath -m -- "$PAGES")}"
PAGES="${PAGES:-tests/fixtures/vision-pages.json}"
PAUSE="${PAUSE:-0}"
SCREEN="${SCREEN:-}"
MAX_PIXELS="${MAX_PIXELS:-0}"

echo "== checking prerequisites"
command -v uv >/dev/null || { echo "measure-vision.sh needs 'uv' on PATH"; exit 1; }
command -v convert >/dev/null || { echo "measure-vision.sh needs ImageMagick's 'convert'"; exit 1; }
[[ -f "$PAGES" ]] || { echo "no such pages file: $PAGES"; exit 1; }
[[ "$PAUSE" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "PAUSE must be seconds: $PAUSE"; exit 1; }
[[ -z "$SCREEN" || "$SCREEN" == 4k ]] || { echo "SCREEN may only be 4k: $SCREEN"; exit 1; }
[[ "$MAX_PIXELS" =~ ^[0-9]+$ ]] || { echo "MAX_PIXELS must be a count: $MAX_PIXELS"; exit 1; }
[[ "$MAX_PIXELS" == 0 || -n "$SCREEN" ]] || { echo "MAX_PIXELS needs SCREEN=4k"; exit 1; }
(($# > 0)) || { sed -n '2,16p' "$0"; exit 1; }
for target in "$@"; do
    [[ "$target" =~ ^[^=]+=[^,]+,[^,]+(,[A-Za-z_][A-Za-z0-9_]*)?$ ]] || { echo "bad target: $target"; exit 1; }
    key_env="$(cut -s -d, -f3 <<<"${target#*=}")"
    [[ -z "$key_env" || -n "${!key_env:-}" ]] || { echo "$key_env is not set (for $target)"; exit 1; }
done

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "== rendering the pages"
uv run python - "$PAGES" "$work" "$SCREEN" <<'PY'
import json
import subprocess
import sys

pages, work, screen = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
k = 2 if screen else 1
for p in pages:
    page = ["-bordercolor", p["bg"], "-border", str(24 * k), "-depth", "8"]
    if screen:
        page += ["-gravity", "northwest", "-extent", "3840x2160"]
    subprocess.run(
        ["convert", "-background", p["bg"], "-fill", p["fg"], "-font", p["font"], "-pointsize", str(p["pt"] * k),
         f"label:{p['text']}", *page, f"{work}/{p['name']}.png"],
        check=True,
    )
print(f"   {len(pages)} pages")
PY

echo "== asking the models"
uv run python - "$PAGES" "$work" "$PAUSE" "$SCREEN" "$MAX_PIXELS" "$@" <<'PY'
import base64
import io
import difflib
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.request

from PIL import Image

from sufler.images import MIN_FONT_PX, image_pieces, join_strips

PROMPT = (
    "Transcribe all text in this image exactly, keeping line breaks and symbols as they are. "
    "Output only the text: plain text, no LaTeX, no markdown."
)
pages, work, pause = json.load(open(sys.argv[1])), sys.argv[2], float(sys.argv[3])
screen, max_pixels, targets = sys.argv[4], int(sys.argv[5]), sys.argv[6:]


def norm(s: str) -> str:
    # Only misread characters count. Left out: a local model's reasoning leak (it may copy the text,
    # close a think tag nobody opened and copy it again), a markdown fence, a markdown table's
    # separator row, the bullet sign, and where lines wrap.
    before, _, after = s.rpartition("</think>")
    s = after if after.strip() else before
    s = re.sub(r"</?answer>", "", s)
    s = re.sub(r"^\s*```\w*\n|\n```\s*$", "", s.strip())
    lines = [line.strip() for line in s.splitlines()]
    lines = [re.sub(r"^[*-] ", "• ", line) for line in lines if line and not re.fullmatch(r"[-|: ]+", line)]
    return " ".join(" ".join(lines).split())


def distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def pieces(page: dict, path: str) -> list[str]:
    """What sufler sends of the page: as the extension scales a 200% screen, then as the hub fits
    it to max_pixels."""
    png = base64.b64encode(open(path, "rb").read()).decode()
    if not max_pixels:
        return [png]
    css = min(2.0, max(1.0, MIN_FONT_PX / page["pt"]))  # picture pixels per CSS pixel
    with Image.open(path) as shot:
        scaled = shot.convert("RGB").resize((round(shot.width * css / 2), round(shot.height * css / 2)), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    scaled.save(out, "PNG")
    return image_pieces(base64.b64encode(out.getvalue()).decode(), max_pixels, page["pt"] * css)


def ask(url: str, model: str, key_env: str, image: str) -> tuple[str, float]:
    body = {"model": model, "temperature": 0, "max_tokens": 1024, "messages": [{"role": "user", "content": [
        {"type": "text", "text": PROMPT},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}}]}]}
    headers = {"Content-Type": "application/json"}
    if key_env:
        headers["Authorization"] = "Bearer " + os.environ[key_env]
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions", json.dumps(body).encode(), headers)
    for attempt in range(4):
        start = time.monotonic()
        try:
            reply = json.load(urllib.request.urlopen(req, timeout=180))
            # A reply of reasoning only has no content: an empty answer, scored as one.
            return reply["choices"][0]["message"]["content"] or "", time.monotonic() - start
        except urllib.error.HTTPError as e:
            # A cloud key allows some requests a minute: wait for one to free up, as a call would.
            if e.code != 429 or attempt == 3:
                raise
            wait = float(e.headers.get("Retry-After") or 20)
            print(f"   (429, waiting {wait:.0f} s)")
            time.sleep(wait)
    raise AssertionError("unreachable")


summary = []
for target in targets:
    label, spec = target.split("=", 1)
    url, model, key_env = (spec.split(",") + [""])[:3]
    print(f"--- {label} ({model})")
    errors: dict[str, list[int]] = {}
    times, failed = [], 0
    for n, p in enumerate(pages):
        if n and pause:
            time.sleep(pause)
        ref = norm(p["text"])
        try:
            read = [ask(url, model, key_env, png) for png in pieces(p, f"{work}/{p['name']}.png")]
            answer, seconds = join_strips([text for text, _ in read]), sum(s for _, s in read)
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
            print(f"   {p['name']}: no answer: {e}")
            failed += 1
            continue
        hyp = norm(answer)
        times.append(seconds)
        d = distance(ref, hyp)
        err, length = errors.setdefault(p["lang"], [0, 0])
        errors[p["lang"]] = [err + d, length + len(ref)]
        if d:
            print(f"   {p['name']}: {'empty answer' if not hyp else f'{d} of {len(ref)} characters wrong'}")
            a, b = ref.split(), hyp.split()
            for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
                if op != "equal":
                    print(f"      {' '.join(a[i1:i2]) or '(nothing)'}  →  {' '.join(b[j1:j2]) or '(nothing)'}")
    rates = {lang: f"{e / n:.1%}" for lang, (e, n) in sorted(errors.items())}
    total = sum(e for e, _ in errors.values()) / max(1, sum(n for _, n in errors.values()))
    timing = f"{statistics.median(times):.1f} s / {max(times):.1f} s" if times else "-"
    summary.append((label, f"{total:.1%}", " ".join(f"{k} {v}" for k, v in rates.items()), timing, failed))

print("\n== result")
print(f"{'model':<14} {'errors':>7}  {'by language':<28} {'median / worst':<16} no answer")
for label, total, rates, timing, failed in summary:
    print(f"{label:<14} {total:>7}  {rates:<28} {timing:<16} {failed}")
PY

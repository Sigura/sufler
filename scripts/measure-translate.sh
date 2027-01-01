#!/usr/bin/env bash
# How fast each translator a profile could use turns one phrase of a call into another language:
#   scripts/measure-translate.sh [EVENTS_JSONL]
# Sends the phrases one at a time, as the subtitle strip would, and prints per translator the
# phrases it translated, the median and the worst seconds per phrase and how many took longer
# than the 1.5 s target. Phrases: the others' phrases of a stored call's events.jsonl, or by
# default the 60 English phrases of tests/call_5.py.
# Translators: every provider a profile in config.toml lists (the private profile keeps only
# local ones, as the Gate does), and every text2audio model for the language pair that can run
# on this machine (T2A_DIR=../text2audio by default; set T2A_DIR= to skip it). Its .venv is used as
# it is (no sync), so a read-only checkout works.
# Languages: SOURCE=en TARGET=ru by default. Phrases in another language than SOURCE are left out.
set -euo pipefail
cd "$(dirname "$0")/.."

SOURCE="${SOURCE:-en}"
TARGET="${TARGET:-ru}"
TARGET_S="${TARGET_S:-1.5}"
T2A_DIR="${T2A_DIR-../text2audio}"
# A path you give is taken from the folder you ran the script in ($OLDPWD after the cd).
events="${1:+$(cd "$OLDPWD" && realpath -m -- "$1")}"

echo "== checking prerequisites"
command -v uv >/dev/null || { echo "measure-translate.sh needs 'uv' on PATH"; exit 1; }
[[ -z "$events" || -f "$events" ]] || { echo "no such events file: $events"; exit 1; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "== collecting the phrases ($SOURCE to $TARGET)"
uv run python - "$work/phrases.json" "$SOURCE" "$events" <<'PY'
import json
import sys
from pathlib import Path

out, source, events = sys.argv[1], sys.argv[2], sys.argv[3]
if events:
    from sufler.events import read_log

    phrases = [
        e["text"]
        for e in read_log(Path(events))
        if e.get("type") == "phrase" and e.get("speaker") == "others" and e.get("lang", "en") == source
    ]
else:
    sys.path.insert(0, "tests")
    from call_5 import TOPICS

    phrases = [text for _, texts in TOPICS for text in texts] if source == "en" else []
if not phrases:
    sys.exit(f"no phrase in {source} to translate")
Path(out).write_text(json.dumps(phrases, ensure_ascii=False))
print(f"   {len(phrases)} phrases")
PY

echo "== sufler providers from config.toml"
uv run python - "$work/phrases.json" "$SOURCE" "$TARGET" "$TARGET_S" <<'PY'
import json
import statistics
import sys
import time
from pathlib import Path

from sufler import config, translate
from sufler.limits import take_slot
from sufler.provider import Gate
from sufler.wire import ProviderError, chat_once

phrases = json.loads(Path(sys.argv[1]).read_text())
source, target, target_s = sys.argv[2], sys.argv[3], float(sys.argv[4])
system = translate.prompt(target)


def one(provider: config.ProviderConfig, text: str) -> str:
    if provider.kind == "text2audio":
        return translate.local(provider, text, source, target)[0]
    return chat_once(provider, system, text)[0]


cfg = config.load()
users: dict[str, list[str]] = {}
providers = {}
for name, profile in cfg.profiles.items():
    for p in Gate(profile, log_call=lambda **_: None).providers:
        providers[p.name] = p
        users.setdefault(p.name, []).append(name)
if not providers:
    print("   no profile lists a provider")
for name, provider in providers.items():
    where = provider.dir or provider.url
    print(f"-- {name} ({provider.model}, {where}), used by: {', '.join(users[name])}")
    if provider.kind == "text2audio":
        started = time.monotonic()
        try:
            translate.warm(provider, source, target)
        except ProviderError as exc:
            print(f"   cannot load: {exc}")
            continue
        print(f"   loaded in {time.monotonic() - started:.1f} s (not counted)")
    times: list[float] = []
    if provider.rpm:
        print(f"   {provider.rpm} requests a minute: waits for a free one, not counted")
    for n, text in enumerate(phrases, 1):
        # The key's limit is shared with other tools (the llm-limits file): wait, do not skip.
        while not take_slot(provider):
            time.sleep(1)
        start = time.monotonic()
        try:
            reply = one(provider, text)
        except ProviderError as exc:
            print(f"   unreachable or failing at phrase {n}: {exc}")
            break
        times.append(time.monotonic() - start)
        if n <= 2:
            print(f"   {text!r} -> {reply.strip()!r}")
    if times:
        late = sum(t > target_s for t in times)
        print(
            f"   {len(times)}/{len(phrases)} phrases, median {statistics.median(times):.2f} s, "
            f"worst {max(times):.2f} s, over {target_s} s: {late}"
        )
translate.close_all()
PY

if [[ -z "$T2A_DIR" ]]; then
    echo "measure-translate.sh: done (text2audio skipped)"
    exit 0
fi
echo "== text2audio models in $T2A_DIR"
if [[ ! -f "$T2A_DIR/pyproject.toml" ]]; then
    echo "   no text2audio checkout there: set T2A_DIR to one, or T2A_DIR= to skip it"
    echo "measure-translate.sh: done"
    exit 0
fi
(cd "$T2A_DIR" && uv run --no-sync python - "$work/phrases.json" "$SOURCE" "$TARGET" "$TARGET_S") <<'PY'
import json
import statistics
import sys
import time
from pathlib import Path

from text2audio.core.translate import open_translator, runnable_translators
from text2audio.models.store import ModelStore

phrases = json.loads(Path(sys.argv[1]).read_text())
source, target, target_s = sys.argv[2], sys.argv[3], float(sys.argv[4])
store = ModelStore()
ready, skipped = runnable_translators(source, target, store)
for why in skipped:
    print(f"   cannot run here: {why}")
for found, slot in ready:
    print(f"-- {found.name} on {slot}")
    started = time.monotonic()
    with open_translator(found, store, source, target, slot) as engine:
        print(f"   loaded in {time.monotonic() - started:.1f} s (not counted)")
        times: list[float] = []
        for n, text in enumerate(phrases, 1):
            start = time.monotonic()
            [reply] = engine.run([text])
            times.append(time.monotonic() - start)
            if n <= 2:
                print(f"   {text!r} -> {reply.strip()!r}")
    late = sum(t > target_s for t in times)
    print(
        f"   {len(times)}/{len(phrases)} phrases, median {statistics.median(times):.2f} s, "
        f"worst {max(times):.2f} s, over {target_s} s: {late}"
    )
PY
echo "measure-translate.sh: done"

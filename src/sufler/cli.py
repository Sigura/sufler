"""Command line of the hub."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from . import config as config_module
from . import kb, keeper, report, writer
from .events import read_log
from .hub import Hub
from .kb import folder
from .meeting import Meeting
from .provider import Gate, ProviderError, chat_once
from .replay import load_marks, replay, score


def _run(args: argparse.Namespace, config: config_module.Config) -> int:
    hub = Hub(config, tuple(args.allow_host))

    async def main() -> None:
        ready = asyncio.Event()
        server = asyncio.create_task(hub.serve(args.host, args.port, ready))
        await ready.wait()
        print(f"Sufler listens on http://{args.host}:{args.port}", flush=True)
        if hub.meeting:
            print(f"Continuing the meeting in {hub.meeting.log.path}", flush=True)
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{args.port}")
        await server

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped. An open meeting goes on from its log at the next start.")
    return 0


SPEECH_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "start-speech.sh"


def _serve(args: argparse.Namespace, config: config_module.Config) -> int:
    """One command per machine, run as a devbox service (task 8). The server serves speech to
    your network; the laptop runs the hub, and its own speech service when `[speech] url` is
    on this machine, for when the server does not answer."""
    if not SPEECH_SCRIPT.exists():
        print("sufler serve runs from the project checkout: scripts/ is missing.", file=sys.stderr)
        return 1
    env = {**os.environ, "SUFLER_CPU_WHISPER": config.settings.cpu_whisper_model}
    if args.role == "server":
        os.execve(SPEECH_SCRIPT, [str(SPEECH_SCRIPT), "--host", "0.0.0.0"], env)
    speech = config.speech
    if not (speech and speech.url and config_module.on_this_machine(speech.url)):
        return _run(args, config)
    url = speech.url
    child: list[subprocess.Popen[bytes]] = []
    stop = threading.Event()

    def follow_power() -> None:
        # On battery with no GPU the laptop's CPU does no speech work: the service runs only
        # while it may.
        allowed = not config_module.on_battery_cpu(url, config_module.machine_for(config))
        if child and (code := child[0].poll()) is not None:
            child.pop()
            print(f"The speech service stopped (exit code {code}).", file=sys.stderr)
        if allowed and not child:
            child.append(subprocess.Popen([str(SPEECH_SCRIPT)], env=env))
        elif not allowed and child:
            proc = child.pop()
            proc.terminate()
            proc.wait()

    def watch() -> None:
        while not stop.wait(config.settings.power_check_s):
            follow_power()

    follow_power()
    threading.Thread(target=watch, daemon=True).start()
    try:
        return _run(args, config)
    finally:
        stop.set()
        for proc in child:
            proc.terminate()
            proc.wait()


def _replay(args: argparse.Namespace, config: config_module.Config) -> int:
    events = read_log(args.log)
    out = args.out or Path(tempfile.mkdtemp(prefix="sufler-replay-")) / "events.jsonl"
    if out.exists():
        print(f"{out} exists; a replay never writes into an existing log.", file=sys.stderr)
        return 1
    meeting = asyncio.run(replay(events, out, config, args.phrases_only, args.speed))
    meeting.log.close()
    print(f"{len(meeting.phrases)} phrases, {len(meeting.outline.sections)} sections -> {out}")
    return 0


def _write(args: argparse.Namespace, config: config_module.Config) -> int:
    folder = args.log.parent
    existing = [n for n in ("summary.md", "transcript.md") if (folder / n).exists()]
    if existing and not args.force:
        print(
            f"{folder} already has {', '.join(existing)}. Your edits there would be lost; "
            "pass --force to write them again.",
            file=sys.stderr,
        )
        return 1
    meeting = Meeting.resume(args.log, config)
    meeting.log.close()
    if meeting.profile == "private":
        print("A private meeting is never written to files.", file=sys.stderr)
        return 1
    gate = Gate(
        config.profile(meeting.profile),
        lambda **fields: None,
        machine=lambda: config_module.machine_for(config),
    )
    files = asyncio.run(writer.write(meeting, folder, gate))
    print(f"Wrote {', '.join(files)} to {folder}")
    return 0


def _report(args: argparse.Namespace, config: config_module.Config) -> int:
    log = args.path / "events.jsonl" if args.path.is_dir() else args.path
    if not log.is_file():
        print(f"{log} does not exist", file=sys.stderr)
        return 1
    if report.private(read_log(log)):
        print("A private meeting has no report.", file=sys.stderr)
        return 1
    print(f"Wrote {report.write(log, args.full)}")
    return 0


def _score(args: argparse.Namespace, config: config_module.Config) -> int:
    print(json.dumps(score(read_log(args.log), load_marks(args.marks)), indent=2))
    return 0


def _on_battery_cpu(config: config_module.Config) -> bool:
    provider = kb.embedding_provider(config)
    return bool(
        provider and config_module.on_battery_cpu(provider.url, config_module.machine_for(config))
    )


def _index(args: argparse.Namespace, config: config_module.Config) -> int:
    if _on_battery_cpu(config):
        print(
            "On battery with no GPU, this laptop does not embed the index on its CPU. "
            "Run `sufler index` again on mains power, or allow it with "
            f'"cpu_work_on_battery": true in {config.kb / config_module.SETTINGS_NAME}.',
            file=sys.stderr,
        )
        return 1
    model, embed = kb.embedder(config)
    if args.rebuild:
        kb.index.path_of(config.kb).unlink(missing_ok=True)
    try:
        report = kb.update(config.kb, embed, model, kb.providers_of(config))
    except ProviderError as exc:
        print(f"{exc}. Files indexed before it are kept; run again to go on.", file=sys.stderr)
        return 1
    print(
        f"{report.indexed} files indexed, {report.removed} removed, {report.unchanged} unchanged; "
        f"vectors: {report.model or 'none, full text only'}"
    )
    if report.unscoped:
        print(
            f"{len(report.unscoped)} files name no scope, so only private calls see them; "
            "add `scope: company` to the front matter of those a company call may use:"
        )
        for path in report.unscoped:
            print(f"  {path}")
    if report.unshared:
        print(
            f"{len(report.unshared)} files list a scope whose profile may call a provider their "
            "first scope may not, or a profile that stores no calls, so only private calls see "
            "them:"
        )
        for path in report.unshared:
            print(f"  {path}")
    return 0


def _stored(config: config_module.Config) -> list[str]:
    """The profiles that store calls: the scopes a file of the knowledge base can name."""
    return [p for p in config.profiles if config.profiles[p].store]


def _search(args: argparse.Namespace, config: config_module.Config) -> int:
    scopes = [*_stored(config), kb.index.UNSCOPED]
    if args.scope and args.scope not in scopes:
        print(f"--scope is one of {', '.join(scopes)}", file=sys.stderr)
        return 1
    found = kb.KB(config.kb, kb.scope_for(config, args.scope, args.pack))
    if not found.indexed:
        print("No index yet: run `sufler index` first.", file=sys.stderr)
        return 1
    model, embed = kb.embedder(config)
    if embed and _on_battery_cpu(config):
        print("On battery with no GPU: full text only.", file=sys.stderr)
        embed = None
    try:
        vector = embed([args.text])[0] if embed and model == found.model else None
    except ProviderError as exc:
        print(exc, file=sys.stderr)
        return 1
    for hit in found.search(args.text, vector, args.limit):
        print(f"{hit.path}:{hit.line}  {hit.heading or hit.title}\n    {hit.snippet}")
    found.close()
    return 0


PROPOSE_PROMPT = """You catalogue one document of a personal knowledge base. Reply with JSON \
only: {"title": a short title, "tags": 3 to 6 short key words, "aliases": other names of the \
subject, in English and in Russian}."""


def _proposer(config: config_module.Config) -> folder.Propose | None:
    """A local model of the private profile, whatever the scope: the scope of a file is not
    known before the review, so no outside provider ever sees it here."""
    local = [p for p in config.profile("private").providers if p.local and p.can_chat]
    if not local:
        return None

    def ask(name: str, text: str) -> dict[str, object] | None:
        try:
            reply, _ = chat_once(local[0], PROPOSE_PROMPT, f"{name}\n\n{text}")
        except ProviderError as exc:
            print(f"{name}: no proposal ({exc})", file=sys.stderr)
            return None
        return keeper.parse_json(reply)

    return ask


def _table(rows: list[folder.Row], scope: str, pack: str) -> None:
    for n, row in enumerate(rows, 1):
        if row.state == "skipped":
            continue
        tags = ", ".join(row.tags + row.tags_auto) or row.front.get("tags", "")
        hidden = "  index: false" if row.hidden else ""
        note = f"  ({row.why})" if row.why else ""
        print(
            f"{n:3}  {row.source.name}  {row.state}  {scope or '(no scope)'}  {pack}  "
            f"{row.title or row.front.get('title', '')}  [{tags}]{hidden}{note}"
        )


DROPPED = "dropped in the review"
REVIEW_HELP = """Review: y adds the files; n or an empty line closes without adding any.
  drop N | hide N (index: false) | tags N a, b | scope NAME"""


def _review(rows: list[folder.Row], scope: str, pack: str, scopes: list[str]) -> str | None:
    """The scope the review ends with, or None when it is closed without adding."""
    while True:
        _table(rows, scope, pack)
        print(REVIEW_HELP)
        try:
            line = input("> ").strip()
        except EOFError:
            return None
        word, _, rest = line.partition(" ")
        number, _, value = rest.strip().partition(" ")
        row = rows[int(number) - 1] if number.isdigit() and 0 < int(number) <= len(rows) else None
        if word in ("y", "yes"):
            if scope:
                return scope
            print("A scope is needed first: scope NAME.")
        elif word in ("", "n", "no", "q"):
            return None
        elif word == "scope" and rest.strip() in scopes:
            scope = rest.strip()
        elif word == "drop" and row:
            row.state, row.why = "skipped", DROPPED
        elif word == "hide" and row:
            row.hidden = True
        elif word == "tags" and row:
            row.tags = [t.strip() for t in value.split(",") if t.strip()]
        else:
            print(f"Not understood: {line}")


def _add(args: argparse.Namespace, config: config_module.Config) -> int:
    scopes = _stored(config)
    if args.scope and args.scope not in scopes:
        print(f"--scope is one of {', '.join(scopes)}", file=sys.stderr)
        return 1
    if not kb.PACK_NAME.match(args.pack):
        print(f"--pack '{args.pack}' is not a folder name", file=sys.stderr)
        return 1
    if not args.path.exists():
        print(f"{args.path} does not exist", file=sys.stderr)
        return 1
    rows = folder.scan(
        kb.KB(config.kb, kb.scope_for(config, args.scope, args.pack)), args.path, args.pack
    )
    folder.propose(rows, _proposer(config))
    scope = args.scope if args.yes else _review(rows, args.scope, args.pack, scopes)
    if not scope:
        print(
            "No file added: "
            + (
                "the review was closed."
                if args.scope
                else "a scope is needed: --scope or `scope NAME` in the review."
            )
        )
        return 1
    if scope != args.scope:
        # The copies the chosen scope holds decide again what is new, changed or skipped; what
        # you set in the review stays.
        reviewed = {r.source: r for r in rows}
        rows = folder.scan(
            kb.KB(config.kb, kb.scope_for(config, scope, args.pack)), args.path, args.pack
        )
        for row in rows:
            old = reviewed.get(row.source)
            if not old:
                continue
            row.hidden = old.hidden
            if row.state == "new":
                row.title, row.tags, row.tags_auto, row.aliases = (
                    old.title,
                    old.tags,
                    old.tags_auto,
                    old.aliases,
                )
            if old.why == DROPPED:
                row.state, row.why = "skipped", DROPPED
    try:
        folder.write(kb.KB(config.kb, kb.scope_for(config, scope, args.pack)), rows)
    except kb.OutOfScope as exc:
        print(f"{exc}. The files before it are written.", file=sys.stderr)
        return 1
    written = [r for r in rows if r.state in ("new", "changed")]
    added = sum(r.state == "new" for r in rows)
    print(
        f"{added} added, {len(written) - added} changed, {len(rows) - len(written)} skipped, "
        f"{sum(not folder.tagged(r) for r in written)} left without tags"
    )
    for row in rows:
        if row.state == "skipped":
            print(f"  skipped {row.source}: {row.why}")
    return _index(argparse.Namespace(rebuild=False), config) if written else 0


def _init(args: argparse.Namespace, config: config_module.Config) -> int:
    path = config_module.CONFIG_PATH
    if path.exists():
        print(f"{path} exists; it is left as it is.", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(config_module.SAMPLE, encoding="utf-8")
    print(f"Wrote {path}. Set your names and the providers there.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="sufler", description="Sufler hub")
    parser.add_argument("--config", type=Path, default=config_module.CONFIG_PATH)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="start the hub and serve its page")
    serve = commands.add_parser("serve", help="this machine's role, as a devbox service")
    serve.add_argument("--role", choices=("laptop", "server"), required=True)
    for hub in (run, serve):
        hub.add_argument("--host", default="127.0.0.1")
        hub.add_argument("--port", type=int, default=8765)
        hub.add_argument(
            "--allow-host",
            action="append",
            default=[],
            help="one more host name the page may be opened under (127.0.0.1 and localhost always)",
        )
        hub.add_argument("--open", action="store_true", help="open the page in the browser")
    run.set_defaults(func=_run)
    serve.set_defaults(func=_serve)

    rep = commands.add_parser("replay", help="feed a saved event log into a new one")
    rep.add_argument("log", type=Path)
    rep.add_argument("--out", type=Path, help="the new log (default: a temporary folder)")
    rep.add_argument(
        "--phrases-only",
        action="store_true",
        help="feed only the phrases, the agenda and your section actions; the stages run again",
    )
    rep.add_argument("--speed", type=float, default=0, help="1 = as recorded, 0 = at once")
    rep.set_defaults(func=_replay)

    write = commands.add_parser("write", help="write the Markdown files of a meeting from its log")
    write.add_argument("log", type=Path)
    write.add_argument("--force", action="store_true", help="write over files that exist")
    write.set_defaults(func=_write)

    rp = commands.add_parser("report", help="write the numbers of a call into its folder")
    rp.add_argument("path", type=Path, help="the meeting's folder or its events.jsonl")
    rp.add_argument(
        "--full", action="store_true", help="report-full.md, with queries, file paths and titles"
    )
    rp.set_defaults(func=_report)

    sc = commands.add_parser("score", help="boundaries and questions of a log against marks")
    sc.add_argument("log", type=Path)
    sc.add_argument("marks", type=Path)
    sc.set_defaults(func=_score)

    ix = commands.add_parser("index", help="index the changed files of the knowledge base")
    ix.add_argument("--rebuild", action="store_true", help="drop the index and build it again")
    ix.set_defaults(func=_index)

    se = commands.add_parser("search", help="search the knowledge base; results give file and line")
    se.add_argument("text")
    se.add_argument(
        "--scope",
        default="",
        help="a profile that stores calls, or private; files of others are left out",
    )
    se.add_argument("--pack", default="", help="leave out the notes of other packs")
    se.add_argument("--limit", type=int, default=10)
    se.set_defaults(func=_search)

    add = commands.add_parser("add", help="copy a file or a folder into notes/<pack>/")
    add.add_argument("path", type=Path)
    add.add_argument("--scope", default="", help="the profile the files belong to")
    add.add_argument("--pack", required=True, help="the pack whose notes they become")
    add.add_argument("--yes", action="store_true", help="accept the proposals without a review")
    add.set_defaults(func=_add)

    commands.add_parser("init", help="write a sample config file").set_defaults(func=_init)

    args = parser.parse_args()
    try:
        config = config_module.load(args.config)
    except config_module.ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    return int(args.func(args, config))


if __name__ == "__main__":
    sys.exit(main())

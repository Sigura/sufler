"""Command line of the hub."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import webbrowser
from pathlib import Path

from . import config as config_module
from . import index, writer
from .events import read_log
from .hub import Hub
from .meeting import Meeting
from .provider import Gate, ProviderError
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
    gate = Gate(config.profile(meeting.profile), lambda **fields: None)
    files = asyncio.run(writer.write(meeting, folder, gate))
    print(f"Wrote {', '.join(files)} to {folder}")
    return 0


def _score(args: argparse.Namespace, config: config_module.Config) -> int:
    print(json.dumps(score(read_log(args.log), load_marks(args.marks)), indent=2))
    return 0


def _index(args: argparse.Namespace, config: config_module.Config) -> int:
    model, embed = index.embedder(config)
    if args.rebuild:
        index.path_of(config.kb).unlink(missing_ok=True)
    try:
        report = index.update(config.kb, embed, model)
    except ProviderError as exc:
        print(f"{exc}. Files indexed before it are kept; run again to go on.", file=sys.stderr)
        return 1
    print(
        f"{report.indexed} files indexed, {report.removed} removed, {report.unchanged} unchanged; "
        f"vectors: {report.model or 'none, full text only'}"
    )
    return 0


def _search(args: argparse.Namespace, config: config_module.Config) -> int:
    if not index.path_of(config.kb).is_file():
        print("No index yet: run `sufler index` first.", file=sys.stderr)
        return 1
    found = index.Index(config.kb)
    model, embed = index.embedder(config)
    try:
        vector = embed([args.text])[0] if embed and model == found.model else None
    except ProviderError as exc:
        print(exc, file=sys.stderr)
        return 1
    for hit in found.search(args.text, vector, args.scope, args.pack, args.limit):
        print(f"{hit.path}:{hit.line}  {hit.heading or hit.title}\n    {hit.snippet}")
    found.close()
    return 0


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
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8765)
    run.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="one more host name the page may be opened under (127.0.0.1 and localhost always)",
    )
    run.add_argument("--open", action="store_true", help="open the page in the browser")
    run.set_defaults(func=_run)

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

    sc = commands.add_parser("score", help="boundaries and questions of a log against marks")
    sc.add_argument("log", type=Path)
    sc.add_argument("marks", type=Path)
    sc.set_defaults(func=_score)

    ix = commands.add_parser("index", help="index the changed files of the knowledge base")
    ix.add_argument("--rebuild", action="store_true", help="drop the index and build it again")
    ix.set_defaults(func=_index)

    se = commands.add_parser("search", help="search the knowledge base; results give file and line")
    se.add_argument("text")
    se.add_argument("--scope", default="", help="company or personal; files of others are left out")
    se.add_argument("--pack", default="", help="leave out the notes of other packs")
    se.add_argument("--limit", type=int, default=10)
    se.set_defaults(func=_search)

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

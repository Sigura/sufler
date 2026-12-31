"""The Markdown files of a meeting, written from its event log."""

from __future__ import annotations

import json
import re
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from .events import Event
from .meeting import Meeting
from .provider import Gate

SUMMARY_PROMPT = """You get the compact forms of the sections of a meeting: title, lines and \
exact facts. Write a summary of the whole meeting in at most 5 short lines, one per line, in \
the language with the code "{read}". Keep numbers, names and dates exactly as given. Output the \
lines only."""
SUMMARY_LINE = re.compile(r"^- \S+ \*\*(.+?)\*\*: (.+)$")
TITLE_WORDS = 12
POINTS = 3
DESK_NOTES = 30
DEFAULT_PACK = "data-scientist"
PACK_NAME = re.compile(r"^[\w-]+$")


def slug(title: str) -> str:
    return re.sub(r"[^\w]+", "-", title.lower()).strip("-")[:40] or "meeting"


def _name(meeting: Meeting, p: Event) -> str:
    """A voice you labelled during the meeting carries that label on all its phrases."""
    return str(meeting.voices.get(p.get("voice", ""), p["name"]) or p["speaker"])


def _line(meeting: Meeting, p: Event) -> str:
    return f"- {p['t'][:8]} **{_name(meeting, p)}**: {p['text']}"


def transcript(meeting: Meeting) -> str:
    lines = [_line(meeting, meeting.phrases[i]) for i in sorted(meeting.phrases)]
    return "# Transcript\n\n" + "\n".join(lines) + "\n"


def outline(meeting: Meeting) -> str:
    out = ["# Outline", ""]
    for s in meeting.outline.view():
        indent = "  " * (s["level"] - 1)
        note = " (not discussed)" if s["grey"] else f" ({s['t'][:8]}, {s['phrases']} phrases)"
        out.append(f"{indent}- {s['title']}{note}")
        out += [f"{indent}  {line}" for line in s["lines"]]
    return "\n".join(out) + "\n"


def meeting_file(meeting: Meeting) -> str:
    h = meeting.header
    people = sorted({_name(meeting, p) for p in meeting.phrases.values() if p["name"]})
    languages = sorted({p["lang"] for p in meeting.phrases.values()})
    return (
        f"# {h.get('title') or 'Meeting'}\n\n"
        f"- date: {h.get('date', '')}\n"
        f"- profile: {h.get('profile', '')}\n"
        f"- people: {', '.join(people)}\n"
        f"- languages: {', '.join(languages)}\n"
        "- index: true\n"
    )


def _marked(meeting: Meeting, mark: str) -> list[str]:
    ids = sorted({m["phrase"] for m in meeting.marks if m["mark"] == mark})
    return [_line(meeting, meeting.phrases[i]) for i in ids if i in meeting.phrases]


async def summary(meeting: Meeting, gate: Gate | None) -> str:
    sections = [s for s in meeting.outline.sections.values() if s.opened]
    compacts = [
        {"title": s.title, "lines": s.lines, "facts": [f["text"] for f in s.facts]}
        for s in sections
        if s.lines or s.facts
    ]
    lines: list[str] = []
    if gate and compacts:
        reply = await gate.chat(
            "summary",
            SUMMARY_PROMPT.format(read=meeting.config.read),
            json.dumps(compacts, ensure_ascii=False),
        )
        lines = [line.strip("-• \t") for line in (reply or "").splitlines() if line.strip()][:5]
    out = ["# Summary", ""]
    if lines:
        out += [f"- {line}" for line in lines]
    else:
        # kb-06: with no model in reach the summary still lists what the log itself holds.
        out.append("No model was reachable, so these are the sections of the meeting:")
        out += [""] + [f"- {s.title}" for s in sections]
    return "\n".join(out) + "\n" + _marked_part(meeting)


def _marked_part(meeting: Meeting) -> str:
    out = ["", "## Decisions", "", *(_marked(meeting, "decision") or ["None marked."])]
    out += ["", "## Tasks for me", "", *(_marked(meeting, "task_for_me") or ["None marked."])]
    return "\n".join(out) + "\n"


def relabelled(meeting: Meeting, written: dict[str, str]) -> dict[str, str]:
    """The files that carry voice names, written again after a label given in the view after
    the meeting. The summary keeps the lines the model wrote."""
    top = written["summary.md"].split("\n## Decisions", 1)[0]
    return {
        "meeting.md": meeting_file(meeting),
        "transcript.md": transcript(meeting),
        "summary.md": top + _marked_part(meeting),
    }


def sections(meeting: Meeting) -> list[dict[str, Any]]:
    """The whole talk by section, for the view after the meeting."""
    out = []
    for s in (meeting.outline.sections[sid] for sid in meeting.outline.order):
        phrases = [meeting.phrases[i] for i in s.phrases if i in meeting.phrases]
        if not phrases:
            continue
        rows = [
            {
                "id": p["id"],
                "t": p["t"][:8],
                "speaker": p["speaker"],
                "name": _name(meeting, p),
                "voice": p.get("voice"),
                "text": p["text"],
            }
            for p in phrases
        ]
        out.append({"title": s.title, "level": s.level, "phrases": rows})
    return out


async def write(meeting: Meeting, folder: Path, gate: Gate | None) -> dict[str, str]:
    files = {
        "meeting.md": meeting_file(meeting),
        "outline.md": outline(meeting),
        "transcript.md": transcript(meeting),
        "summary.md": await summary(meeting, gate),
    }
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return files


def _short(text: str) -> str:
    words = text.split()
    return " ".join(words[:TITLE_WORDS]) + (" …" if len(words) > TITLE_WORDS else "")


def _agenda_tiles(path: Path) -> list[dict[str, Any]]:
    """One tile per top-level item of `agenda.md`; indented items under it are its points."""
    tiles: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        text = raw.strip().lstrip("-*• \t").strip()
        if not text or raw.lstrip().startswith("#"):
            continue
        if raw[:1] in (" ", "\t") and tiles:
            if len(tiles[-1]["points"]) < POINTS:
                tiles[-1]["points"].append(text)
            continue
        tiles.append(
            {"group": "agenda", "title": _short(text), "line": "", "points": [], "keys": [text]}
        )
    return tiles


def _note_tile(path: Path, kb: Path) -> dict[str, Any]:
    """A subject document as a tile: its key words are `tags`, `aliases` and `tags_auto` of the
    front matter, written as `tags: [a, b]`."""
    lines = path.read_text(encoding="utf-8").splitlines()
    keys: list[str] = []
    body = lines
    if lines[:1] == ["---"] and "---" in lines[1:]:
        end = lines.index("---", 1)
        body = lines[end + 1 :]
        for line in lines[1:end]:
            name, _, value = line.partition(":")
            if name.strip() in ("tags", "aliases", "tags_auto"):
                keys += [k.strip(" \t'\"") for k in value.strip().strip("[]").split(",")]
    text = [ln.strip() for ln in body if ln.strip()]
    heading = text[0].removeprefix("# ") if text and text[0].startswith("# ") else ""
    rest = text[1:] if heading else text
    return {
        "group": "prep",
        "title": _short(heading or path.stem.replace("-", " ")),
        "line": _short(rest[0]) if rest else "",
        "points": [],
        "keys": [k for k in keys if k],
        "size": "sticker",
        "source": str(path.relative_to(kb)),
    }


def _header(folder: Path) -> tuple[str, str]:
    """Title and profile of a stored meeting, from its `meeting.md`."""
    lines = (folder / "meeting.md").read_text(encoding="utf-8").splitlines()
    title = lines[0].removeprefix("# ").strip() if lines else ""
    profile = next(
        (ln[len("- profile:") :].strip() for ln in lines if ln.startswith("- profile:")), ""
    )
    return title, profile


def _summary_lines(path: Path, part: str) -> list[tuple[str, str]]:
    """(speaker, text) of each line under the `## {part}` heading of a `summary.md`."""
    found, inside = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            inside = line == f"## {part}"
        elif inside and (match := SUMMARY_LINE.match(line)):
            found.append((match[1], match[2]))
    return found


def _pack_folders(kb: Path) -> list[Traversable]:
    """Packs that come with Sufler, then yours; one of yours replaces a built-in one of its name."""
    return [resources.files("sufler") / "packs", kb / "packs"]


def _pack(kb: Path, name: str) -> Traversable | None:
    if not PACK_NAME.match(name):
        return None
    found = None
    for root in _pack_folders(kb):
        if (root / name / "PACK.md").is_file():
            found = root / name
    return found


def packs(kb: Path) -> dict[str, str]:
    """The interview types: pack folder name -> the heading of its `PACK.md`."""
    found: dict[str, str] = {}
    for root in _pack_folders(kb):
        if not root.is_dir():
            continue
        for folder in sorted(root.iterdir(), key=lambda f: f.name):
            pack = folder / "PACK.md"
            if PACK_NAME.match(folder.name) and pack.is_file():
                first = pack.read_text(encoding="utf-8").splitlines()[:1]
                found[folder.name] = first[0].removeprefix("# ").strip() if first else folder.name
    return found


def skills(kb: Path, pack: str) -> list[dict[str, str]]:
    """The skill list for the outline keeper: each skill's name and the first line of its
    `SKILL.md`, which says when it applies. The rest of the file is never sent to the keeper."""
    folder = _pack(kb, pack)
    if folder is None or not (folder / "skills").is_dir():
        return []
    out = []
    for skill in sorted((folder / "skills").iterdir(), key=lambda f: f.name):
        path = skill / "SKILL.md"
        if path.is_file():
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()]
            out.append({"name": skill.name, "when": next((ln for ln in lines if ln), "")})
    return out


def _presets(kb: Path) -> dict[str, Any]:
    path = kb / "presets.json"
    if not path.is_file():
        return {}
    found = json.loads(path.read_text(encoding="utf-8"))
    return found if isinstance(found, dict) else {}


def preset(kb: Path, title: str) -> dict[str, str] | None:
    """The preset last used with a call of this title (win-11)."""
    found = _presets(kb).get(title)
    return found if isinstance(found, dict) else None


def remember(kb: Path, title: str, chosen: dict[str, str]) -> None:
    presets = _presets(kb) | {title: chosen}
    kb.mkdir(parents=True, exist_ok=True)
    (kb / "presets.json").write_text(
        json.dumps(presets, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )


def brief(kb: Path, title: str, profile: str, pack: str = "") -> list[dict[str, Any]]:
    """The tiles before the call: the agenda and the notes of the pack, the decisions of the
    last meeting in its series and your tasks from all of them. The pack of a meeting is named
    after the call. A series is the stored meetings with the same title and profile, so Company
    and Personal never mix."""
    pack = pack if PACK_NAME.match(pack) else slug(title)
    tiles: list[dict[str, Any]] = []
    agenda = kb / "packs" / pack / "agenda.md"
    if agenda.is_file():
        tiles += [
            t | {"size": "card", "source": str(agenda.relative_to(kb))}
            for t in _agenda_tiles(agenda)
        ]
    # The desk is bounded whatever the pack holds: the newest notes; the rest reach the call
    # through the index when the talk comes close to them.
    notes = sorted((kb / "notes" / pack).rglob("*.md"), key=lambda p: (-p.stat().st_mtime, p))
    tiles += [_note_tile(path, kb) for path in sorted(notes[:DESK_NOTES])]
    folders = [f.parent for f in (kb / "meetings").glob("*/*/*/summary.md")]
    series = sorted(
        (f for f in folders if (f / "meeting.md").is_file() and _header(f) == (title, profile)),
        key=lambda f: f.name,
        reverse=True,
    )
    seen: set[str] = set()
    for n, folder in enumerate(series):
        tile = {"points": [], "keys": [], "source": str((folder / "summary.md").relative_to(kb))}
        date = folder.name[:10]
        if n == 0:
            for name, text in _summary_lines(folder / "summary.md", "Decisions"):
                line = f"{name}, {date}"
                tiles.append(
                    tile | {"group": "last", "size": "sticker", "title": _short(text), "line": line}
                )
        for name, text in _summary_lines(folder / "summary.md", "Tasks for me"):
            if text not in seen:
                seen.add(text)
                line = f"{name}, {date}"
                tiles.append(
                    tile | {"group": "tasks", "size": "card", "title": _short(text), "line": line}
                )
    return [t | {"id": f"{t['group']}-{n}"} for n, t in enumerate(tiles, 1)]

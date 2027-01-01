"""The Markdown files of a meeting, written from its event log."""

from __future__ import annotations

import json
import re
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from .events import Event, elapsed
from .kb import KB, Doc, Providers, Scope, index, write_whole
from .meeting import Meeting
from .provider import Gate

SUMMARY_PROMPT = """You get the compact forms of the sections of a meeting: title, lines and \
exact facts. Write a summary of the whole meeting in at most 5 short lines, one per line, in \
the language with the code "{read}". Keep numbers, names and dates exactly as given. Output the \
lines only."""
SUMMARY_LINE = re.compile(r"^- (\S+) \*\*(.+?)\*\*: (.+?)(?: \(\[line \d+\]\((\S+)\)\))?$")
TRANSCRIPT_TOP = 2  # lines above the first phrase of `transcript.md`: the heading and a blank
MARKED = (("decision", "Decisions"), ("task_for_me", "Tasks for me"))
ASKED = (("Questions to me", "asked"), ("Tasks for me", "asked"), ("Decisions", "decided"))
GENERATED = "<!-- sufler: generated from the stored meetings; your own lines go outside it -->"
GENERATED_END = "<!-- sufler: end -->"
TITLE_WORDS = 12
POINTS = 3
DESK_NOTES = 30
DEFAULT_PACK = "data-scientist"
PACK_NAME = re.compile(r"^[\w-]+$")
TAG = re.compile(r"(?<!\w)#(\w[\w-]*)")


def slug(title: str) -> str:
    return re.sub(r"[^\w]+", "-", title.lower()).strip("-")[:40] or "meeting"


def title_tags(title: str) -> tuple[str, list[str]]:
    """A title as typed, `Second round #acme`: the title without its tags, and the tags."""
    tags = list(dict.fromkeys(t.lower() for t in TAG.findall(title)))
    return " ".join(TAG.sub(" ", title).split()), tags


def _series_tags(title: str, tags: list[str]) -> set[str]:
    """Your tags; with none, the whole title is the one tag, so only the same title joins."""
    # The prefix keeps a one-word title `Acme` apart from the tag `acme`.
    return set(tags) or {"title: " + " ".join(re.findall(r"\w+", title.lower()))}


def _name(meeting: Meeting, p: Event) -> str:
    """A voice you labelled during the meeting carries that label on all its phrases."""
    return str(meeting.voices.get(p.get("voice", ""), p["name"]) or p["speaker"])


def _line(meeting: Meeting, p: Event) -> str:
    return f"- {p['t'][:8]} **{_name(meeting, p)}**: {p['text']}"


def in_time(meeting: Meeting) -> list[int]:
    """Phrase ids in the order they were said: text of kept sound comes later than it was said."""
    if not meeting.phrases:
        return []
    first = meeting.phrases[min(meeting.phrases)]["t"]
    # Kept sound can be older than the first phrase: times within 12 hours either side sort.
    return sorted(
        meeting.phrases, key=lambda i: (elapsed(first, meeting.phrases[i]["t"]) + 43200) % 86400
    )


def transcript(meeting: Meeting) -> str:
    lines = [_line(meeting, meeting.phrases[i]) for i in in_time(meeting)]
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
    title, tags = title_tags(str(h.get("title") or ""))
    return (
        f"# {title or 'Meeting'}\n\n"
        f"- date: {h.get('date', '')}\n"
        f"- profile: {h.get('profile', '')}\n"
        f"- tags: {', '.join(tags)}\n"
        f"- people: {', '.join(people)}\n"
        f"- languages: {', '.join(languages)}\n"
        "- index: true\n"
    )


def _marked(meeting: Meeting, mark: str) -> list[str]:
    """Each marked phrase with its source: who said it, when, and its line in `transcript.md`."""
    ids = sorted({m["phrase"] for m in meeting.marks if m["mark"] == mark})
    row = {i: n for n, i in enumerate(in_time(meeting), TRANSCRIPT_TOP + 1)}
    return [
        f"{_line(meeting, meeting.phrases[i])} ([line {row[i]}](transcript.md#L{row[i]}))"
        for i in ids
        if i in meeting.phrases
    ]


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
    out = []
    for mark, part in (*MARKED, ("question_to_me", "Questions to me")):
        out += ["", f"## {part}", "", *(_marked(meeting, mark) or ["None marked."])]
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
    for name, text in files.items():
        write_whole(folder / name, text)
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


def _note_tile(doc: Doc) -> dict[str, Any]:
    """A subject document as a tile: its key words are `tags`, `aliases` and `tags_auto` of the
    front matter, written as `tags: [a, b]`."""
    text = [ln.strip() for ln in doc.text.splitlines()[doc.body :] if ln.strip()]
    heading = text[0].removeprefix("# ") if text and text[0].startswith("# ") else ""
    rest = text[1:] if heading else text
    return {
        "group": "prep",
        "title": _short(heading or Path(doc.path).stem.replace("-", " ")),
        "line": _short(rest[0]) if rest else "",
        "points": [],
        "keys": doc.keys,
        "size": "sticker",
        "source": doc.path,
    }


def _header(folder: Path) -> tuple[str, str, list[str]]:
    """Title, profile and tags of a stored meeting, from its `meeting.md`. A tag left in the
    heading counts as one; `tags_auto` is not read."""

    def field(name: str) -> str:
        return next((ln[len(name) :].strip() for ln in lines if ln.startswith(name)), "")

    lines = (folder / "meeting.md").read_text(encoding="utf-8").splitlines()
    title, inline = title_tags(lines[0].removeprefix("# ").strip() if lines else "")
    tags = [t.strip().lstrip("#").lower() for t in field("- tags:").split(",")]
    return title, field("- profile:"), [t for t in tags if t] or inline


def _summary_lines(path: Path, part: str) -> list[tuple[str, str, str, str]]:
    """(time, speaker, text, source link) of each line under the `## {part}` heading of a
    `summary.md`; a line written before sources were kept has an empty link."""
    found, inside = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            inside = line == f"## {part}"
        elif inside and (match := SUMMARY_LINE.match(line)):
            found.append((match[1], match[2], match[3], match[4] or ""))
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


def terms(kb: Path, pack: str) -> list[str]:
    """The names and product words of the pack's `terms.txt`, one per line, for speech to text."""
    folder = _pack(kb, pack)
    if folder is None or not (folder / "terms.txt").is_file():
        return []
    lines = (ln.strip() for ln in (folder / "terms.txt").read_text(encoding="utf-8").splitlines())
    return [ln for ln in lines if ln]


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
    write_whole(kb / "presets.json", json.dumps(presets, ensure_ascii=False, indent=1) + "\n")


def brief(
    kb: Path, title: str, profile: str, pack: str = "", providers: Providers | None = None
) -> list[dict[str, Any]]:
    """The tiles before the call: the agenda and the notes of the pack, the decisions of the
    last meeting in its series and your tasks from all of them. The pack of a meeting is named
    after the call. A series is the stored meetings of the same profile, so Company and Personal
    never mix, that share one of your tags (`Second round #acme`); with no tag, the calls of the
    same title."""
    title, tags = title_tags(title)
    pack = pack if PACK_NAME.match(pack) else slug(title)
    mine = _series_tags(title, tags)

    def in_series(folder: Path) -> bool:
        theirs, their_profile, their_tags = _header(folder)
        return their_profile == profile and bool(mine & _series_tags(theirs, their_tags))

    tiles: list[dict[str, Any]] = []
    agenda = kb / "packs" / pack / "agenda.md"
    if agenda.is_file():
        tiles += [
            t | {"size": "card", "source": str(agenda.relative_to(kb))}
            for t in _agenda_tiles(agenda)
        ]
    # The desk is bounded whatever the pack holds: the newest notes of the scope; the rest reach
    # the call through the index when the talk comes close to them.
    notes = KB(kb, Scope(profile, pack, providers or {})).read(f"notes/{pack}", DESK_NOTES)
    tiles += [_note_tile(doc) for doc in sorted(notes, key=lambda d: d.path)]
    folders = [f.parent for f in (kb / "meetings").glob("*/*/*/summary.md")]
    series = sorted(
        (f for f in folders if (f / "meeting.md").is_file() and in_series(f)),
        key=lambda f: f.name,
        reverse=True,
    )
    seen: set[str] = set()
    for n, folder in enumerate(series):
        tile = {"points": [], "keys": [], "source": str((folder / "summary.md").relative_to(kb))}
        date = folder.name[:10]
        if n == 0:
            for _, name, text, _ in _summary_lines(folder / "summary.md", "Decisions"):
                line = f"{name}, {date}"
                tiles.append(
                    tile | {"group": "last", "size": "sticker", "title": _short(text), "line": line}
                )
        for _, name, text, _ in _summary_lines(folder / "summary.md", "Tasks for me"):
            if text not in seen:
                seen.add(text)
                line = f"{name}, {date}"
                tiles.append(
                    tile | {"group": "tasks", "size": "card", "title": _short(text), "line": line}
                )
    return [t | {"id": f"{t['group']}-{n}"} for n, t in enumerate(tiles, 1)]


def _person_part(kb: Path, stem: str, scope: str) -> list[str]:
    """What the person of `people/<stem>.md` asked and decided in the stored meetings, newest
    meeting first, each with links to the meeting and to the line in its transcript. A file of
    a scope takes only the meetings of that profile, so another profile's talk never reaches
    the calls that see the file; a file with no scope is private and takes them all."""
    out: list[str] = []
    folders = sorted((f.parent for f in (kb / "meetings").glob("*/*/*/summary.md")), reverse=True)
    for folder in folders:
        if scope and not ((folder / "meeting.md").is_file() and _header(folder)[1] == scope):
            continue
        where = Path("..") / folder.relative_to(kb)
        rows: list[str] = []
        for part, verb in ASKED:
            for t, name, text, link in _summary_lines(folder / "summary.md", part):
                source = f" ([{t}]({(where / link).as_posix()}))" if link else f" ({t})"
                row = f"- {verb}: {text}{source}"
                if slug(name) == stem and row not in rows:
                    rows.append(row)
        if rows:
            title = _header(folder)[0] if (folder / "meeting.md").is_file() else folder.name
            meeting = (where / "summary.md").as_posix()
            out += ["", f"### [{title}, {folder.name[:10]}]({meeting})", "", *rows]
    return out


def people(kb: Path, names: list[str], scope: str) -> None:
    """Writes the generated part of `people/<name>.md`: a file is made for each name given, and
    every file already there, written by you or by Sufler, gets its part brought up to date.
    Only the lines between the two markers are Sufler's; everything outside them is yours and
    is never written. A new file takes the scope of the meeting it came from: with none, only a
    private call would see it."""
    folder = kb / "people"
    stems = {slug(n): n for n in names if n.strip()}
    if folder.is_dir():
        stems |= {p.stem: p.stem for p in folder.glob("*.md") if p.stem not in stems}
    for stem, name in sorted(stems.items()):
        path = folder / f"{stem}.md"
        new = f"---\nscope: {scope}\n---\n# {name}\n\n"
        old = path.read_text(encoding="utf-8") if path.is_file() else new
        found = _person_part(kb, stem, index._front(old.splitlines())[0].get("scope", ""))
        if not found and path.is_file() and GENERATED not in old:
            continue
        body = found or ["", "Nothing asked or decided in the stored meetings yet."]
        block = "\n".join([GENERATED, "## From meetings", *body, GENERATED_END])
        start, end = old.find(GENERATED), old.find(GENERATED_END)
        if 0 <= start < end:
            text = old[:start] + block + old[end + len(GENERATED_END) :]
        else:
            text = old.rstrip("\n") + ("\n\n" if old.strip() else "") + block + "\n"
        if text != old:
            write_whole(path, text)

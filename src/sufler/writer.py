"""The Markdown files of a meeting, written from its event log."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .events import Event, elapsed
from .kb import index, write_whole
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
TAG = re.compile(r"(?<!\w)#(\w[\w-]*)")


def slug(title: str) -> str:
    return re.sub(r"[^\w]+", "-", title.lower()).strip("-")[:40] or "meeting"


def title_tags(title: str) -> tuple[str, list[str]]:
    """A title as typed, `Second round #acme`: the title without its tags, and the tags."""
    tags = list(dict.fromkeys(t.lower() for t in TAG.findall(title)))
    return " ".join(TAG.sub(" ", title).split()), tags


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
    speakers = sorted({_name(meeting, p) for p in meeting.phrases.values() if p["name"]})
    languages = sorted({p["lang"] for p in meeting.phrases.values()})
    title, tags = title_tags(str(h.get("title") or ""))
    return (
        f"# {title or 'Meeting'}\n\n"
        f"- date: {h.get('date', '')}\n"
        f"- profile: {h.get('profile', '')}\n"
        f"- tags: {', '.join(tags)}\n"
        f"- people: {', '.join(speakers)}\n"
        f"- languages: {', '.join(languages)}\n"
        "- index: true\n"
    )


def transcript_lines(meeting: Meeting) -> dict[int, int]:
    """The line of each phrase in `transcript.md`, by phrase id."""
    return {i: n for n, i in enumerate(in_time(meeting), TRANSCRIPT_TOP + 1)}


def _marked(meeting: Meeting, mark: str) -> list[str]:
    """Each marked phrase with its source: who said it, when, and its line in `transcript.md`."""
    ids = sorted({m["phrase"] for m in meeting.marks if m["mark"] == mark})
    row = transcript_lines(meeting)
    return [
        f"{_line(meeting, meeting.phrases[i])} ([line {row[i]}](transcript.md#L{row[i]}))"
        for i in ids
        if i in meeting.phrases
    ]


async def summary(meeting: Meeting, gate: Gate | None) -> str:
    compacts = meeting.outline.compacts()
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
        opened = [s for s in meeting.outline.sections.values() if s.opened]
        out += [""] + [f"- {s.title}" for s in opened]
    return "\n".join(out) + "\n" + _marked_part(meeting)


def _marked_part(meeting: Meeting) -> str:
    out = []
    for mark, part in (*MARKED, ("question_to_me", "Questions to me")):
        out += ["", f"## {part}", "", *(_marked(meeting, mark) or ["None marked."])]
    return "\n".join(out) + "\n"


def relabelled(meeting: Meeting, written: dict[str, str]) -> dict[str, str]:
    """The files that carry voice names, written again after a label given in the view after
    the meeting. The summary keeps the lines the model wrote."""
    top = written["summary.md"].split(f"\n## {MARKED[0][1]}", 1)[0]
    return {
        "meeting.md": meeting_file(meeting),
        "transcript.md": transcript(meeting),
        "summary.md": top + _marked_part(meeting),
    }


def sections(meeting: Meeting) -> list[dict[str, Any]]:
    """The whole talk by section, for the view after the meeting. Each phrase carries its line
    in `transcript.md`, which the summary's links name."""
    out = []
    row = transcript_lines(meeting)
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
                "line": row[p["id"]],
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


def header(folder: Path) -> tuple[str, str, list[str]]:
    """Title, profile and tags of a stored meeting, from its `meeting.md`. A tag left in the
    heading counts as one; `tags_auto` is not read."""
    found = index.meeting_fields(folder)
    title, inline = title_tags(found.get("title", ""))
    tags = [t.strip().lstrip("#").lower() for t in found.get("tags", "").split(",")]
    return title, found.get("profile", ""), [t for t in tags if t] or inline


def summarized(kb: Path) -> list[Path]:
    """The stored meeting folders that have a summary; `header` reads an empty profile and
    title from one without its `meeting.md`."""
    return [f.parent for f in (kb / "meetings").glob("*/*/*/summary.md")]


def summary_lines(path: Path, part: str) -> list[tuple[str, str, str, str]]:
    """(time, speaker, text, source link) of each line under the `## {part}` heading of a
    `summary.md`; a line written before sources were kept has an empty link."""
    found, inside = [], False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            inside = line == f"## {part}"
        elif inside and (match := SUMMARY_LINE.match(line)):
            found.append((match[1], match[2], match[3], match[4] or ""))
    return found


def _person_part(kb: Path, stem: str, scope: str) -> list[str]:
    """What the person of `people/<stem>.md` asked and decided in the stored meetings, newest
    meeting first, each with links to the meeting and to the line in its transcript. A file of
    a scope takes only the meetings of that profile, so another profile's talk never reaches
    the calls that see the file; a file with no scope is private and takes them all."""
    out: list[str] = []
    for folder in sorted(summarized(kb), reverse=True):
        title, folder_scope, _ = header(folder)
        if scope and folder_scope != scope:
            continue
        where = Path("..") / folder.relative_to(kb)
        rows: list[str] = []
        for part, verb in ASKED:
            for t, name, text, link in summary_lines(folder / "summary.md", part):
                source = f" ([{t}]({(where / link).as_posix()}))" if link else f" ({t})"
                row = f"- {verb}: {text}{source}"
                if slug(name) == stem and row not in rows:
                    rows.append(row)
        if rows:
            meeting = (where / "summary.md").as_posix()
            out += ["", f"### [{title or folder.name}, {folder.name[:10]}]({meeting})", "", *rows]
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
        found = _person_part(kb, stem, index.front_matter(old.splitlines())[0].get("scope", ""))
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


# MARKS in web/done.ts names the same marks.
RATINGS = USED, NOT_USEFUL = ("used", "not useful")


def ratings(events: list[Event]) -> list[dict[str, Any]]:
    """The tiles that were a card or larger and the coding tabs of a call, each marked used or
    not useful: a click or pin counts as used and a dismiss as not useful, until you mark it
    yourself in the view after the meeting. None is still unmarked."""
    titles: dict[str, str] = {}
    out: dict[str, dict[str, Any]] = {}
    # Kept for every tile: a click makes a sticker a card only after its focus event.
    marks: dict[str, str] = {}
    for e in events:
        kind = e["type"]
        if kind == "tile" and e.get("op") == "add":
            titles[e["id"]] = e.get("title", "")
        if kind == "tile" and e.get("size") in ("card", "large") and e["id"] in titles:
            out.setdefault(e["id"], {"id": e["id"], "kind": "tile", "title": titles[e["id"]]})
        elif kind == "coding" and e.get("op") == "tab":
            out[e["tab"]] = {"id": e["tab"], "kind": "tab", "title": e.get("title", "")}
        elif kind in ("focus", "pin") and e.get("tile") and e.get("on", True):
            marks.setdefault(e["tile"], USED)
        elif kind == "dismiss" and e.get("tile"):
            marks.setdefault(e["tile"], NOT_USEFUL)
        elif kind == "rate" and e.get("id"):
            marks[e["id"]] = e["mark"]
    return [item | {"mark": marks.get(item["id"])} for item in out.values()]

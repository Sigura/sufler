"""The tiles on the desk before a call, from the pack's agenda and notes and the stored
meetings of its series."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .kb import KB, PACK_NAME, Doc, Providers, Scope, write_whole
from .writer import header, slug, summarized, summary_lines, title_tags

TITLE_WORDS = 12
POINTS = 3
DESK_NOTES = 30


def _series_tags(title: str, tags: list[str]) -> set[str]:
    """Your tags; with none, the whole title is the one tag, so only the same title joins."""
    # The prefix keeps a one-word title `Acme` apart from the tag `acme`.
    return set(tags) or {"title: " + " ".join(re.findall(r"\w+", title.lower()))}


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
        theirs, their_profile, their_tags = header(folder)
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
    series = sorted(filter(in_series, summarized(kb)), key=lambda f: f.name, reverse=True)
    seen: set[str] = set()
    for n, folder in enumerate(series):
        tile = {"points": [], "keys": [], "source": str((folder / "summary.md").relative_to(kb))}
        date = folder.name[:10]
        if n == 0:
            for _, name, text, _ in summary_lines(folder / "summary.md", "Decisions"):
                line = f"{name}, {date}"
                tiles.append(
                    tile | {"group": "last", "size": "sticker", "title": _short(text), "line": line}
                )
        for _, name, text, _ in summary_lines(folder / "summary.md", "Tasks for me"):
            if text not in seen:
                seen.add(text)
                line = f"{name}, {date}"
                tiles.append(
                    tile | {"group": "tasks", "size": "card", "title": _short(text), "line": line}
                )
    return [t | {"id": f"{t['group']}-{n}"} for n, t in enumerate(tiles, 1)]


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

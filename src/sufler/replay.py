"""Replay of a saved event log, and the numbers a scenario is scored by."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .config import Config, machine_for
from .events import Event, EventLog, elapsed
from .meeting import Meeting
from .provider import Gate

FOUND_WITHIN_S = 15
BOUNDARY_OPS = {"new", "sub", "back"}
REPLAYED_ACTIONS = {"new_section", "undo_section", "undo_dismiss"}


def _fields(event: Event, *drop: str) -> dict[str, Any]:
    return {k: v for k, v in event.items() if k not in ("t", "type", *drop)}


async def replay(
    events: list[Event],
    out: Path,
    config: Config,
    phrases_only: bool = False,
    speed: float = 0,
    meeting: Meeting | None = None,
) -> Meeting:
    """Feed a saved log into a meeting. A full replay repeats every event and calls no model
    (arch-01). With `phrases_only` only what came from outside is fed in, the phrases, the
    agenda, the pack, the tiles of the brief, your section actions and what you did to tiles,
    and the stages run again."""
    header = next(e for e in events if e["type"] == "meeting")
    if meeting is None:
        meeting = Meeting(EventLog(out), config, None, realtime=speed > 0)
        if phrases_only:
            profile = config.profile(header["profile"])

            def log_call(**fields: Any) -> None:
                meeting.emit("call", **fields)

            meeting.gate = Gate(profile, log_call, machine=lambda: machine_for(config))
    previous = header["t"]
    for event in events:
        # A phrase is stamped with its start, so it can come after events with a later `t`.
        if (step := _after(previous, event["t"])) > 0:
            if speed > 0:
                await asyncio.sleep(step / speed)
            previous = event["t"]
        kind, t = event["type"], event["t"]
        if not phrases_only:
            meeting.emit(kind, t=t, **_fields(event))
        elif kind == "meeting":
            meeting.emit(kind, t=t, **_fields(event), replay=True)
        elif (
            kind == "pack"
            or (kind == "outline" and event["op"] == "agenda")
            # The tiles of the old type go when the type changes.
            or (kind == "tile" and event["op"] == "remove" and event.get("why") == "pack")
            or (
                # Parts of a divided tile, tiles from the talk and a dismissed tile brought back
                # come again from the stages and from your actions.
                kind == "tile"
                and event["op"] == "add"
                and "after" not in event
                and "phrase" not in event
                and event.get("why") != "undo"
            )
        ):
            meeting.emit(kind, t=t, **_fields(event))
        elif kind == "focus":
            meeting.focus(event["tile"], t)
        elif kind == "divide":
            meeting.divide(event["tile"], t)
        elif kind == "pin" and event["on"] != bool(
            meeting.tiles.get(event["tile"], {}).get("pinned")
        ):
            meeting.pin(event["tile"], t)
        elif kind == "dismiss":
            meeting.dismiss(event["tile"], t)
        elif kind == "phrase":
            await meeting.phrase(t, **_fields(event, "id"))
        elif kind == "action" and event["name"] in REPLAYED_ACTIONS:
            meeting.action(event["name"], t)
    if phrases_only:
        await meeting.finish(previous)
    return meeting


def _after(start: str, end: str) -> float:
    """Seconds from `start` to `end`; negative when `end` is the earlier one."""
    seconds = elapsed(start, end)
    return seconds - 86400 if seconds > 43200 else seconds


def score(events: list[Event], marks: dict[str, Any]) -> dict[str, Any]:
    """Boundaries and questions of a run against the ones marked by hand.

    `marks` is {"boundaries": [phrase id, ...], "questions": [phrase id, ...]}: the first
    phrase of each section, and the phrases that ask something of you."""
    phrases = {e["id"]: e for e in events if e["type"] == "phrase"}
    merged = {e["id"] for e in events if e["type"] == "outline" and e["op"] == "merge"}
    opened = [
        e
        for e in events
        if e["type"] == "outline" and e["op"] in BOUNDARY_OPS and e["id"] not in merged
    ]
    opened = [e for e in opened if e["from"] in phrases and e["from"] != min(phrases)]
    found: list[dict[str, Any]] = []
    used: set[int] = set()
    for want in marks.get("boundaries", []):
        at = phrases[want]["t"]
        near = [
            (abs(_after(at, phrases[e["from"]]["t"])), index)
            for index, e in enumerate(opened)
            if index not in used and _after(at, e["t"]) <= FOUND_WITHIN_S
        ]
        distance, match = min(near, default=(0.0, None))
        if distance > FOUND_WITHIN_S:
            match = None
        if match is not None:
            used.add(match)
        delay = round(_after(at, opened[match]["t"]), 1) if match is not None else None
        found.append({"phrase": want, "found": match is not None, "seconds": delay})
    questions = {
        e["phrase"] for e in events if e["type"] == "mark" and e["mark"] == "question_to_me"
    }
    wanted = set(marks.get("questions", []))
    calls = [e for e in events if e["type"] == "call"]
    return {
        "boundaries": found,
        "boundaries_found": sum(b["found"] for b in found),
        "boundaries_missed": sum(not b["found"] for b in found),
        "boundaries_false": len(opened) - len(used),
        "questions_found": len(questions & wanted),
        "questions_missed": sorted(wanted - questions),
        "questions_false": sorted(questions - wanted),
        "calls": len(calls),
        "tokens": sum(c.get("tokens", 0) for c in calls),
    }


def load_marks(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        marks = json.load(f)
    if not isinstance(marks, dict):
        raise ValueError(f"{path}: expected an object with 'boundaries' and 'questions'")
    return marks

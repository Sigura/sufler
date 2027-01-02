"""The outline of a meeting as a fold over its `phrase` and `outline` events.

The same fold builds the outline in a live meeting, in a replay and after a crash, so the
three cannot disagree. Rules that decide which events to write live in keeper.py."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .events import Event

MAX_LEVEL = 3


@dataclass
class Section:
    id: int
    title: str
    parent: int | None = None
    level: int = 1
    agenda: bool = False
    forced: bool = False
    untitled: bool = False
    opened: bool = False
    t: str = ""
    phrases: list[int] = field(default_factory=list)
    compacted: int = 0  # phrases already covered by a compact form
    lines: list[str] = field(default_factory=list)
    facts: list[dict[str, Any]] = field(default_factory=list)


class Outline:
    def __init__(self) -> None:
        self.sections: dict[int, Section] = {}
        self.order: list[int] = []
        self.open: int | None = None
        self.trail: list[int] = []  # sections in the order they were opened

    @property
    def current(self) -> Section | None:
        return self.sections[self.open] if self.open is not None else None

    def next_id(self) -> int:
        return max(self.sections, default=0) + 1

    def previous(self) -> Section | None:
        """The section that was open before the current one."""
        for sid in reversed(self.trail):
            if sid != self.open and sid in self.sections:
                return self.sections[sid]
        return None

    def apply(self, event: Event) -> None:
        if event["type"] == "phrase":
            if self.current:
                self.current.phrases.append(event["id"])
        elif event["type"] == "compact":
            section = self.sections.get(event["section"])
            if section:
                section.compacted = event["upto"]
                section.lines += event["lines"]
                section.facts += event["facts"]
        elif event["type"] == "outline":
            getattr(self, f"_{event['op']}")(event)

    def _agenda(self, e: Event) -> None:
        self.sections[e["id"]] = Section(e["id"], e["title"], agenda=True)
        self.order.append(e["id"])

    def _new(self, e: Event) -> None:
        section = Section(
            e["id"],
            e["title"],
            forced=e.get("forced", False),
            untitled=e.get("untitled", False),
        )
        self.sections[section.id] = section
        self.order.append(section.id)
        self._enter(section, e)

    def _sub(self, e: Event) -> None:
        parent = self.sections[e["parent"]]
        section = Section(e["id"], e["title"], parent=parent.id, level=parent.level + 1)
        self.sections[section.id] = section
        family = [i for i, sid in enumerate(self.order) if self._under(sid, parent.id)]
        self.order.insert(family[-1] + 1, section.id)
        self._enter(section, e)

    def _back(self, e: Event) -> None:
        self._enter(self.sections[e["id"]], e)

    def _title(self, e: Event) -> None:
        section = self.sections[e["id"]]
        section.title, section.untitled = e["title"], False

    def _merge(self, e: Event) -> None:
        gone, into = self.sections[e["id"]], self.sections[e["into"]]
        into.phrases = sorted(into.phrases + gone.phrases)
        gone.phrases = []
        self.trail = [sid for sid in self.trail if sid != gone.id]
        if gone.agenda:
            gone.opened = False
        else:
            del self.sections[gone.id]
            self.order.remove(gone.id)
        self.open = into.id

    def _enter(self, section: Section, e: Event) -> None:
        current = self.current
        if current and current is not section:
            moved = [p for p in current.phrases if p >= e["from"]]
            current.phrases = [p for p in current.phrases if p < e["from"]]
            section.phrases += moved
        if not section.opened:
            section.opened, section.t = True, e["t"]
        self.open = section.id
        self.trail.append(section.id)

    def _chain(self, sid: int) -> list[Section]:
        """The section and its parents, up to the root."""
        chain = [self.sections[sid]]
        while chain[-1].parent is not None:
            chain.append(self.sections[chain[-1].parent])
        return chain

    def _under(self, sid: int, ancestor: int) -> bool:
        return any(s.id == ancestor for s in self._chain(sid))

    def context(self) -> str:
        """The titles of the root section and of the open section: no agent remembers the call,
        the outline does. A title the keeper has not given yet says nothing and is left out."""
        section = self.current
        if not section:
            return ""
        chain = self._chain(section.id)
        ends = [chain[-1], section] if len(chain) > 1 else [section]
        return " ".join(s.title for s in ends if not s.untitled)

    def compacts(self) -> list[dict[str, Any]]:
        """The compact form of each section the talk reached, for a model to sum up the call."""
        return [
            {"title": s.title, "lines": s.lines, "facts": [f["text"] for f in s.facts]}
            for s in self.sections.values()
            if s.opened and (s.lines or s.facts)
        ]

    def view(self) -> list[dict[str, Any]]:
        return [
            {
                "id": s.id,
                "title": s.title,
                "level": s.level,
                "open": s.id == self.open,
                "grey": not s.opened,
                "phrases": len(s.phrases),
                "t": s.t,
                "lines": s.lines,
            }
            for s in (self.sections[sid] for sid in self.order)
        ]

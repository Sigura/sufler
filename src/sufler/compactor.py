"""The compact form of each section, written once the talk leaves it, and the title of a call
you did not name, from those forms when it ends."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from . import keeper
from .events import spawn

if TYPE_CHECKING:
    from .meeting import Meeting


class Compactor:
    def __init__(self, meeting: Meeting) -> None:
        self.meeting = meeting
        self._tasks: set[asyncio.Task[None]] = set()
        self._compacting: set[int] = set()

    def closed(self, include_open: bool = False) -> None:
        m = self.meeting
        if not m.gate:
            return
        for section in m.outline.sections.values():
            waiting = (
                len(section.phrases) > section.compacted and section.id not in self._compacting
            )
            if waiting and (include_open or section.id != m.outline.open):
                self._compacting.add(section.id)
                spawn(self._compact(section.id), self._tasks)

    async def finish(self, t: str | None) -> None:
        """At the end every section is compacted, the open one too, before the title is asked."""
        self.closed(include_open=True)
        while self._tasks:
            await asyncio.gather(*self._tasks)
        await self._name_from_talk(t)

    async def _compact(self, section_id: int) -> None:
        """A closed section is frozen, so its compact form is written once. A section the talk
        came back to gets a second part for the new phrases only; the first is never rewritten."""
        m = self.meeting
        assert m.gate
        try:
            section = m.outline.sections[section_id]
            ids = section.phrases[section.compacted :]
            phrases = {i: m.phrases[i] for i in ids}
            reply = await m.gate.chat(
                "compact", keeper.COMPACT_PROMPT, keeper.compact_material(list(phrases.values()))
            )
            parsed = keeper.parse_json(reply)
            if parsed and section_id in m.outline.sections:
                lines, facts = keeper.compact(parsed, phrases)
                upto = section.compacted + len(ids)
                m.emit("compact", section=section_id, upto=upto, lines=lines, facts=facts)
        finally:
            self._compacting.discard(section_id)

    async def _name_from_talk(self, t: str | None) -> None:
        """A call you did not name gets a title when it ends: the first tile you clicked, else one
        from its talk; no title is asked of you. A title you typed is never replaced."""
        m = self.meeting
        if not m.header.get("untitled"):
            return
        if m.first_picked:
            m.emit("title", t=t, title=" ".join(m.first_picked.replace("#", " ").split()))
            return
        compacts = m.outline.compacts()
        if not m.gate or not compacts:
            return
        reply = await m.gate.chat(
            "summary",
            keeper.TITLE_PROMPT.format(words=keeper.TITLE_FROM_TALK_WORDS),
            json.dumps(compacts, ensure_ascii=False),
        )
        words = (reply or "").replace("#", " ").strip().strip("\"'«».").split()
        if words:
            m.emit("title", t=t, title=" ".join(words[: keeper.TITLE_FROM_TALK_WORDS]))

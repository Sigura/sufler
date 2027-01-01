"""The calls for the tile you gather: the details of the tile, written once, and the order of
its related tiles by a stronger model."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from . import keeper
from .board import related_tiles
from .events import end_stream, spawn
from .kb import KB, scope_for

if TYPE_CHECKING:
    from .meeting import Meeting

# A gather waits this long for the stronger model to order the related tiles; ORDER_WAIT_MS in
# web/page.ts is the same wait on the page.
ORDER_WAIT_S = 0.3


class Gathered:
    def __init__(self, meeting: Meeting) -> None:
        self.meeting = meeting
        self.ordering: asyncio.Task[None] | None = None
        self.tasks: set[asyncio.Task[None]] = set()  # the details calls, for the meeting's end
        self._writing: dict[str, asyncio.Task[None]] = {}  # tile id -> its details call

    def drop(self, tile_id: str) -> None:
        """A removed tile takes its details call with it: nobody is left to read the answer."""
        task = self._writing.pop(tile_id, None)
        if task:
            task.cancel()
            self.tasks.discard(task)

    def will_order(self, tile_id: str | None, related: list[str]) -> bool:
        """The page waits ORDER_WAIT_S for an order only when one is asked for."""
        return bool(tile_id and self.meeting.gate and len(related) > 1)

    def order_later(self, tile_id: str | None, related: list[str]) -> None:
        if self.ordering:
            self.ordering.cancel()
        self.ordering = None
        if tile_id and self.will_order(tile_id, related):
            self.ordering = asyncio.create_task(self._order(tile_id, related))

    async def _order(self, tile_id: str, related: list[str]) -> None:
        """A stronger model orders the gathered tiles. Past ORDER_WAIT_S the frame keeps the
        first order; tile sizes never wait for it."""
        m = self.meeting
        assert m.gate
        said = [m.phrases[p] for p in sorted(m.phrases)[-keeper.SAID_PHRASES :]]
        material = keeper.order_material(
            m.tiles[tile_id], m.outline.context(), said, [m.tiles[i] for i in related]
        )
        try:
            reply = await asyncio.wait_for(
                m.gate.chat("order", keeper.ORDER_PROMPT, material), ORDER_WAIT_S
            )
        except TimeoutError:
            if not m.ended:
                m.emit("order", tile=tile_id, related=None, late=True)
            return
        parsed = keeper.parse_json(reply)
        if parsed and m.focused == tile_id and not m.ended:
            m.emit("order", tile=tile_id, related=keeper.order(parsed, related))

    def write(self, tile_id: str) -> None:
        """Level 2 is written once per tile: gathered again, it shows what was written. A sub
        agent still writing for a tile you let go finishes, and its text is kept."""
        m = self.meeting
        if not m.gate or "details" in m.tiles[tile_id] or tile_id in self._writing:
            return
        self._writing[tile_id] = spawn(self._details_for(tile_id), self.tasks)

    def _note(self, source: str) -> str:
        """The text of a document of the knowledge base in the meeting's scope."""
        m = self.meeting
        docs = (
            KB(m.config.kb, scope_for(m.config, m.profile, m.pack)).read(source) if source else []
        )
        return next((d.text for d in docs if d.path == source), "")[: keeper.NOTE_CHARS]

    async def _details_for(self, tile_id: str) -> None:
        m = self.meeting
        assert m.gate
        shown, written = "", False
        try:
            tile = m.tiles[tile_id]
            documents = [
                {"path": m.tiles[i]["source"], "title": m.tiles[i]["title"]}
                for i in [tile_id, *related_tiles(m.tiles, m.matched, tile_id)]
                if m.tiles[i].get("source")
            ]
            documents = list({d["path"]: d for d in documents}.values())
            said = [m.phrases[p] for p, ids in sorted(m.matched.items()) if tile_id in ids]
            pieces: list[str] = []

            def more(piece: str) -> None:
                nonlocal shown
                pieces.append(piece)
                text = keeper.explain_so_far("".join(pieces))
                if len(text) > len(shown) and m.on_stream:
                    m.on_stream(
                        {"type": "details_text", "tile": tile_id, "more": text[len(shown) :]}
                    )
                    shown = text

            reply = await m.gate.stream(
                "details",
                keeper.DETAILS_PROMPT.format(read=m.config.read),
                keeper.details_material(tile, self._note(tile.get("source", "")), said, documents),
                more,
            )
            parsed = keeper.parse_json(reply)
            found = keeper.details(parsed, documents) if parsed else None
            if found and tile_id in m.tiles and not m.ended:
                m.emit("details", tile=tile_id, **found)
                written = True
        finally:
            # A call that failed or was cancelled takes back the half the page shows, or its
            # "Writing details…" when nothing came.
            clear = {"type": "details_text", "tile": tile_id, "clear": True}
            end_stream(self._writing, tile_id, None if written else clear, m.on_stream)

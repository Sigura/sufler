"""One meeting: the stages between the text source and the event log."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import coding, keeper
from .config import Config
from .events import Event, EventLog, elapsed, read_log
from .kb import KB, Hit, embedding_provider, query_provider, scope_for
from .names import NameAlert
from .outline import Outline
from .provider import Gate

KEEPER_EVERY_S = 3
KEEPER_PHRASES = 10
HOLD_PHRASES = 5
SIZES = ("word", "sticker", "card", "large")
WORD, STICKER, CARD, LARGE = range(4)
LIMITS = {LARGE: 2, CARD: 5}
FADE_S = 120
OUT_OF_ORDER_S = 60  # how far back a phrase of the other stream can come
STORE_TILES = 8  # tiles from search hits on screen at once
STORE_HITS = 3
QUERY_PHRASES = 3  # the last phrases in a search query, after the section titles
# A dismiss counts on the tile's siblings too: each needs DISMISS_PENALTY more signals to grow,
# and the MUTE_AFTER-th dismiss in one group mutes it. Starting values, tuned after real use.
DISMISS_PENALTY = 1
MUTE_AFTER = 2
# Tiles this close in meaning are siblings; this close, they say the same thing and merge.
# Starting values, to be tuned on real calls.
SIBLING_CLOSE = 0.8
DUPLICATE_CLOSE = 0.92
# A gather waits this long for the stronger model to order the related tiles.
ORDER_WAIT_S = 0.3
MADE_IN_CALL = ("talk", "store")
# Tiles that are a part of a document: the same source makes them siblings. An agenda or a
# summary is one file of many subjects.
DOCUMENT_GROUPS = ("prep", "store")


class Meeting:
    def __init__(self, log: EventLog, config: Config, gate: Gate | None, realtime: bool = True):
        self.log = log
        self.config = config
        self.gate = gate
        self.realtime = realtime
        self.header: Event = {}
        self.profile = ""
        self.pack = ""
        self.skills: list[dict[str, str]] = []  # the pack's skill list for the outline keeper
        self.outline = Outline()
        self.phrases: dict[int, Event] = {}
        self.marks: list[Event] = []
        self.voices: dict[str, str] = {}  # labels you gave the voice groups
        self.names = NameAlert(config.names)
        self.paused = False
        self.ended = False
        self._pending: list[int] = []
        self._flag: tuple[int, str] | None = None
        self._last_keeper = ""
        self._hold_until = 0
        self._keeper_task: asyncio.Task[None] | None = None
        self._compacts: set[asyncio.Task[None]] = set()
        self._compacting: set[int] = set()
        self._vectors: dict[int, list[float]] = {}
        self._tile_vectors: dict[str, list[float]] = {}
        self._keyed: set[tuple[int, str]] = set()  # (phrase, tile) of each key word signal
        # Tiles large as the subject of the last question, with the section it was asked in.
        self._questioned: dict[str, int | None] = {}
        self._shifts: set[asyncio.Task[None]] = set()
        self._shift_lock = asyncio.Lock()
        self.tiles: dict[str, Event] = {}  # id -> the tile, with its size, `last` and `since`
        self.matched: dict[int, list[str]] = {}  # phrase id -> tiles it gave a signal
        self.dismissed: list[Event] = []  # tiles you dismissed, as they were: not useful
        self._dismisses: list[Event] = []  # the dismiss events, one per tile in `dismissed`
        self._can_undo = False
        self._penalty: dict[str, int] = {}  # tile -> signals it still needs before it grows
        self._mutes: list[list[str]] = []  # each muted group, as the dismissed tiles that make it
        self._freed: set[str] = set()  # tiles a click, a pin or a question to you brought back
        self.merged: list[Event] = []  # tiles merged into a near duplicate, as they were
        self._ordering: asyncio.Task[None] | None = None
        self._tile_order = 0
        self._talk_count = 0
        self._store_count = 0
        self._lookup_count = 0
        self.store: KB | None = None
        self._store_opened = False
        self._store_off = False  # the reason the store gives no tiles was shown once
        self._model = ""  # the model of the phrase vectors and the tile vectors
        self._embeds: list[Event] = []  # the embedding calls, for the load of the call
        self._last_search = ""  # the time of the phrase the last search was made for
        self.focused: str | None = None  # the gathered tile
        self.first_picked: str | None = None  # the title of the first tile you clicked
        self._details: set[asyncio.Task[None]] = set()
        self._translations: set[asyncio.Task[None]] = set()
        self._call_lang = ""  # the language the others speak
        self._other_lang = ""  # another language, heard in the last phrase only
        self._saying: set[tuple[str, str]] = set()
        self._warming: asyncio.Task[None] | None = None
        self._warmed = False
        self._detailing: dict[str, asyncio.Task[None]] = {}
        # The coding space of an interview: a tab per task, and the solving call of each.
        self.coding: dict[str, dict[str, Any]] = {}
        self._solving: dict[str, asyncio.Task[None]] = {}
        self._last_task: dict[tuple[str, str], dict[str, str]] = {}  # by source and url
        # Text still being written goes to the page only, never into the log.
        self.on_stream: Callable[[dict[str, Any]], None] | None = None

    @classmethod
    def resume(cls, path: Path, config: Config) -> Meeting:
        """Continue a meeting whose hub was killed: the state is folded back from its log."""
        events = read_log(path, repair=True)
        meeting = cls(EventLog(path), config, None)
        for event in events:
            meeting._fold(event)
        meeting._pending = []
        return meeting

    def emit(self, type_: str, t: str | None = None, **fields: Any) -> Event:
        event = self.log.append(type_, t, **fields)
        self._fold(event)
        if type_ == "tile" and event["op"] == "add":
            self._say_card(event["id"])
        elif type_ == "phrase" and event.get("speaker") == "others":
            lang = event.get("lang", "en")
            # One phrase in another language may be a misheard one or a quote: the call's
            # language changes on the second phrase in a row, or on the first of the call.
            self._other_lang = lang if lang != self._call_lang and lang != self._other_lang else ""
            if lang != self._call_lang and (not self._call_lang or not self._other_lang):
                self._call_lang = lang
                for tile_id in list(self.tiles):
                    self._say_card(tile_id)
        return event

    def _say_card(self, tile_id: str) -> None:
        """While the others speak a language you do not read, a card's line gets its wording in
        their language, to say aloud. The card is shown without waiting for it."""
        lang, tile = self._call_lang, self.tiles.get(tile_id)
        if not tile or not tile.get("line") or not self.gate or self.ended:
            return
        # A decision or a task from an earlier call has "who, when" as its line.
        if tile["group"] in ("last", "tasks"):
            return
        if lang in ("", self.config.read) or tile.get("call_lang") == lang:
            return
        if (tile_id, lang) in self._saying:
            return
        self._saying.add((tile_id, lang))
        task = asyncio.create_task(self._card_line(tile_id, tile["line"], lang))
        self._translations.add(task)
        task.add_done_callback(self._translations.discard)

    async def _card_line(self, tile_id: str, line: str, lang: str) -> None:
        assert self.gate
        start = time.monotonic()
        try:
            text = await self.gate.translate(line, self.config.read, lang)
        finally:
            self._saying.discard((tile_id, lang))
        if lang != self._call_lang:
            # The others changed language meanwhile: the card gets the current one instead.
            self._say_card(tile_id)
        elif text and tile_id in self.tiles and not self.ended:
            ms = int((time.monotonic() - start) * 1000)
            self.emit("card_line", tile=tile_id, lang=lang, text=text, ms=ms)

    def _fold(self, e: Event) -> None:
        kind = e["type"]
        if kind == "meeting":
            self.header = e
            self.profile = e["profile"]
        elif kind == "title":
            self.header = self.header | {"title": e["title"]}
        elif kind == "pack":
            self.pack, self.skills = e["pack"], e["skills"]
        elif kind == "phrase":
            self.phrases[e["id"]] = e
        elif kind == "coding":
            self._fold_coding(e)
        elif kind == "task":
            last = self._last_task.setdefault((e["source"], e.get("url", "")), {})
            last |= {k: e[k] for k in ("text", "code") if k in e}
        elif kind == "mark":
            self.marks.append(e)
            # A question to you keeps its tile large past the next question.
            # It also brings back a muted subject it names, penalty and all.
            if e["mark"] == "question_to_me":
                for tile_id in self.matched.get(e["phrase"], []):
                    self._questioned.pop(tile_id, None)
                    self._free(tile_id)
        elif kind == "action":
            if e["name"] == "pause":
                self.paused = e["on"]
            elif e["name"] == "undo_dismiss":
                self.dismissed.pop()
                last = self._dismisses.pop()
                for tile_id in last["siblings"]:
                    self._penalty.pop(tile_id, None)
                if last.get("mute"):
                    self._mutes.pop()
                self._can_undo = False
            elif e["name"] == "private":
                self.profile = "private"
            elif e["name"] in ("new_section", "undo_section"):
                self._hold_until = max(self.phrases, default=0) + HOLD_PHRASES
        elif kind == "voice":
            self.voices[e["voice"]] = e["name"]
        elif kind == "tile":
            self._fold_tile(e)
        elif kind == "card_line":
            if e["tile"] in self.tiles:
                self.tiles[e["tile"]] |= {"call_lang": e["lang"], "call_line": e["text"]}
        elif kind == "lookup":
            self._lookup_count += 1
            # A question's search can be logged before an earlier phrase's: the time never goes
            # back.
            said = self.phrases[e["phrase"]]["t"]
            if not self._last_search or elapsed(self._last_search, said) < 43200:
                self._last_search = said
        elif kind == "store_off":
            self._store_off = True
        elif kind == "call" and e.get("stage") == "embed" and "chars" in e:
            self._embeds.append(e)
        elif kind == "focus":
            self.focused = e["tile"]
            if e["tile"] in self.tiles and self.first_picked is None:
                self.first_picked = self.tiles[e["tile"]]["title"]
            if e["tile"]:
                self._free(e["tile"])
                for tile_id in e["related"]:
                    self._penalty.pop(tile_id, None)
        elif kind == "dismiss":
            if e["tile"] in self.tiles:
                self.dismissed.append(self.tiles[e["tile"]])
                self._dismisses.append(e)
                self._can_undo = True
                for tile_id in e.get("siblings", []):
                    self._penalty[tile_id] = DISMISS_PENALTY
                if e.get("mute"):
                    self._mutes.append(e["mute"])
        elif kind == "details":
            if e["tile"] in self.tiles:
                self.tiles[e["tile"]]["details"] = {
                    k: e[k] for k in ("explain", "example", "sources")
                }
                self.tiles[e["tile"]]["diagram"] = e.get("diagram", "")
        elif kind == "diagram_failed":
            if e["tile"] in self.tiles:
                self.tiles[e["tile"]]["diagram_failed"] = self.tiles[e["tile"]].get("diagram")
        elif kind == "pin":
            if e["tile"] in self.tiles:
                self.tiles[e["tile"]]["pinned"] = e["on"]
            if e["on"]:
                self._free(e["tile"])
        elif kind == "signal":
            if e.get("penalty"):
                self._penalty[e["tile"]] = self._penalty.get(e["tile"], 1) - 1
            if e["phrase"] is not None:
                self.matched.setdefault(e["phrase"], []).append(e["tile"])
                if e["why"] in ("own", "others", "question"):
                    self._keyed.add((e["phrase"], e["tile"]))
            if e["tile"] in self.tiles:
                self.tiles[e["tile"]]["last"] = e["t"]
        elif kind == "end":
            self.ended = True
        self.outline.apply(e)

    def _fold_tile(self, e: Event) -> None:
        self._tile_order += 1
        if e["op"] == "add" and e.get("group") == "talk":
            self._talk_count += 1
        if e["op"] == "add" and e.get("group") == "store":
            self._store_count += 1
        if e["op"] == "remove":
            gone = self.tiles.pop(e["id"], None)
            if gone and e.get("why") == "duplicate":
                self.merged.append(gone)
            return
        if e["op"] == "add":
            tile = {k: v for k, v in e.items() if k not in ("t", "type", "op")}
            self.tiles[e["id"]] = tile
        elif e["id"] in self.tiles:
            tile = self.tiles[e["id"]]
            tile["size"] = e["size"]
            if e.get("why") == "last_question":
                self._questioned[e["id"]] = self.outline.open
            else:
                self._questioned.pop(e["id"], None)
        else:
            return
        tile["last"], tile["since"] = e["t"], self._tile_order

    def _size(self, tile_id: str) -> int:
        return SIZES.index(self.tiles[tile_id]["size"])

    def _resize(self, t: str | None, tile_id: str, size: int, why: str) -> None:
        self.emit("tile", t=t, op="size", id=tile_id, size=SIZES[size], why=why)

    def _grow(self, t: str | None, tile_id: str, size: int, why: str = "signal") -> None:
        """A tile grows to `size`; above the limit of that size the one that reached it first
        shrinks one size, and that can push the next size over its own limit."""
        if self._size(tile_id) >= size or self.tiles[tile_id].get("pinned"):
            return
        if self._muted(tile_id):
            return
        self._resize(t, tile_id, size, why)
        self._limit(t)

    def _free(self, tile_id: str) -> None:
        self._freed.add(tile_id)
        self._penalty.pop(tile_id, None)

    def _signal(self, t: str | None, tile_id: str, **fields: Any) -> bool:
        """A signal on a tile; False when it only paid the penalty of a dismissed sibling."""
        paid = self._penalty.get(tile_id, 0) > 0
        self.emit("signal", t=t, tile=tile_id, **fields, **({"penalty": True} if paid else {}))
        return not paid

    def _siblings(self, a: Event, b: Event) -> bool:
        """Tiles with a shared key word that is not broad, a close meaning or the same source
        document."""
        shared = _keys(a) & _keys(b)
        if shared:
            carriers = {t["id"]: _keys(t) for t in [*self.dismissed, *self.tiles.values()]}
            # Dismissed tiles count, so a dismiss does not make a word rare.
            broad = self.config.settings.broad_key
            if any(sum(k in keys for keys in carriers.values()) <= broad for k in shared):
                return True
        documents = a["group"] in DOCUMENT_GROUPS and b["group"] in DOCUMENT_GROUPS
        if documents and a.get("source") and a.get("source") == b.get("source"):
            return True
        va, vb = self._tile_vectors.get(a["id"]), self._tile_vectors.get(b["id"])
        return va is not None and vb is not None and keeper.cosine(va, vb) >= SIBLING_CLOSE

    def _muted(self, tile_id: str) -> bool:
        """In a muted group: a sibling of a dismissed tile that made it, and not brought back
        since. A pinned or a gathered tile keeps its size."""
        tile = self.tiles[tile_id]
        if tile_id in self._freed or tile.get("pinned") or tile_id == self.focused:
            return False
        anchors = {i for group in self._mutes for i in group}
        return any(self._siblings(d, tile) for d in self.dismissed if d["id"] in anchors)

    def _settle(self, t: str | None, fresh: list[str]) -> None:
        """Tiles that are new, or whose meaning just became known: a near duplicate merges, and
        a tile of a muted group shrinks to a word."""
        for tile_id in fresh:
            if tile_id in self.tiles and tile_id in self._tile_vectors:
                self._merge(t, tile_id)
        self._shrink_muted(t, fresh)

    def _shrink_muted(self, t: str | None, ids: list[str]) -> None:
        for tile_id in ids:
            if tile_id in self.tiles and self._size(tile_id) > WORD and self._muted(tile_id):
                self._resize(t, tile_id, WORD, "muted")

    def _merge(self, t: str | None, new: str) -> None:
        """Two tiles that say nearly the same thing become one. The tile from your preparation
        stays, else the older one; two prepared tiles both stay. The one that stays takes the
        size of the other if it was larger."""
        added = list(self.tiles)
        for old in added:
            if old == new or old not in self.tiles or old not in self._tile_vectors:
                continue
            if keeper.cosine(self._tile_vectors[new], self._tile_vectors[old]) < DUPLICATE_CLOSE:
                continue
            made = [i for i in (old, new) if self.tiles[i]["group"] in MADE_IN_CALL]
            if not made:
                continue
            gone = max(made, key=added.index)
            kept = new if gone == old else old
            if self.tiles[gone].get("pinned") or gone == self.focused:
                continue
            size = self._size(gone)
            self._remove(gone, t, why="duplicate", into=kept)
            self._grow(t, kept, size, "duplicate")
            if gone == new:
                return

    def _limit(self, t: str | None) -> None:
        for level in (LARGE, CARD):
            # The gathered tile is out of the count; a pinned one counts but never shrinks.
            at = [i for i in self.tiles if self._size(i) == level and i != self.focused]
            unpinned = [i for i in at if not self.tiles[i].get("pinned")]
            if len(at) > LIMITS[level] and unpinned:
                oldest = min(unpinned, key=lambda i: self.tiles[i]["since"])
                self._resize(t, oldest, STICKER if level == CARD else CARD, "limit")

    def _signals(self, phrase: Event) -> None:
        """Key words of the tiles in a phrase, matched exactly with no model. Your own phrase
        gives a weak signal at most; others give a weak one, or a strong one in a question."""
        text, me, t = phrase["text"], phrase["speaker"] == "me", phrase["t"]
        strong = not me and text.rstrip().endswith("?")
        found = [
            tile_id
            for tile_id, tile in self.tiles.items()
            if any(
                re.search(rf"(?<!\w){re.escape(k)}(?!\w)", text, re.I)
                for k in tile.get("keys") or []
            )
        ]
        # A strong signal in the last question of the open section makes its tile the subject
        # of the talk now: large, until the next such question or the end of the section.
        if strong and found:
            self._question_over(t, keep=set(found))
        for tile_id in found:
            why = "own" if me else "question" if strong else "others"
            if not self._signal(t, tile_id, phrase=phrase["id"], why=why):
                continue
            if strong:
                self._grow(t, tile_id, LARGE, "last_question")
            else:
                self._grow(t, tile_id, STICKER)

    def _question_over(self, t: str | None, keep: set[str] | None = None) -> None:
        """The tiles of the last question shrink back to cards: a newer question gave a strong
        signal, or, with no `keep`, the section it was asked in is no longer open."""
        for tile_id, section in list(self._questioned.items()):
            if (keep is not None and tile_id in keep) or (
                keep is None and section == self.outline.open
            ):
                continue
            self._questioned.pop(tile_id)
            tile = self.tiles.get(tile_id)
            held = not tile or tile.get("pinned") or tile_id == self.focused
            if not held and self._size(tile_id) == LARGE:
                self._resize(t, tile_id, CARD, "next_question")
        self._limit(t)

    def fade(self, t: str) -> None:
        """A tile with no new signal for 2 minutes shrinks one size, down to a word."""
        for tile_id, tile in self.tiles.items():
            # Phrases of the two streams can arrive a little out of order: a `t` before the
            # last signal is not a day later.
            fades = (
                tile_id != self.focused and not tile.get("pinned") and self._size(tile_id) > WORD
            )
            if fades and FADE_S <= elapsed(tile["last"], t) < 43200:
                self._resize(t, tile_id, self._size(tile_id) - 1, "fade")

    def related(self, tile_id: str) -> list[str]:
        """Tiles that share a key word with this one, or got a signal from the same phrase."""

        def keys(tile: Event) -> set[str]:
            return {k.lower() for k in tile.get("keys") or []}

        mine = keys(self.tiles[tile_id])
        together = {i for ids in self.matched.values() if tile_id in ids for i in ids}
        return [
            i
            for i, tile in self.tiles.items()
            if i != tile_id and (i in together or mine & keys(tile))
        ]

    def words(self) -> dict[str, dict[str, list[str]]]:
        """Where each tile at the size of a word goes: beside the larger tile closest to it,
        2 words by a sticker, 4 by a card, 6 by a large tile. Closeness is the key words two
        tiles share plus the phrases that gave both a signal. The closest word sits next to
        the tile, the next one on the other side; a word with no close tile is not listed."""
        keys = {i: {k.lower() for k in t.get("keys") or []} for i, t in self.tiles.items()}
        together: dict[str, list[int]] = {}
        for phrase, ids in self.matched.items():
            for i in set(ids):
                together.setdefault(i, []).append(phrase)
        words = [i for i in self.tiles if self._size(i) == WORD]
        hosts = [i for i in self.tiles if self._size(i) > WORD]
        pairs = []
        for w in words:
            for h in hosts:
                close = len(keys[w] & keys[h]) + len(
                    set(together.get(w, [])) & set(together.get(h, []))
                )
                if close:
                    rank = (-close, -self._size(h), self.tiles[h]["since"], words.index(w))
                    pairs.append((*rank, h, w))
        placed: dict[str, list[str]] = {}
        taken: set[str] = set()
        for *_, h, w in sorted(pairs):
            beside = placed.setdefault(h, [])
            if w not in taken and len(beside) < 2 * self._size(h):
                beside.append(w)
                taken.add(w)
        return {
            h: {"above": beside[::2][::-1], "below": beside[1::2]} for h, beside in placed.items()
        }

    def focus(self, tile_id: str | None, t: str | None = None) -> None:
        """Your click gathers a tile with its related ones, and counts as a strong signal for
        all of them; None lets go."""
        if tile_id is not None and tile_id not in self.tiles:
            return
        # A muted tile stays a word until you click it.
        related = [i for i in self.related(tile_id) if not self._muted(i)] if tile_id else []
        self.emit("focus", t=t, tile=tile_id, related=related)
        for i in [tile_id, *related] if tile_id else []:
            self.emit("signal", t=t, tile=i, phrase=None, why="click", **self._lookup_of(i))
            self._grow(t, i, CARD)
        if tile_id:
            self._write_details(tile_id)
        self._order_later(tile_id, related)

    def _order_later(self, tile_id: str | None, related: list[str]) -> None:
        if self._ordering:
            self._ordering.cancel()
        self._ordering = None
        if tile_id and self.gate and len(related) > 1:
            self._ordering = asyncio.create_task(self._order(tile_id, related))

    async def _order(self, tile_id: str, related: list[str]) -> None:
        """A stronger model orders the gathered tiles. Past ORDER_WAIT_S the frame keeps the
        first order; tile sizes never wait for it."""
        assert self.gate
        said = [self.phrases[p] for p in sorted(self.phrases)[-keeper.SAID_PHRASES :]]
        material = keeper.order_material(
            self.tiles[tile_id], self._context(), said, [self.tiles[i] for i in related]
        )
        try:
            reply = await asyncio.wait_for(
                self.gate.chat("order", keeper.ORDER_PROMPT, material), ORDER_WAIT_S
            )
        except TimeoutError:
            if not self.ended:
                self.emit("order", tile=tile_id, related=None, late=True)
            return
        parsed = keeper.parse_json(reply) if reply else None
        if parsed and self.focused == tile_id and not self.ended:
            self.emit("order", tile=tile_id, related=keeper.order(parsed, related))

    def _write_details(self, tile_id: str) -> None:
        """Level 2 is written once per tile: gathered again, it shows what was written. A sub
        agent still writing for a tile you let go finishes, and its text is kept."""
        if not self.gate or "details" in self.tiles[tile_id] or tile_id in self._detailing:
            return
        task = asyncio.create_task(self._details_for(tile_id))
        self._detailing[tile_id] = task
        self._details.add(task)
        task.add_done_callback(self._details.discard)

    def _note(self, source: str) -> str:
        """The text of a document of the knowledge base in the meeting's scope."""
        docs = (
            KB(self.config.kb, scope_for(self.config, self.profile, self.pack)).read(source)
            if source
            else []
        )
        return next((d.text for d in docs if d.path == source), "")[: keeper.NOTE_CHARS]

    async def _details_for(self, tile_id: str) -> None:
        assert self.gate
        shown, written = "", False
        try:
            tile = self.tiles[tile_id]
            documents = [
                {"path": self.tiles[i]["source"], "title": self.tiles[i]["title"]}
                for i in [tile_id, *self.related(tile_id)]
                if self.tiles[i].get("source")
            ]
            documents = list({d["path"]: d for d in documents}.values())
            said = [self.phrases[p] for p, ids in sorted(self.matched.items()) if tile_id in ids]
            pieces: list[str] = []

            def more(piece: str) -> None:
                nonlocal shown
                pieces.append(piece)
                text = keeper.explain_so_far("".join(pieces))
                if len(text) > len(shown) and self.on_stream:
                    self.on_stream(
                        {"type": "details_text", "tile": tile_id, "more": text[len(shown) :]}
                    )
                    shown = text

            reply = await self.gate.stream(
                "details",
                keeper.DETAILS_PROMPT.format(read=self.config.read),
                keeper.details_material(tile, self._note(tile.get("source", "")), said, documents),
                more,
            )
            parsed = keeper.parse_json(reply) if reply else None
            found = keeper.details(parsed, documents) if parsed else None
            if found and tile_id in self.tiles and not self.ended:
                self.emit("details", tile=tile_id, **found)
                written = True
        finally:
            # A call that failed or was cancelled takes back the half the page shows.
            if shown and not written and self.on_stream:
                self.on_stream({"type": "details_text", "tile": tile_id, "clear": True})
            if self._detailing.get(tile_id) is asyncio.current_task():
                del self._detailing[tile_id]

    def _fold_coding(self, e: Event) -> None:
        op, tab = e["op"], e["tab"]
        if op == "tab":
            self.coding[tab] = {
                k: e.get(k, "") for k in ("title", "source", "text", "code", "language", "url")
            } | {"versions": 1, "solution": ""}
        elif op == "version":
            self.coding[tab] |= {"text": e["text"], "versions": self.coding[tab]["versions"] + 1}
        elif op == "code":
            self.coding[tab] |= {"code": e["code"], "language": e.get("language", "")}
        elif op == "solution":
            self.coding[tab]["solution"] = e["text"]

    def task(self, t: str | None = None, **fields: Any) -> None:
        """A task read from the bound tab or a screenshot, kept as it came. In an interview it
        goes to a coding tab: the same tab again (marked, unless the extension only read it
        again), a new version of it, or a new tab; a new tab or version is solved. The event
        carries text and code only when they changed since the last task from the same source
        and url; the signals of where you work go every time."""
        last = self._last_task.get((fields["source"], fields.get("url", "")), {})
        changed = {k: v for k, v in fields.items() if k not in last or v != last[k]}
        self.emit("task", t=t, **changed)
        if self.header.get("kind") != "interview":
            return
        text, source = fields.get("text", ""), fields["source"]
        code = (
            {"code": fields["code"], "language": fields.get("language", "")}
            if fields.get("code")
            else {}
        )
        if not text:
            return
        op, tab = coding.place(self.coding, text)
        if op == "same":
            old = self.coding[tab]
            if source != "extension":
                self.emit("coding", t=t, op="same", tab=tab, source=source)
            if code.get("code") and code["code"] != old.get("code"):
                self.emit("coding", t=t, op="code", tab=tab, **code)
            return
        if op == "new":
            self.emit(
                "coding", t=t, op="tab", tab=tab, title=coding.title(fields), source=source,
                text=text, url=fields.get("url", ""), **code,
            )  # fmt: skip
        else:
            old_text = self.coding[tab]["text"]
            self.emit(
                "coding", t=t, op="version", tab=tab, source=source, text=text,
                changes=coding.changes(old_text, text),
            )  # fmt: skip
            if code:
                self.emit("coding", t=t, op="code", tab=tab, **code)
        self._solve(tab)

    def _spoken_task(self, t: str | None, phrase: int) -> None:
        """A coding task heard while nothing was read opens a tab from the phrase; once a tab
        exists, the bound tab or a screenshot is the better source."""
        if self.header.get("kind") == "interview" and not self.coding and phrase in self.phrases:
            self.task(t, source="speech", text=self.phrases[phrase]["text"])

    def _solve(self, tab: str) -> None:
        if not self.gate or self.ended:
            return
        old = self._solving.pop(tab, None)
        if old:
            old.cancel()
        task = asyncio.create_task(self._solve_tab(tab))
        self._solving[tab] = task
        self._details.add(task)
        task.add_done_callback(self._details.discard)

    async def _solve_tab(self, tab: str) -> None:
        """The approach, the code and its complexity, streamed to the page as they are written;
        a newer version of the task cancels this one."""
        assert self.gate
        version = self.coding[tab]["versions"]
        shown = written = False

        def more(piece: str) -> None:
            nonlocal shown
            if self.on_stream:
                self.on_stream(
                    {"type": "coding_text", "tab": tab, "version": version, "more": piece}
                )
                shown = True

        try:
            reply = await self.gate.stream(
                "answer",
                coding.SOLVE_PROMPT.format(read=self.config.read),
                coding.material(self.coding[tab]),
                more,
            )
            if self.ended or self.coding[tab]["versions"] != version:
                return
            if reply:
                self.emit("coding", op="solution", tab=tab, version=version, text=reply)
                written = True
            else:
                self.emit("coding", op="unsolved", tab=tab, version=version)
        finally:
            if shown and not written and self.on_stream:
                self.on_stream({"type": "coding_text", "tab": tab, "clear": True})
            if self._solving.get(tab) is asyncio.current_task():
                del self._solving[tab]

    def _remove(self, tile_id: str, t: str | None, **why: Any) -> None:
        """A removed tile takes its details call with it: nobody is left to read the answer."""
        task = self._detailing.pop(tile_id, None)
        if task:
            task.cancel()
            self._details.discard(task)
        self.emit("tile", t=t, op="remove", id=tile_id, **why)

    def diagram_failed(self, tile_id: str, error: str, t: str | None = None) -> None:
        """The page could not draw a tile's diagram: it shows the text only, with no retry; the
        event lets the debug panel and the report count it, once per diagram."""
        diagram = self.tiles.get(tile_id, {}).get("diagram")
        if diagram and self.tiles[tile_id].get("diagram_failed") != diagram:
            self.emit("diagram_failed", t=t, tile=tile_id, error=error)

    def pin(self, tile_id: str, t: str | None = None) -> None:
        """A pinned tile keeps its size for the whole call; pinning it again lets it go."""
        if tile_id in self.tiles:
            on = not self.tiles[tile_id].get("pinned")
            self.emit("pin", t=t, tile=tile_id, on=on, **self._lookup_of(tile_id))

    def swap_notes(self, old: str, tiles: list[dict[str, Any]], t: str | None = None) -> None:
        """The tiles from the notes and the agenda of the pack `old` go, even a pinned or a
        gathered one: they belong to another type of interview. `tiles` come in their place."""
        mine = (f"notes/{old}/", f"packs/{old}/")
        for tile_id, tile in list(self.tiles.items()):
            if tile["group"] in ("prep", "agenda") and tile.get("source", "").startswith(mine):
                if self.focused == tile_id:
                    self.focus(None, t)
                self._remove(tile_id, t, why="pack")
        for tile in tiles:
            self.emit("tile", t=t, op="add", **tile)

    def dismiss(self, tile_id: str, t: str | None = None) -> None:
        """A tile from a wrong mark goes away, and the log keeps it as not useful. Its siblings
        need one more signal to grow; the second dismiss in a group mutes the group, and its
        tiles shrink to words."""
        tile = self.tiles.get(tile_id)
        if not tile:
            return
        if self.focused == tile_id:
            self.focus(None, t)
        siblings = [i for i, o in self.tiles.items() if i != tile_id and self._siblings(tile, o)]
        group = [d["id"] for d in self.dismissed if self._siblings(d, tile)]
        mute = [*group, tile_id] if len(group) + 1 >= MUTE_AFTER else []
        self.emit(
            "dismiss",
            t=t,
            tile=tile_id,
            title=tile["title"],
            useful=False,
            siblings=siblings,
            **({"mute": mute} if mute else {}),
            **self._lookup_of(tile_id),
        )
        self._remove(tile_id, t)
        if mute:
            self._shrink_muted(t, list(self.tiles))

    def _undo_dismiss(self, t: str | None) -> None:
        """One undo, for the last dismiss: the tile comes back as it was, and the penalty and
        the mute that dismiss gave are taken back."""
        if not self._can_undo:
            return
        tile = self.dismissed[-1]
        self.emit("action", t=t, name="undo_dismiss", tile=tile["id"])
        fields = {k: v for k, v in tile.items() if k not in ("last", "since")}
        self.emit("tile", t=t, op="add", **fields | {"why": "undo"})

    def divide(self, tile_id: str, t: str | None = None) -> None:
        """A tile with points becomes one tile of the same kind per point, in its place."""
        tile = self.tiles.get(tile_id)
        if not tile or not tile.get("points"):
            return
        self.emit("divide", t=t, tile=tile_id)
        after = tile_id
        for n, point in enumerate(tile["points"], 1):
            part = f"{tile_id}.{n}"
            self.emit(
                "tile",
                t=t,
                op="add",
                id=part,
                group=tile["group"],
                title=point,
                line="",
                points=[],
                keys=[point],
                size=tile["size"],
                source=tile.get("source", ""),
                after=after,
            )
            after = part
        if self.focused == tile_id:
            self.focus(None, t)
        self._remove(tile_id, t)

    def _open(self, t: str | None, start: int, **fields: Any) -> None:
        fields |= {"op": "new", "id": self.outline.next_id(), "from": start}
        self.emit("outline", t=t, **fields)

    async def heard(
        self,
        t: str,
        stream: str,
        voice: str,
        suggest: str | None,
        text: str,
        lang: str,
        lag_ms: int | None = None,
    ) -> None:
        """A phrase from the speech service. A voice is a group of this meeting only; its name
        is the label you gave it, else a suggestion from an earlier meeting, else Person N.
        `lag_ms` is the time from the end of the phrase in the sound to its arrival."""
        if self.paused or not text.strip():
            return
        if stream != "me":
            for alert in self.names.mentions(text, t):
                self.emit("alert", t=alert.t, name=alert.name, text=alert.text)
        lag = {} if lag_ms is None else {"lag_ms": lag_ms}
        speaker = self._speaker(stream, voice, suggest)
        await self.phrase(t, **speaker, lang=lang, text=text.strip(), **lag)

    def _speaker(self, stream: str, voice: str, suggest: str | None) -> dict[str, Any]:
        if stream == "me":
            return {"speaker": "me", "name": "You"}
        if voice in self.voices:
            name = self.voices[voice]
        elif suggest:
            name = f"{suggest}?"
        else:
            name = f"Person {voice.lstrip('v')}"
        return {"speaker": "others", "name": name, "voice": voice, "suggest": suggest}

    def kept(self, start: str, end: str, phrases: list[dict[str, Any]]) -> None:
        """Text of sound that was kept while no speech service could take it: in a section of
        its own, at the times it was said, with no name alert, as it comes late. The talk goes
        on in the section that was open."""
        phrases = [p for p in phrases if str(p.get("text", "")).strip()]
        if not phrases or self.ended:
            return
        if not self.outline.current:
            self._open(start, max(self.phrases, default=0) + 1, title="Opening")
        back = self.outline.current
        self._open(
            start, max(self.phrases, default=0) + 1, title=f"Kept sound, {start[:5]}–{end[:5]}"
        )
        for p in phrases:
            speaker = self._speaker(str(p.get("stream")), str(p.get("voice", "")), p.get("suggest"))
            first = max(self.phrases, default=0) + 1
            self.emit(
                "phrase",
                t=p["t"],
                id=first,
                **speaker,
                lang=p.get("lang", "en"),
                text=p["text"].strip(),
                kept=True,
            )
        if back:
            after: dict[str, Any] = {"from": max(self.phrases) + 1}
            self.emit("outline", op="back", id=back.id, **after)

    async def phrase(self, t: str, **fields: Any) -> None:
        if not self.outline.current:
            self._open(t, 0, title="Opening")
        previous = self.phrases.get(max(self.phrases, default=0))
        self.fade(t)
        event = self.emit("phrase", t=t, id=max(self.phrases, default=0) + 1, **fields)
        self._signals(event)
        await self._translate_beside(event)
        self._pending.append(event["id"])
        flagged = keeper.flag(previous, event)
        if self.gate:
            if self.realtime:
                # An embedding takes a round trip: the phrases must not wait for it.
                task = asyncio.create_task(self._embedded_later(event, not flagged))
                self._shifts.add(task)
                task.add_done_callback(self._shifts.discard)
            else:
                shifted = await self._embedded(event, not flagged)
                flagged = flagged or shifted
        if flagged:
            self._raise(t, event["id"], flagged)
        if not self.gate:
            return
        due = not self._last_keeper or elapsed(self._last_keeper, t) >= KEEPER_EVERY_S
        if not self.realtime:
            if flagged or due:
                await self._keep(t)
        elif not self._keeper_task or self._keeper_task.done():
            wait = 0.0 if flagged or due else KEEPER_EVERY_S - elapsed(self._last_keeper, t)
            self._keeper_task = asyncio.create_task(self._keep_later(wait))

    async def _translate_beside(self, event: Event) -> None:
        """Others' speech in a language you do not read gets a translation for the subtitle
        strip. In a live call it runs beside the outline and tiles and never holds them."""
        if not self.gate:
            return
        read = self.config.read
        if not self._warmed:
            self._warmed = True
            languages = self.config.speech.languages if self.config.speech else ("en", "ru")
            sources = [lang for lang in languages if lang != read]
            if self.realtime:
                self._warming = asyncio.create_task(self.gate.warm(sources, read))
            else:
                await self.gate.warm(sources, read)
        if event.get("speaker") != "others" or event.get("lang", "en") == read:
            return
        if not self.realtime:
            await self._translate(event)
            return
        task = asyncio.create_task(self._translate(event))
        self._translations.add(task)
        task.add_done_callback(self._translations.discard)

    async def _translate(self, event: Event) -> None:
        """Past translation_wait_s the phrase keeps no translation: a late one is dropped."""
        assert self.gate
        start = time.monotonic()
        wait = self.config.settings.translation_wait_s
        try:
            text = await asyncio.wait_for(
                self.gate.translate(event["text"], event.get("lang", "en"), self.config.read),
                wait,
            )
        except TimeoutError:
            if not self.ended:
                self.emit("translation", phrase=event["id"], late=True, ms=int(wait * 1000))
            return
        if text and not self.ended:
            ms = int((time.monotonic() - start) * 1000)
            self.emit(
                "translation",
                phrase=event["id"],
                name=event.get("name", ""),
                lang=self.config.read,
                text=text,
                ms=ms,
            )

    def _raise(self, t: str | None, phrase: int, reason: str) -> None:
        self.emit("flag", t=t, phrase=phrase, reason=reason)
        self._flag = self._flag or (phrase, reason)

    async def _embedded(self, event: Event, shift: bool) -> str | None:
        """The embedding of a phrase gives signals to the tiles close to it and, with `shift`,
        the topic-shift flag; the query around it searches the index, even when the meeting's
        profile has no embedding model."""
        assert self.gate
        store = self._open_store()
        # The shift compares bare phrases: the same titles in front of each would hide it.
        texts, whys = [event["text"]], ["phrase"]
        context = self._context()
        if context and (self.tiles or store):
            texts.append(f"{context} {event['text']}")
            whys.append("context")
        query = self._query(event["id"]) if store else ""
        # A search comes on a change of topic, and otherwise at most once in `search_every_s`;
        # a boundary the flags found already counts as a change of topic.
        due = bool(store) and (not shift or self._search_due(event["t"]))
        index = query_provider(self.config, store.model) if store else None
        # One request for the texts of a phrase; the query joins it when the index's provider
        # is the one the profile embeds with, so its vector has the index's model.
        joined = due and query not in texts and index is not None and index == self.gate.embedder
        if joined:
            texts.append(query)
            whys.append("query")
        found = await self.gate.embed_with_model(texts, "+".join(whys))
        shifted = None
        searched: list[float] | None = None
        if found is not None:
            vectors, provider = found
            self._model = provider.embed_model
            recent = [v for i, v in sorted(self._vectors.items()) if i < event["id"]]
            self._vectors[event["id"]] = vectors[0]
            shifted = "shift" if shift and keeper.shift(recent, vectors[0]) else None
            await self._close_tiles(
                event,
                vectors[whys.index("context")] if "context" in whys else vectors[0],
                self._model,
            )
            if store and provider.embed_model == store.model and query in texts:
                searched = vectors[texts.index(query)]
        if store and (due or shifted):
            if searched is None:
                searched = await self._store_vector(event["t"], query, "query")
            if searched is not None:
                self._lookup(event["t"], event["id"], query, searched)
        return shifted

    def _search_due(self, t: str) -> bool:
        return not self._last_search or (
            # A longer step back may be a call resumed the next day: a search is due then.
            self.config.settings.search_every_s
            <= elapsed(self._last_search, t)
            < 86400 - OUT_OF_ORDER_S
        )

    def _query(self, last: int) -> str:
        """A search never takes one raw phrase: the section titles, then the last phrases."""
        ids = range(last - QUERY_PHRASES + 1, last + 1)
        said = [self.phrases[i]["text"] for i in ids if i in self.phrases]
        return " ".join(x for x in (self._context(), *said) if x)

    def _context(self) -> str:
        """The titles of the root section and of the open section: no agent remembers the call,
        the outline does. A title the keeper has not given yet says nothing and is left out."""
        section = self.outline.current
        if not section:
            return ""
        chain = [section]
        while chain[-1].parent is not None:
            chain.append(self.outline.sections[chain[-1].parent])
        ends = [chain[-1], section] if len(chain) > 1 else [section]
        return " ".join(s.title for s in ends if not s.untitled)

    def _tied(self, before: int) -> set[str]:
        """Tiles tied to the open section: an earlier phrase of it gave them a signal."""
        section = self.outline.current
        phrases = section.phrases if section else []
        return {i for p in phrases if p < before for i in self.matched.get(p, [])}

    def _open_store(self) -> KB | None:
        """The index in the meeting's scope, opened once if it was built and again when the pack
        changes; a call never builds it."""
        scope = scope_for(self.config, self.profile, self.pack)
        if self._store_opened and (self.store is None or self.store.scope == scope):
            return self.store
        if self.store:
            self.store.close()
        self._store_opened = True
        found = KB(self.config.kb, scope)
        self.store = found if found.indexed else None
        return self.store

    async def _store_vector(self, t: str | None, query: str, why: str) -> list[float] | None:
        """The query embedded with the index's own model, whatever the meeting's profile: a
        vector of another model compares with nothing. That model is a local one of the private
        profile, so the query stays in your network. When it cannot be had, the reason is logged
        and shown once."""
        assert self.gate and self.store
        model = self.store.model
        provider = query_provider(self.config, model)
        found = (
            await self.gate.embed_by(provider, [query], why) if provider else _no_model(self, model)
        )
        if isinstance(found, str):
            if not self._store_off and not self.ended:
                self.emit("store_off", t=t, model=model, reason=found)
            return None
        return found[0]

    def _lookup(self, t: str | None, phrase: int, query: str, vector: list[float]) -> None:
        """The best search hit close to the query becomes a sticker, unless a tile shows its
        file already. Scope first: the profile and the pack of the meeting. Above the limit the
        oldest such tile goes. Each search is logged with its results and the tile it made.
        `vector` is the query embedded with the index's model."""
        store = self._open_store()
        if self.ended or not store:
            return
        shown = {tile.get("source") for tile in self.tiles.values()}
        hits = store.search(query, vector, limit=STORE_HITS)
        # A file you dismissed, or merged into another tile, stays away for the rest of the call;
        # the next hit may come.
        gone = {d.get("source") for d in [*self.dismissed, *self.merged] if d.get("source")}
        hit = next((h for h in hits if h.close >= keeper.CLOSE_ABOVE and h.path not in gone), None)
        tile_id = f"store-{self._store_count + 1}" if hit and hit.path not in shown else None
        lookup = f"lookup-{self._lookup_count + 1}"
        self.emit(
            "lookup",
            t=t,
            id=lookup,
            phrase=phrase,
            query=query,
            results=[{"path": h.path, "line": h.line, "close": round(h.close, 3)} for h in hits],
            tile=tile_id,
        )
        if hit is None or tile_id is None:
            return
        self.emit(
            "tile",
            t=t,
            op="add",
            id=tile_id,
            group="store",
            title=_store_title(hit),
            line=hit.snippet,
            points=[],
            keys=[],
            size="sticker",
            source=hit.path,
            at=hit.line,
            phrase=phrase,
            lookup=lookup,
        )
        # The tile is compared with phrases: with another model than the index's, it is
        # embedded with the phrases' model, as a new tile.
        if store.model == self._model:
            self._tile_vectors[tile_id] = _vector(store, hit.path) or vector
        self.emit(
            "signal", t=t, tile=tile_id, phrase=phrase, why="store", close=round(hit.close, 3)
        )
        found = [i for i, tile in self.tiles.items() if tile["group"] == "store"]
        loose = [i for i in found if i != self.focused and not self.tiles[i].get("pinned")]
        if len(found) > STORE_TILES and loose:
            self._remove(min(loose, key=lambda i: self.tiles[i]["since"]), t, why="store")
        self._settle(t, [tile_id])

    def _lookup_of(self, tile_id: str) -> dict[str, str]:
        """What you did to a tile a search made names the search, for the lookup log."""
        lookup = self.tiles.get(tile_id, {}).get("lookup")
        return {"lookup": lookup} if lookup else {}

    async def _close_tiles(self, event: Event, vector: list[float], model: str) -> None:
        """A phrase close to a tile is a weak signal. With a key word of the tile in the same
        phrase of someone else, it grows the tile to a card; your own phrase still gives one
        weak signal at most."""
        assert self.gate
        store = self._open_store()
        fresh: list[str] = []
        for tile_id in [i for i in self.tiles if i not in self._tile_vectors]:
            fresh.append(tile_id)
            tile = self.tiles[tile_id]
            # A note is embedded when it is indexed, never in the call.
            stored = (
                _vector(store, tile["source"])
                if store and store.model == model and tile.get("group") == "prep"
                else None
            )
            if stored:
                self._tile_vectors[tile_id] = stored
                continue
            parts = [tile["title"], tile.get("line"), *(tile.get("points") or []), *tile["keys"]]
            found = await self.gate.embed(" ".join(x for x in parts if x), "tile")
            if found is None:
                return
            self._tile_vectors[tile_id] = found
        if self.ended:
            return
        self._settle(event["t"], fresh)
        me = event["speaker"] == "me"
        tied = self._tied(event["id"])
        for tile_id, tile_vector in list(self._tile_vectors.items()):
            close = keeper.cosine(tile_vector, vector)
            boost = keeper.OPEN_SECTION_BOOST if tile_id in tied else 1.0
            if tile_id not in self.tiles or close * boost < keeper.CLOSE_ABOVE:
                continue
            keyed = (event["id"], tile_id) in self._keyed
            if me and keyed:
                continue
            fields = {"boost": boost} if tile_id in tied else {}
            counts = self._signal(
                event["t"],
                tile_id,
                phrase=event["id"],
                why="embedding",
                close=round(close, 3),
                **fields,
            )
            if counts:
                self._grow(event["t"], tile_id, CARD if keyed and not me else STICKER)

    async def _embedded_later(self, event: Event, shift: bool) -> None:
        # One at a time, in phrase order: each phrase is compared with the ones before it.
        async with self._shift_lock:
            shifted = await self._embedded(event, shift)
        if shifted and not self.ended:
            self._raise(None, event["id"], "shift")
            if self._pending and (not self._keeper_task or self._keeper_task.done()):
                self._keeper_task = asyncio.create_task(self._keep_later(0))

    async def _keep_later(self, wait: float) -> None:
        await asyncio.sleep(wait)
        while self._pending and not self.ended:
            await self._keep(None)
            if self._pending:
                await asyncio.sleep(KEEPER_EVERY_S)

    async def _keep(self, t: str | None) -> None:
        assert self.gate
        batch, self._pending = self._pending, []
        flagged, self._flag = self._flag, None
        if not batch:
            return
        shown = [self.phrases[i] for i in sorted(self.phrases) if i <= batch[-1]][-KEEPER_PHRASES:]
        new = set(batch) & {p["id"] for p in shown}
        opened = self.outline.open
        self._last_keeper = self.phrases[batch[-1]]["t"]
        reply = await self.gate.chat(
            "keeper",
            keeper.KEEPER_PROMPT,
            keeper.keeper_material(
                self.outline,
                shown,
                new,
                flagged[1] if flagged else None,
                [t["title"] for t in self.tiles.values()],
                self.skills,
            ),
        )
        parsed = keeper.parse_json(reply) if reply else None
        if not parsed or self.ended:
            return
        # `New section` and `Undo section` win over a reply that was asked for before them.
        if self.outline.open == opened:
            held = batch[0] <= self._hold_until
            start = flagged[0] if flagged and flagged[0] in batch else batch[0]
            for fields in keeper.decide(self.outline, parsed, batch, start, held):
                self.emit("outline", t=t, **fields)
            self._question_over(t)
            self._compact_closed()
        batch_phrases = {i: self.phrases[i] for i in batch}
        # The pack in use when the reply came: a type changed during the call applies at once.
        found = keeper.marks(parsed, batch_phrases, {s["name"] for s in self.skills})
        asked: set[int] = set()
        for fields in found:
            if not any(
                m["phrase"] == fields["phrase"] and m["mark"] == fields["mark"] for m in self.marks
            ):
                self.emit("mark", t=t, **fields)
                if fields["mark"] == "coding":
                    self._spoken_task(t, fields["phrase"])
                if fields["mark"] == "question_to_me":
                    asked.add(fields["phrase"])
                    for tile_id in self.matched.get(fields["phrase"], []):
                        self._grow(t, tile_id, LARGE)
        talk = keeper.talk_tiles(parsed, batch_phrases, found)
        for fields in talk:
            self._talk_tile(t, fields)
        for fields in talk:
            if fields["phrase"] in asked:
                await self._question_lookup(t, fields["phrase"], fields["title"])

    async def _question_lookup(self, t: str | None, phrase: int, title: str) -> None:
        """A question the keeper marked is searched by its title, not by the talk around it."""
        if not self._open_store():
            return
        vector = await self._store_vector(t, title, "question")
        if vector is not None:
            self._lookup(t, phrase, title, vector)

    def _talk_tile(self, t: str | None, fields: dict[str, Any]) -> None:
        """A subject from the talk that no tile covers: same title or a shared key word. A
        subject you dismissed, or merged into another tile, counts as covered for the rest of
        the call."""
        keys = {k.lower() for k in fields["keys"]}
        for tile in [*self.tiles.values(), *self.dismissed, *self.merged]:
            theirs = {k.lower() for k in tile.get("keys") or []}
            if tile["title"].lower() == fields["title"].lower() or keys & theirs:
                return
        tile_id = f"talk-{self._talk_count + 1}"
        self.emit(
            "tile",
            t=t,
            op="add",
            id=tile_id,
            group="talk",
            title=fields["title"],
            line="",
            points=[],
            keys=fields["keys"],
            size="sticker",
            source="",
            phrase=fields["phrase"],
        )
        self.emit("signal", t=t, tile=tile_id, phrase=fields["phrase"], why="talk")
        self._grow(t, tile_id, SIZES.index(fields["size"]))
        self._settle(t, [tile_id])

    def _compact_closed(self, include_open: bool = False) -> None:
        if not self.gate:
            return
        for section in self.outline.sections.values():
            waiting = (
                len(section.phrases) > section.compacted and section.id not in self._compacting
            )
            if waiting and (include_open or section.id != self.outline.open):
                self._compacting.add(section.id)
                task = asyncio.create_task(self._compact(section.id))
                self._compacts.add(task)
                task.add_done_callback(self._compacts.discard)

    async def _compact(self, section_id: int) -> None:
        """A closed section is frozen, so its compact form is written once. A section the talk
        came back to gets a second part for the new phrases only; the first is never rewritten."""
        assert self.gate
        try:
            section = self.outline.sections[section_id]
            ids = section.phrases[section.compacted :]
            phrases = {i: self.phrases[i] for i in ids}
            reply = await self.gate.chat(
                "compact", keeper.COMPACT_PROMPT, keeper.compact_material(list(phrases.values()))
            )
            parsed = keeper.parse_json(reply) if reply else None
            if parsed and section_id in self.outline.sections:
                lines, facts = keeper.compact(parsed, phrases)
                upto = section.compacted + len(ids)
                self.emit("compact", section=section_id, upto=upto, lines=lines, facts=facts)
        finally:
            self._compacting.discard(section_id)

    async def _name_from_talk(self, t: str | None) -> None:
        """A call you did not name gets a title when it ends: the first tile you clicked, else one
        from its talk; no title is asked of you. A title you typed is never replaced."""
        if not self.header.get("untitled"):
            return
        if self.first_picked:
            self.emit("title", t=t, title=" ".join(self.first_picked.replace("#", " ").split()))
            return
        compacts = [
            {"title": s.title, "lines": s.lines, "facts": [f["text"] for f in s.facts]}
            for s in self.outline.sections.values()
            if s.opened and (s.lines or s.facts)
        ]
        if not self.gate or not compacts:
            return
        reply = await self.gate.chat(
            "summary",
            keeper.TITLE_PROMPT.format(words=keeper.TITLE_FROM_TALK_WORDS),
            json.dumps(compacts, ensure_ascii=False),
        )
        words = (reply or "").replace("#", " ").strip().strip("\"'«».").split()
        if words:
            self.emit("title", t=t, title=" ".join(words[: keeper.TITLE_FROM_TALK_WORDS]))

    def action(self, name: str, t: str | None = None) -> None:
        last = max(self.phrases, default=0)
        if name == "pause":
            self.emit("action", t=t, name="pause", on=not self.paused)
        elif name == "new_section":
            self.emit("action", t=t, name=name, phrase=last + 1)
            self._open(t, last + 1, title="New section", forced=True, untitled=True)
            self._question_over(t)
            self._compact_closed()
        elif name == "undo_section":
            current, previous = self.outline.current, self.outline.previous()
            if current and previous:
                self.emit("action", t=t, name=name, section=current.id, title=current.title)
                self.emit("outline", t=t, op="merge", id=current.id, into=previous.id)
                self._question_over(t)
        elif name == "undo_dismiss":
            self._undo_dismiss(t)

    async def finish(self, t: str | None = None) -> None:
        if self.ended:
            return
        if self._shifts:
            await asyncio.gather(*self._shifts)
        if self._keeper_task and not self._keeper_task.done():
            await self._keeper_task
        if self.gate and self._pending:
            await self._keep(t)
        if self._ordering:
            await asyncio.gather(self._ordering, return_exceptions=True)
        if self._translations:
            await asyncio.gather(*self._translations)
        # A tile removed while this waits cancels its call: that one is skipped, an error is not.
        for result in await asyncio.gather(*self._details, return_exceptions=True):
            if isinstance(result, Exception):
                raise result
        self._compact_closed(include_open=True)
        while self._compacts:
            await asyncio.gather(*self._compacts)
        await self._name_from_talk(t)
        if self.store:
            self.store.close()
            self.store = None
        self.emit("load", t=t, **self._load())
        self.emit("end", t=t)

    def _load(self) -> dict[str, Any]:
        """How much embedding and searching the call took, per phrase and per minute of talk."""
        said = [self.phrases[i]["t"] for i in sorted(self.phrases)]
        minutes = elapsed(said[0], said[-1]) / 60 if len(said) > 1 else 0.0
        done = [e for e in self._embeds if "error" not in e]
        why: dict[str, int] = {}
        for e in done:
            why[e.get("why", "")] = why.get(e.get("why", ""), 0) + 1

        def rate(n: int, per: float) -> float:
            return round(n / per, 2) if per else 0.0

        return {
            "phrases": len(said),
            "minutes": round(minutes, 2),
            "embeds": len(done),
            "embed_texts": sum(int(e.get("texts", 1)) for e in done),
            "embed_errors": len(self._embeds) - len(done),
            "embed_ms": sum(int(e.get("ms", 0)) for e in self._embeds),
            "embed_chars": sum(int(e["chars"]) for e in self._embeds),
            "embeds_by_why": why,
            "searches": self._lookup_count,
            "per_phrase": {
                "embeds": rate(len(done), len(said)),
                "searches": rate(self._lookup_count, len(said)),
            },
            "per_minute": {
                "embeds": rate(len(done), minutes),
                "searches": rate(self._lookup_count, minutes),
            },
        }


def _no_model(meeting: Meeting, model: str) -> str:
    """Why the index's model has no provider."""
    configured = embedding_provider(meeting.config)
    now = configured.embed_model if configured else ""
    if not model:
        return "the index was built without embeddings" + (
            f": run `sufler index` to embed it with {now}"
            if now
            else "; give a provider of the private profile an embed_model and run `sufler index`"
        )
    if not now:
        return (
            f"the index was embedded with {model}, and no provider of the private profile has "
            "an embedding model"
        )
    return (
        f"the index was embedded with {model}, the private profile embeds with {now}: "
        "run `sufler index`"
    )


def _vector(store: KB, path: str) -> list[float] | None:
    """A file's vector from the index, so a tile made of it is not embedded in a call."""
    return next((d.vector for d in store.read(path) if d.path == path), None)


def _store_title(hit: Hit) -> str:
    """The deepest heading of the part, or the file's title for a part above every heading."""
    return hit.heading.rpartition(" > ")[2] or hit.title


def _keys(tile: Event) -> set[str]:
    return {k.lower() for k in tile.get("keys") or []}

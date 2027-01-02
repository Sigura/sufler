"""Live translation: the subtitle strip for the others' speech in a language you do not read, and
each card's line in the language they speak, to say aloud."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from .config import SpeechConfig
from .events import Event, ms_since, spawn

if TYPE_CHECKING:
    from .meeting import Meeting


class Subtitles:
    def __init__(self, meeting: Meeting) -> None:
        self.meeting = meeting
        self.tasks: set[asyncio.Task[None]] = set()  # the translations, for the meeting's end
        self.call_lang = ""  # the language the others speak
        self._other_lang = ""  # another language, heard in the last phrase only
        self._saying: set[tuple[str, str]] = set()
        self._warming: asyncio.Task[None] | None = None
        self._warmed = False

    def heard(self, event: Event) -> None:
        """A phrase of the others, as it is logged."""
        lang = event.get("lang", "en")
        # One phrase in another language may be a misheard one or a quote: the call's
        # language changes on the second phrase in a row, or on the first of the call.
        self._other_lang = lang if lang != self.call_lang and lang != self._other_lang else ""
        if lang != self.call_lang and (not self.call_lang or not self._other_lang):
            self.call_lang = lang
            for tile_id in list(self.meeting.tiles):
                self.say_card(tile_id)

    def say_card(self, tile_id: str) -> None:
        """While the others speak a language you do not read, a card's line gets its wording in
        their language, to say aloud. The card is shown without waiting for it."""
        m = self.meeting
        lang, tile = self.call_lang, m.tiles.get(tile_id)
        if not tile or not tile.get("line") or not m.gate or m.ended:
            return
        # A decision or a task from an earlier call has "who, when" as its line.
        if tile["group"] in ("last", "tasks"):
            return
        if lang in ("", m.config.read) or tile.get("call_lang") == lang:
            return
        if (tile_id, lang) in self._saying:
            return
        self._saying.add((tile_id, lang))
        spawn(self._card_line(tile_id, tile["line"], lang), self.tasks)

    async def _card_line(self, tile_id: str, line: str, lang: str) -> None:
        m = self.meeting
        assert m.gate
        start = time.monotonic()
        try:
            text = await m.gate.translate(line, m.config.read, lang)
        finally:
            self._saying.discard((tile_id, lang))
        if lang != self.call_lang:
            # The others changed language meanwhile: the card gets the current one instead.
            self.say_card(tile_id)
        elif text and tile_id in m.tiles and not m.ended:
            ms = ms_since(start)
            m.emit("card_line", tile=tile_id, lang=lang, text=text, ms=ms)

    async def beside(self, event: Event) -> None:
        """Others' speech in a language you do not read gets a translation for the subtitle
        strip. In a live call it runs beside the outline and tiles and never holds them."""
        m = self.meeting
        if not m.gate:
            return
        read = m.config.read
        if event.get("speaker") != "others" or event.get("lang", "en") == read:
            return
        # Loaded at the first phrase that needs it: a call all in your language loads no
        # model. That phrase may come late; the next ones find the model ready.
        if not self._warmed:
            self._warmed = True
            languages = (m.config.speech or SpeechConfig("")).languages
            sources = [lang for lang in languages if lang != read]
            if m.realtime:
                self._warming = asyncio.create_task(m.gate.warm(sources, read))
            else:
                await m.gate.warm(sources, read)
        if not m.realtime:
            await self._translate(event)
            return
        spawn(self._translate(event), self.tasks)

    def stop_warming(self) -> None:
        """At the call's end: no model of another source language loads after it."""
        if self._warming:
            self._warming.cancel()

    async def _translate(self, event: Event) -> None:
        """Past translation_wait_s the phrase keeps no translation: a late one is dropped."""
        m = self.meeting
        assert m.gate
        start = time.monotonic()
        wait = m.config.settings.translation_wait_s
        try:
            text = await asyncio.wait_for(
                m.gate.translate(event["text"], event.get("lang", "en"), m.config.read, wait),
                wait,
            )
        except TimeoutError:
            if not m.ended:
                m.emit("translation", phrase=event["id"], late=True, ms=int(wait * 1000))
            return
        if text and not m.ended:
            ms = ms_since(start)
            m.emit(
                "translation",
                phrase=event["id"],
                name=event.get("name", ""),
                lang=m.config.read,
                text=text,
                ms=ms,
            )

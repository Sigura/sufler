"""The hub process: serves the page and its WebSocket, and runs the meeting from sound."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from http import HTTPStatus
from importlib import resources
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, broadcast, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from . import brief, interview, report, tasks, translate, writer
from .board import PACK_GROUPS, near_words
from .config import (
    CONFIG_PATH,
    SETTINGS_NAME,
    Config,
    Machine,
    machine_for,
)
from .events import Event, EventLog, clock, read_log, spawn
from .kb import index as kb_index
from .kb import write_whole
from .meeting import Meeting
from .provider import Chat, Embed, Gate, See
from .sound import KEEP, LAPTOP_CPU, LAPTOP_GPU, OFF, Kept, Sound, kept_bytes, parec, started
from .wire import ProviderError, chat_once, embed_batch, read_image

TICK_S = 0.5
# The page and its modules: web/*.ts built by `npm run build`, and mermaid.js copied from its
# package, so the page never loads it from the web.
WEB = resources.files("sufler").joinpath("web")
VIEW_EVENTS = {"phrase", "outline", "compact"}
WORD_EVENTS = {"tile", "signal"}
# The log events the page shows (its receive() in web/page.ts), live and in a replay. The rest
# stays in the log: a task event alone carries up to 50k characters of page text, and the
# transcript is shown only after the meeting.
FOR_PAGE = {
    "tile", "focus", "order", "translation", "details", "card_line", "divide", "pin",
    "dismiss", "action", "voice", "alert", "store_off", "task_unread", "mark", "coding",
}  # fmt: skip
# A call's sound on these options needs the laptop's own speech service: up, or loading.
OWN_SPEECH = {LAPTOP_GPU, LAPTOP_CPU, KEEP, OFF}
# A wrong microphone or output device is costly to notice late.
NO_SPEECH_S = 20
LATE_MS = 5000  # ui-03: text this late turns the top bar red
DEBUG_S = 1.0


def state_dir() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) if runtime else Path(tempfile.gettempdir()) / f"sufler-{os.getuid()}"
    path = base / "sufler" if runtime else base
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "sufler"


class Hub:
    def __init__(
        self,
        config: Config,
        allow_hosts: tuple[str, ...] = (),
        state: Path | None = None,
        chat: Chat = chat_once,
        embed: Embed = embed_batch,
        see: See = read_image,
    ):
        self.chat = chat
        self.embed = embed
        self.see = see
        self.config = config
        self.hosts = {"127.0.0.1", "localhost", *allow_hosts}
        self.state = state or state_dir()
        self.private_log = self.state / "private.jsonl"
        self.pointer = self.state / "current"
        self.meeting: Meeting | None = None
        self.views_due: set[str] = set()  # the views a call_soon will send
        self.views_sent: dict[str, str] = {}  # each view as last sent, not sent again unchanged
        # From a stop until the call's files are written, nothing else touches the call.
        self.stopping = False
        self.gate: Gate | None = None
        self.pages: set[ServerConnection] = set()
        self.done: dict[str, Any] | None = None
        self.last_heard = 0.0
        self.no_speech = False
        self.late = False
        self.sound: Sound | None = None
        self.recorder = parec
        self.machine: Callable[[], Machine] = lambda: machine_for(config)
        self.sound_trouble = ""
        self.speech_option = ""
        # When the start form or a call last needed the laptop's own speech service.
        self.form_at = self.own_speech_at = -math.inf
        self.kept_sounds: set[Sound] = set()  # the sound of the calls in `waiting`
        self.speech_nudge = threading.Event()  # tells `sufler serve` to look at the need now
        # Sound no service could take waits here, encrypted, outside the synced folder.
        self.kept_root = data_dir() / "kept"
        self.kept_key = CONFIG_PATH.parent / "kept.key"
        # Stopped calls that wait for the text of their kept sound before their files are written.
        self.waiting: set[asyncio.Task[None]] = set()
        self.indexing: set[asyncio.Task[None]] = set()
        self._index_lock = asyncio.Lock()
        self.kept_notice = ""  # kept sound deleted at start for its age, said until a call starts
        # The meeting that just ended, its files as written and its speech session: voices are
        # labelled in the view after the meeting.
        self.last: Meeting | None = None
        self.last_sound: Sound | None = None
        # Labels given after the meeting, and those of them that found no speech service yet.
        self.labelling: set[asyncio.Task[None]] = set()
        self.labels_waiting = 0
        self.written: dict[str, str] = {}
        # Pages with the debug panel open, the tile last under a pointer, and what was sent.
        self.debug_pages: set[ServerConnection] = set()
        self.debug_tile: str | None = None
        self.debug_sent = 0.0
        self.speech_logged: tuple[str, int] | None = None
        self.reading: set[asyncio.Task[None]] = set()  # screenshots with a vision model

    # ── meeting life ────────────────────────────────────────────────────────

    def _gate(self, profile: str, meeting: Meeting | None = None) -> Gate:
        """A Gate whose calls go to `meeting`'s log while it is open; a call that ends and writes
        its files later, while another call runs, must not log into that one."""

        def log_call(**fields: Any) -> None:
            if meeting and not meeting.ended:
                meeting.emit("call", **fields)

        return Gate(
            self.config.profile(profile), log_call, self.chat, self.embed, self.machine, self.see
        )

    def _attach(self, meeting: Meeting) -> None:
        self.meeting = meeting
        self.gate = meeting.gate = self._gate(meeting.profile, meeting)
        meeting.on_stream = self._broadcast
        self.last_heard = time.monotonic()
        self.speech_logged, self.debug_tile = None, None
        self.views_sent = {}
        meeting.log.listeners.append(self._on_event)
        self.pointer.write_text(str(meeting.log.path))

    def recover(self) -> bool:
        """arch-02: a meeting that was open when the hub died goes on from its log."""
        if not self.pointer.exists():
            return False
        path = Path(self.pointer.read_text())
        if not path.exists():
            self.pointer.unlink()
            return False
        meeting = Meeting.resume(path, self.config)
        if meeting.ended:
            meeting.log.close()
            self.pointer.unlink()
            return False
        self._attach(meeting)
        if self.config.speech:
            self._start_sound()
        return True

    def start(
        self,
        profile: str,
        agenda: list[str],
        title: str = "",
        kind: str = "meeting",
        pack: str = "",
    ) -> None:
        """An interview loads the pack of its type, `Data Scientist` when none is chosen (win-07);
        a meeting loads the pack named after the call, when you made one."""
        untitled = not title.strip()
        title = title.strip() or "Call"
        kind, pack = self._preset(kind, pack, title)
        self.kept_notice = ""
        self.late = False
        now = datetime.now()
        if self.config.profile(profile).store:
            name = f"{now:%Y-%m-%d-%H%M}-{writer.slug(title)}"
            path = self.config.kb / "meetings" / f"{now:%Y}" / f"{now:%m}" / name / "events.jsonl"
        else:
            path = self.private_log
        header: dict[str, Any] = {
            "date": f"{now:%Y-%m-%d}",
            "profile": profile,
            "title": f"{now:%Y-%m-%d %H:%M} meeting" if untitled else title,
            "app": "sound",
            "kind": kind,
        } | ({"untitled": True} if untitled else {})
        self.done, self.last, self.written = None, None, {}
        self._broadcast({"type": "reset"})
        meeting = Meeting(EventLog(path), self.config, None)
        meeting.profile = profile
        self._attach(meeting)
        meeting.emit("meeting", **header)
        meeting.emit("pack", pack=pack, skills=interview.skills(self.config.kb, pack))
        for index, item in enumerate(agenda, 1):
            meeting.emit("outline", op="agenda", id=index, title=item)
        # The tiles of the brief go into the log, so replay and recovery keep their sizes.
        for tile in self._tiles(header["title"], profile, pack):
            meeting.emit("tile", op="add", **tile)
        self._start_sound()
        self._announce()

    def _preset(self, kind: str, pack: str, title: str) -> tuple[str, str]:
        if kind != "interview":
            return "meeting", writer.slug(writer.title_tags(title)[0])
        return kind, pack if pack in interview.packs(self.config.kb) else interview.DEFAULT_PACK

    def _start_sound(self) -> None:
        meeting, speech = self.meeting, self.config.speech
        assert meeting and speech

        async def heard(msg: dict[str, Any], at: datetime) -> None:
            arrived = datetime.now()
            self.last_heard = time.monotonic()
            lag = _lag_ms(msg, at, arrived)
            late = self.late if lag is None else lag > LATE_MS
            if self.no_speech or late != self.late:
                self.no_speech, self.late = False, late
                self._announce()
            await meeting.heard(
                clock(at),
                str(msg.get("stream")),
                str(msg.get("voice", "")),
                msg.get("suggest") if isinstance(msg.get("suggest"), str) else None,
                str(msg.get("text", "")),
                str(msg.get("lang", "en")),
                lag,
            )

        def trouble(text: str) -> None:
            if text != self.sound_trouble:
                self.sound_trouble = text
                self._announce()

        def chosen(option: str) -> None:
            self.speech_option = option
            self.speech_nudge.set()
            self._log_speech()
            self._announce()

        names = list(self.config.names)
        terms = interview.terms(self.config.kb, meeting.pack)
        self.sound = self._sound(
            meeting,
            self._kept(meeting),
            words=names + [w for w in terms if w not in names],
            on_phrase=heard,
            on_trouble=trouble,
            paused=lambda: meeting.paused,
            recorder=self.recorder,
            on_option=chosen,
            on_change=self._announce,
            always_hq=self.config.settings.always_hq,
        )
        self.sound.start()

    def _sound(self, meeting: Meeting, kept: Kept | None, **live: Any) -> Sound:
        """The call's sound; `live` has what only a call still recording needs."""
        assert self.config.speech
        return Sound(
            self.config.speech,
            live.pop("words", []),
            machine=self.machine,
            kept=kept,
            on_kept=functools.partial(self._kept_text, meeting),
            check_s=self.config.settings.speech_check_s,
            on_lost=functools.partial(self._kept_lost, meeting),
            **live,
        )

    def own_speech_needed(self, gpu: bool) -> bool:
        """For `sufler serve` on the laptop, from its power check: whether the laptop's own speech
        service should run. A call's sound needs it while no service takes it or it runs on the
        laptop; with no server set, the start form needs it too, so the models load while you
        fill it in; and so does a voice name given after the call that no service took. It stays
        up `speech_idle_s` after, so a short gap reloads no model. With no
        GPU it serves only a call whose small model on the CPU you accepted."""
        speech, now = self.config.speech, time.monotonic()
        idle = self.config.settings.speech_idle_s
        sounds = [s for s in (self.sound, *self.kept_sounds) if s]
        if (
            any(s.option in OWN_SPEECH for s in sounds if gpu or s.cpu_ok)
            or (gpu and speech and not speech.server and now - self.form_at < idle)
            or (gpu and self.labels_waiting)
        ):
            self.own_speech_at = now
        return now - self.own_speech_at < idle

    def free_gpu(self) -> None:
        """Free GPU from the page, with no call running: the translators and, at the next power
        check, the laptop's speech service unload now instead of after their idle time. A call
        that waits for its text, or a voice name, starts the service again."""
        self.form_at = self.own_speech_at = -math.inf
        translate.close_all()
        self.speech_nudge.set()

    def _log_speech(self) -> None:
        """A `speech` event when the option in use or the count of kept spans changes."""
        m, sound = self.meeting, self.sound
        if not m or m.ended or not sound or not self.speech_option:
            return
        now = (self.speech_option, sound.kept_count())
        if now != self.speech_logged:
            self.speech_logged = now
            m.emit("speech", option=now[0], kept=now[1])

    def _kept(self, meeting: Meeting) -> Kept:
        path = str(meeting.log.path)
        folder = self.kept_root / hashlib.sha256(path.encode()).hexdigest()[:16]
        return Kept(
            folder, self.kept_key, path, int(self.config.settings.kept_max_mb * 1024 * 1024)
        )

    def _drop_old(self, meeting: Meeting, kept: Kept) -> None:
        """Kept sound older than `kept_max_days` is deleted: no speech service took it in time."""
        days = self.config.settings.kept_max_days
        cutoff = datetime.now() - timedelta(days=days)
        old = [p for p in kept.spans() if started(p) < cutoff]
        for path in old:
            self._kept_lost(meeting, started(path), f"it was older than {days:g} days")
            kept.drop(path)
        if old:
            self.kept_notice = (
                f"Kept sound older than {days:g} days was deleted: no speech service took it. "
                f"{meeting.header.get('title', 'A call')} lost {len(old)} part(s)."
            )

    def _kept_lost(self, meeting: Meeting, start: datetime, why: str) -> None:
        meeting.emit("kept_lost", start=clock(start), reason=why)

    def _kept_text(
        self, meeting: Meeting, start: datetime, phrases: list[tuple[dict[str, Any], datetime]]
    ) -> None:
        end = max((at for _, at in phrases), default=start)
        rows = [msg | {"t": clock(at)} for msg, at in phrases]
        meeting.kept(clock(start), clock(end), rows)

    def make_private(self) -> None:
        """cap-03: from here on only local models are called, and nothing of the meeting stays."""
        meeting = self.meeting
        if not meeting or meeting.profile == "private":
            return
        meeting.emit("action", name="private")
        old = meeting.log.path
        listeners = meeting.log.listeners
        meeting.log.close()
        new = self.private_log
        shutil.move(old, new)
        with contextlib.suppress(OSError):  # the folder may hold files of the user: then it stays
            old.parent.rmdir()
        meeting.log = EventLog(new)
        meeting.log.listeners = listeners
        if self.gate:
            self.gate.close()
        self.gate = meeting.gate = self._gate("private", meeting)
        # The sound kept before is deleted; from here on it is kept for the private log.
        if self.sound:
            self.sound.forget_kept()
            self.sound.kept = self._kept(meeting)
        self.pointer.write_text(str(new))
        self._announce()

    async def finish(self) -> None:
        meeting = self.meeting
        if not meeting or self.stopping:
            return
        self.stopping = True
        # Writing the summary can take a while: the page says so at once.
        self._announce()
        try:
            await self._finish(meeting)
        finally:
            self.stopping = False
            self._announce()

    async def _finish(self, meeting: Meeting) -> None:
        sound, self.sound, self.sound_trouble, self.speech_option = self.sound, None, "", ""
        if sound:
            await sound.stop()
        if sound and sound.has_kept():
            self._wait_for_text(meeting, sound, clock())
            return
        if sound:
            sound.forget_kept()
        await meeting.finish(clock())
        meeting.log.close()
        self.done = {"type": "done", "profile": meeting.profile}
        if self.config.profile(meeting.profile).store:
            self.written = await self._store(meeting, self.gate)
            self.last, self.last_sound = meeting, sound
            self._done_view()
        else:
            if sound:
                await sound.close()
            meeting.log.path.unlink()
        self.pointer.unlink(missing_ok=True)
        self.meeting = self.gate = None
        # Between calls no translation model is needed; the next call loads its own at its
        # first phrase.
        translate.close_all()
        self._broadcast(self.done)
        self._announce()

    def _wait_for_text(self, meeting: Meeting, sound: Sound, t: str | None) -> None:
        """A stopped call with kept sound: its files are written once that sound has its text.
        Another call can start meanwhile."""
        if self._on_event in meeting.log.listeners:
            meeting.log.listeners.remove(self._on_event)
        if self.meeting is meeting:
            self.pointer.unlink(missing_ok=True)
            self.meeting = self.gate = None
            self.done = {"type": "done", "profile": meeting.profile, "waiting": True}
            self._broadcast(self.done)

        # An ended call's option only tells `sufler serve` to look again, not the next call's page.
        sound.on_option = lambda option: self.speech_nudge.set()
        self.kept_sounds.add(sound)

        async def later() -> None:
            try:
                await sound.transcribe_kept()
            finally:
                self.kept_sounds.discard(sound)
                await sound.close()
            # Every span has its text in the log now: nothing kept is needed, even when writing
            # the files fails.
            try:
                await meeting.finish(t)
                meeting.log.close()
                await self._store(meeting, meeting.gate)
            finally:
                sound.forget_kept()
                # The models this call's late text loaded; a call running now keeps its own.
                if not self.meeting and len(self.waiting) == 1:
                    translate.close_all()

        spawn(later(), self.waiting).add_done_callback(lambda _: self._announce())
        self._announce()

    def _resume_waiting(self) -> None:
        """Calls that waited for their kept sound when the hub stopped go on waiting."""
        speech = self.config.speech
        if not speech:
            return
        current = self.pointer.read_text() if self.pointer.exists() else ""
        for owner in self.kept_root.glob("*/log"):
            path = Path(owner.read_text())
            if str(path) == current:
                continue  # an open call: recover() goes on with it
            if not path.exists():
                shutil.rmtree(owner.parent)
                continue
            meeting = Meeting.resume(path, self.config)
            kept = self._kept(meeting)
            self._drop_old(meeting, kept)
            meeting.gate = self._gate(meeting.profile, meeting)
            self._wait_for_text(meeting, self._sound(meeting, kept), None)

    async def _store(self, meeting: Meeting, gate: Gate | None) -> dict[str, str]:
        folder = meeting.log.path.parent
        written = await writer.write(meeting, folder, gate)
        writer.people(self.config.kb, list(meeting.voices.values()), meeting.profile)
        # Written only now: a meeting made private leaves no trace, its title included.
        kind = meeting.header.get("kind", "meeting")
        chosen = {"kind": kind, "profile": meeting.profile}
        if kind == "interview":
            chosen["pack"] = meeting.pack
        brief.remember(self.config.kb, str(meeting.header.get("title", "")), chosen)
        self._reindex()
        return written

    def _reindex(self) -> None:
        """Once `sufler index` has built the index, the hub keeps it up to date: after each
        stored call and at its start, so files you edited are found too. In a thread, and like
        `sufler index`, never on the laptop's CPU on battery: the next update catches up."""
        if not kb_index.path_of(self.config.kb).exists():
            return
        provider = kb_index.embedding_provider(self.config)
        if kb_index.embeds_on_battery(provider, self.machine()):
            return
        spawn(self._index_now(), self.indexing)

    async def _index_now(self) -> None:
        model, embed = kb_index.embedder(self.config, self.embed)
        async with self._index_lock:
            try:
                await asyncio.to_thread(
                    kb_index.update,
                    self.config.kb,
                    embed,
                    model,
                    kb_index.providers_of(self.config),
                )
            except (ProviderError, OSError, sqlite3.Error) as exc:
                print(
                    f"The index was not updated: {exc}. It catches up next time.", file=sys.stderr
                )

    async def _report(self, ws: ServerConnection, full: bool) -> None:
        """The report of the call that just ended, into its folder. A private call has none: it
        is never `last`."""
        if not self.last:
            return
        path = report.write(self.last.log.path, full)
        await _send(ws, {"type": "report", "path": str(path)})

    def _send_debug(self) -> None:
        m = self.meeting
        if not m or not self.debug_pages or time.monotonic() - self.debug_sent < DEBUG_S:
            return
        self.debug_sent = time.monotonic()
        found = report.numbers(read_log(m.log.path), True, self.debug_tile, clock())
        message = json.dumps({"type": "debug"} | found, ensure_ascii=False)
        broadcast(self.debug_pages, message)

    def _done_view(self) -> None:
        assert self.last and self.done
        self.done |= {
            "folder": str(self.last.log.path.parent),
            "summary": self.written["summary.md"],
            "sections": writer.sections(self.last),
            "ratings": writer.ratings(read_log(self.last.log.path)),
        }

    async def _label_after(self, voice: str, label: str) -> None:
        """A label given in the view after the meeting: into the log, the files that still hold
        what Sufler wrote, and the speech service for later meetings."""
        last = self._amend("voice", voice=voice, name=label)
        folder = last.log.path.parent
        for name, text in writer.relabelled(last, self.written).items():
            path = folder / name
            # kb-02: a file you changed since the meeting is yours and is not written again.
            if path.is_file() and path.read_text(encoding="utf-8") == self.written[name]:
                write_whole(path, text)
                self.written[name] = text
        writer.people(self.config.kb, [label], last.profile)
        sound = self.last_sound
        if sound and sound.knows(voice) and self.config.profile(last.profile).store:
            spawn(self._keep_label(sound, voice, label), self.labelling)
        self._done_view()
        self._broadcast({"type": "voice", "voice": voice, "name": label})

    async def _keep_label(self, sound: Sound, voice: str, label: str) -> None:
        """The label goes to a speech service for later meetings. With none up, the laptop's
        own starts for it (own_speech_needed) and stops again after `speech_idle_s`; the label
        is given up after that long."""
        waited = False
        give_up = time.monotonic() + self.config.settings.speech_idle_s
        try:
            while not await sound.label(voice, label):
                if time.monotonic() > give_up:
                    print(
                        f"No speech service took the name {label!r} for later calls.",
                        file=sys.stderr,
                    )
                    return
                if not waited:
                    waited = True
                    self.labels_waiting += 1
                    self.speech_nudge.set()
                    self._announce()
                await asyncio.sleep(self.config.settings.speech_check_s)
        finally:
            if waited:
                self.labels_waiting -= 1
                self._announce()

    def _amend(self, type_: str, **fields: Any) -> Meeting:
        """An event for the call that ended, into its closed log."""
        last = self.last
        assert last
        last.log = EventLog(last.log.path)
        last.emit(type_, **fields)
        last.log.close()
        return last

    async def _rate_after(self, item: str, mark: str) -> None:
        """A tile or coding tab you marked in the view after the meeting goes into the log."""
        self._amend("rate", id=item, mark=mark)
        # Only this item changes: the view of a long call is not built again for each mark.
        assert self.done
        for rated in self.done.get("ratings", []):
            if rated["id"] == item:
                rated["mark"] = mark
        self._broadcast({"type": "rated", "id": item, "mark": mark})

    def _tiles(self, title: str, profile: str, pack: str) -> list[dict[str, Any]]:
        return brief.brief(self.config.kb, title, profile, pack, kb_index.providers_of(self.config))

    def _brief(self, title: str, profile: str, pack: str) -> dict[str, Any]:
        tiles = self._tiles(title, profile, pack) if profile in self.config.profiles else []
        last = brief.preset(self.config.kb, title)
        if last and last.get("profile") not in self.config.profiles:
            last = None
        return {"type": "brief", "title": title, "profile": profile, "tiles": tiles, "preset": last}

    def change_pack(self, pack: str) -> None:
        """win-14: another interview type during the call. The next keeper call gets its skill
        list, and the notes and agenda of the old type give way to those of the new one; the
        outline and every other tile stay."""
        m = self.meeting
        kb = self.config.kb
        if not m or m.header.get("kind") != "interview" or pack == m.pack:
            return
        if pack in interview.packs(kb):
            old = m.pack
            m.emit("pack", pack=pack, skills=interview.skills(kb, pack))
            title = str(m.header.get("title", ""))
            tiles = [
                t | {"id": f"{t['group']}-{pack}-{n}"}
                for n, t in enumerate(self._tiles(title, m.profile, pack), 1)
                if t["group"] in PACK_GROUPS
            ]
            m.swap_notes(old, tiles)
            self._announce()

    def always_hq(self) -> None:
        """Writes `always_hq` into settings.json of the knowledge base, keeping its other keys."""
        path = self.config.kb / SETTINGS_NAME
        raw = json.loads(path.read_text()) if path.exists() else {}
        write_whole(path, json.dumps(raw | {"always_hq": True}, indent=2) + "\n")
        self.config = replace(self.config, settings=replace(self.config.settings, always_hq=True))

    # ── clients ─────────────────────────────────────────────────────────────

    def _state(self) -> dict[str, Any]:
        m = self.meeting
        return {
            "type": "state",
            "listening": bool(m and not m.paused and not self.stopping),
            "stopping": self.stopping,
            "paused": bool(m and m.paused and not self.stopping),
            "profile": m.profile if m else None,
            "title": m.header.get("title") if m else None,
            "kind": m.header.get("kind", "meeting") if m else None,
            "pack": m.pack if m else None,
            "packs": interview.packs(self.config.kb),
            "default_pack": interview.DEFAULT_PACK,
            "no_speech": bool(m and not m.paused and self.no_speech),
            "late": bool(m and not m.paused and self.late),
            "no_speech_s": NO_SPEECH_S,
            "late_s": LATE_MS // 1000,
            "sound": self.config.speech is not None,
            "sound_trouble": self.sound_trouble,
            "speech": self.speech_option if m else "",
            "cpu_ask": bool(m and self.sound and self.sound.cpu_ask),
            "waiting": len(self.waiting),
            "kept_mb": round(kept_bytes(self.kept_root) / 2**20, 2),
            "kept_full": bool(m and self.sound and self.sound.kept and self.sound.kept.full),
            "kept_max_mb": self.config.settings.kept_max_mb,
            "kept_notice": self.kept_notice,
            "labels_waiting": self.labels_waiting,
        }

    def _broadcast(self, message: dict[str, Any]) -> None:
        broadcast(self.pages, json.dumps(message, ensure_ascii=False))

    def _announce(self) -> None:
        self._broadcast(self._state())

    def _on_event(self, event: Event) -> None:
        if event["type"] in FOR_PAGE:
            self._broadcast(event)
        # The log tells its listeners before the meeting folds the event in: the views are
        # built once the emit is over, or they would show the state before it. A phrase brings
        # a burst of tile and signal events: each view is built once for all of them.
        due = {"outline"} if event["type"] in VIEW_EVENTS else set()
        due |= {"words"} if event["type"] in WORD_EVENTS else set()
        if self.meeting and due - self.views_due:
            if not self.views_due:
                asyncio.get_running_loop().call_soon(self._views, self.meeting)
            self.views_due |= due

    def _views(self, meeting: Meeting) -> None:
        due, self.views_due = self.views_due, set()
        if meeting is not self.meeting:
            return
        for name, view in (("outline", _outline_view), ("words", _words_view)):
            if name in due:
                message = json.dumps(view(meeting), ensure_ascii=False)
                if message != self.views_sent.get(name):
                    self.views_sent[name] = message
                    broadcast(self.pages, message)

    async def _from_page(self, ws: ServerConnection, msg: dict[str, Any]) -> None:
        kind, m = msg.get("type"), self.meeting
        if self.stopping:
            return
        call_kind = str(msg.get("kind"))
        # An interview runs in the Interview profile, whatever profile the page sends.
        profile = "interview" if call_kind == "interview" else str(msg.get("profile") or "company")
        if kind == "brief" and not m:
            self.form_at = time.monotonic()
            self.speech_nudge.set()
            # An untitled call has no series yet: its title comes from the talk.
            title = str(msg.get("title") or "")[:200]
            _, pack = self._preset(call_kind, str(msg.get("pack") or ""), title or "Call")
            tiles = self._brief(title, profile, pack)
            await _send(ws, tiles)
        elif kind == "start" and not m and self.config.speech:
            await self._start_from_page(msg, call_kind, profile)
        elif kind == "confirm_cpu" and m and self.sound:
            self.sound.confirm_cpu()
            self.speech_nudge.set()
            self._announce()
        elif kind == "dismiss_cpu" and m and self.sound:
            self.sound.decline_cpu()
        elif kind == "always_hq" and m and self.sound:
            self.always_hq()
            self.sound.decline_cpu()
        elif kind == "pack" and isinstance(msg.get("pack"), str):
            self.change_pack(msg["pack"])
        elif kind == "label_voice":
            await self._label_voice(str(msg.get("voice", "")), str(msg.get("name", "")))
        elif kind == "rate" and not m and self.last and msg.get("mark") in writer.RATINGS:
            await self._rate_after(str(msg.get("id", ""))[:100], str(msg["mark"]))
        elif kind == "free_gpu" and not m:
            self.free_gpu()
        elif kind == "debug":
            if msg.get("on") is True:
                self.debug_pages.add(ws)
                self._send_debug()
            else:
                self.debug_pages.discard(ws)
        elif kind == "debug_tile" and isinstance(msg.get("tile"), str):
            self.debug_tile = msg["tile"][:100]
        elif kind == "report" and not m:
            await self._report(ws, msg.get("full") is True)
        elif kind == "focus" and m:
            tile = msg.get("tile")
            m.focus(tile if isinstance(tile, str) else None)
        elif kind == "diagram_failed" and m and isinstance(msg.get("tile"), str):
            m.diagram_failed(msg["tile"], str(msg.get("error", ""))[:300])
        elif kind in ("divide", "pin", "dismiss") and m and isinstance(msg.get("tile"), str):
            {"divide": m.divide, "pin": m.pin, "dismiss": m.dismiss}[kind](msg["tile"])
        elif kind == "action" and m:
            name = msg.get("name")
            if name == "stop":
                await self.finish()
            elif name == "private":
                self.make_private()
            elif isinstance(name, str):
                m.action(name)
                if name == "pause":
                    self.last_heard, self.no_speech = time.monotonic(), False
                self._announce()

    async def _start_from_page(self, msg: dict[str, Any], call_kind: str, profile: str) -> None:
        agenda = [line.strip("-*• \t") for line in str(msg.get("agenda", "")).splitlines()]
        agenda = [line for line in agenda if line]
        title = str(msg.get("title", ""))[:200]
        chosen = {"kind": call_kind, "pack": str(msg.get("pack") or ""), "profile": profile}
        # Started before the page offered the title's last preset, with nothing chosen by
        # hand: the preset applies all the same (win-11).
        if msg.get("remembered"):
            chosen |= brief.preset(self.config.kb, title) or {}
        if chosen["kind"] == "interview":
            chosen["profile"] = "interview"
        if chosen["profile"] not in self.config.profiles:
            return
        if self.last_sound:
            await self.last_sound.close()
            self.last_sound = None
        self.start(
            chosen["profile"],
            agenda,
            title,
            chosen["kind"] if chosen["kind"] in ("meeting", "interview") else "meeting",
            chosen["pack"],
        )

    async def _label_voice(self, voice: str, name: str) -> None:
        label = name.strip()[:60]
        if not voice or voice == "me" or not label:
            return
        m = self.meeting
        if m:
            m.emit("voice", voice=voice, name=label)
            # A private meeting leaves nothing behind, a label included.
            if self.sound and self.config.profile(m.profile).store:
                await self.sound.label(voice, label)
        elif self.last:
            await self._label_after(voice, label)

    async def _handle(self, ws: ServerConnection) -> None:
        role = None
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if not isinstance(msg, dict):
                    continue
                if role is None:
                    # The extension's origin speaks only as the extension, the page's only as it.
                    from_extension = ws.request is not None and (
                        ws.request.headers.get("Origin") == tasks.EXTENSION_ORIGIN
                    )
                    role = msg.get("hello")
                    if role != ("extension" if from_extension else "page"):
                        return
                    if role == "page":
                        await self._welcome(ws)
                    else:
                        await self._status(ws)
                elif role == "extension":
                    await self._from_extension(ws, msg)
                else:
                    await self._from_page(ws, msg)
        except ConnectionClosed:
            pass
        finally:
            self.pages.discard(ws)
            self.debug_pages.discard(ws)

    async def _status(self, ws: ServerConnection, why: str = "") -> None:
        """Tells the extension whether a call takes what it sends, for its badge."""
        m = self.meeting
        call = bool(m and not self.stopping)
        await _send(ws, {"type": "status", "call": call, **({"why": why} if why else {})})

    async def _from_extension(self, ws: ServerConnection, msg: dict[str, Any]) -> None:
        m, kind = self.meeting, msg.get("type")
        if kind == "read_image":
            spawn(self._copy_text(ws, msg), self.reading)
        elif not m or self.stopping:
            await self._status(ws, "no call running")
        elif kind == "task":
            fields = tasks.task_fields(msg)
            if fields is None:
                await self._status(ws, "not a task page")
                return
            m.task(**fields)
            await self._status(ws)
        elif kind == "screenshot":
            shot = tasks.screenshot(msg)
            if shot is None:
                await self._status(ws, "not a screenshot of a task page")
                return
            spawn(self._read_screenshot(m, shot), self.reading)
            await self._status(ws)

    async def _read_screenshot(self, m: Meeting, shot: tasks.Shot) -> None:
        gate = m.gate
        text = await gate.read_image(tasks.READ_PROMPT, shot.png, shot.font) if gate else None
        if m is not self.meeting or m.ended:
            return
        if text is None:
            m.emit("task_unread", source="screenshot", url=shot.url)
        else:
            m.task(source="screenshot", url=shot.url, title=shot.title, text=text[: tasks.MAX_TEXT])

    async def _copy_text(self, ws: ServerConnection, msg: dict[str, Any]) -> None:
        """Image to text on any page you press the hotkey on, in a call or not: the text goes
        back to the extension only. A call's profile decides where the picture may go; outside
        a call the company profile does."""
        ask = str(msg.get("id") or "")[:64]
        shot = tasks.screenshot(msg)
        text = None
        if shot is not None:
            m = self.meeting if self.meeting and not self.stopping else None
            gate = m.gate if m else self._gate("company")
            text = await gate.read_image(tasks.COPY_PROMPT, shot.png, shot.font) if gate else None
        reply: dict[str, Any] = {"type": "image_text", "id": ask}
        if text is None:
            reply["error"] = (
                "not a page Sufler reads" if shot is None else "no vision model answered"
            )
        else:
            reply["text"] = text[: tasks.MAX_TEXT]
        with contextlib.suppress(ConnectionClosed):
            await _send(ws, reply)

    async def _welcome(self, ws: ServerConnection) -> None:
        """A screen is a view of the log: a page that opens late gets the whole log first. The
        reset goes first, so the state then finds a cleared page and offers the form; `replayed`
        tells it the log is over and live events follow. Nothing awaits between reading the log
        and joining the pages, so no event falls between the replay and the live ones."""
        replay: list[dict[str, Any]] = [{"type": "reset", "replay": True}, self._state()]
        if self.meeting:
            replay += [e for e in read_log(self.meeting.log.path) if e["type"] in FOR_PAGE]
            replay += [_outline_view(self.meeting), _words_view(self.meeting)]
        elif self.done:
            replay.append(self.done)
        replay.append({"type": "replayed"})
        for message in replay:
            broadcast([ws], json.dumps(message, ensure_ascii=False))
        self.pages.add(ws)

    def _request(self, connection: ServerConnection, request: Request) -> Response | None:
        # A web page on any site can reach a local port, and through DNS rebinding even under
        # its own name. So the Host must be ours, and a socket opens only for our own page.
        host = request.headers.get("Host", "")
        if host.rsplit(":", 1)[0] not in self.hosts:
            return connection.respond(HTTPStatus.FORBIDDEN, "unknown host\n")
        if "Upgrade" in request.headers:
            origin = request.headers.get("Origin", "")
            if origin in (f"http://{host}", tasks.EXTENSION_ORIGIN):
                return None
            return connection.respond(HTTPStatus.FORBIDDEN, "unknown origin\n")
        name = "index.html" if request.path == "/" else request.path[1:]
        if not re.fullmatch(r"index\.html|\w+\.js", name) or not WEB.joinpath(name).is_file():
            return connection.respond(HTTPStatus.NOT_FOUND, "not found\n")
        mime = "text/html" if name == "index.html" else "text/javascript"
        body = WEB.joinpath(name).read_bytes()
        headers = Headers(
            {
                "Content-Type": f"{mime}; charset=utf-8",
                "Content-Length": str(len(body)),
                "Cache-Control": "no-store",
            }
        )
        return Response(HTTPStatus.OK, "OK", headers, body)

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            self._log_speech()
            self._send_debug()
            if self.meeting and self.meeting.realtime and not self.meeting.paused:
                if not self.stopping:
                    self.meeting.fade(clock())
                silent = time.monotonic() - self.last_heard >= NO_SPEECH_S
                if silent != self.no_speech:
                    self.no_speech = silent
                    self._announce()

    async def serve(self, host: str, port: int, ready: asyncio.Event | None = None) -> None:
        self.recover()
        self._resume_waiting()
        self._reindex()
        try:
            async with serve(
                self._handle, host, port, process_request=self._request, max_size=tasks.MAX_MESSAGE
            ):
                if ready:
                    ready.set()
                await self._tick()
        finally:
            # A loaded text2audio translator is a process of its own: it goes with the hub.
            translate.close_all()


async def _send(ws: ServerConnection, message: dict[str, Any]) -> None:
    await ws.send(json.dumps(message, ensure_ascii=False))


def _outline_view(meeting: Meeting) -> dict[str, Any]:
    return {"type": "outline_view", "sections": meeting.outline.view()}


def _words_view(meeting: Meeting) -> dict[str, Any]:
    return {"type": "words_view", "near": near_words(meeting.tiles, meeting.matched)}


def _lag_ms(msg: dict[str, Any], at: datetime, arrived: datetime) -> int | None:
    """From the end of the phrase in the sound to its arrival here; `at` is its start."""
    end, start = msg.get("end"), msg.get("start") or 0
    if not isinstance(end, int | float) or not isinstance(start, int | float):
        return None
    return int(((arrived - at).total_seconds() - (end - start)) * 1000)

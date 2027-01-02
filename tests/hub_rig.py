"""The hub test rig: a hub on a free port with a page connected, and a fake speech service."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from conftest import Script
from websockets.asyncio.client import ClientConnection, connect
from websockets.asyncio.server import Server, serve
from websockets.typing import Origin

from sufler.config import (
    Config,
    Machine,
    SpeechConfig,
)
from sufler.hub import Hub
from sufler.meeting import Meeting


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeSpeech:
    """Stands in for the speech service: counts the sound per stream and answers on cue."""

    def __init__(self) -> None:
        self.bytes = {0: 0, 1: 0}
        self.texts: list[dict[str, Any]] = []
        self.ws: Any = None
        self.live: list[Any] = []  # open connections: kept sound comes on one of its own
        self.connected = asyncio.Event()
        self.last_words: list[str] = []

    async def handle(self, ws: Any) -> None:
        self.ws = ws
        self.live.append(ws)
        try:
            await self._serve(ws)
        finally:
            self.live.remove(ws)

    async def _serve(self, ws: Any) -> None:
        self.texts.append(json.loads(await ws.recv()))
        self.connected.set()
        async for raw in ws:
            if isinstance(raw, bytes):
                self.bytes[raw[0]] += len(raw) - 1
                continue
            msg = json.loads(raw)
            self.texts.append(msg)
            if msg["type"] == "end":
                for text in self.last_words:
                    await self.say("others", "v2", text, 30, ws)
                await ws.send(json.dumps({"type": "ended", "voices": {"v2": [[1.0, 0.0], 3]}}))
            elif msg["type"] == "label":
                await ws.send(json.dumps({"type": "labelled", "voice": msg["voice"], "ok": True}))

    async def say(
        self,
        stream: str,
        voice: str,
        text: str,
        start: float,
        ws: Any = None,
        end: float | None = None,
    ) -> None:
        phrase = {"type": "phrase", "stream": stream, "voice": voice, "suggest": None}
        phrase |= {"text": text, "lang": "en", "start": start}
        to = ws or (self.live[-1] if self.live else self.ws)
        await to.send(json.dumps(phrase | ({} if end is None else {"end": end})))


def recorder(device: str) -> list[str]:
    # One second of sound, then the recorder stays open like parec does.
    code = (
        "import sys,time; sys.stdout.buffer.write(bytes(32000)); sys.stdout.flush(); time.sleep(60)"
    )
    return [sys.executable, "-c", code]


GPU_ON_MAINS = Machine(gpu=True, mains=True)


class Rig:
    """A hub on a free port with a page connected, and a fake speech service behind it."""

    def __init__(
        self,
        tmp_path: Path,
        config: Config,
        script: Script,
        languages: tuple[str, ...] = ("en",),
        server: str = "",
        machine: Machine = GPU_ON_MAINS,
    ) -> None:
        self.tmp, self.config, self.script = tmp_path, config, script
        self.languages, self.server, self.machine = languages, server, machine
        self.port = free_port()
        self.messages: list[dict[str, Any]] = []
        self.speech = FakeSpeech()

    async def __aenter__(self) -> Rig:
        (self.tmp / "state").mkdir(exist_ok=True)
        self.speech_server: Server = await serve(self.speech.handle, "127.0.0.1", 0)
        speech_port = next(iter(self.speech_server.sockets)).getsockname()[1]
        url = f"ws://127.0.0.1:{speech_port}"
        speech = SpeechConfig(url, languages=self.languages, server=self.server)
        self.hub = Hub(
            replace(self.config, speech=speech), state=self.tmp / "state", chat=self.script
        )
        self.hub.recorder = recorder
        self.hub.machine = lambda: self.machine
        self.hub.kept_root, self.hub.kept_key = self.tmp / "kept", self.tmp / "kept.key"
        ready = asyncio.Event()
        self.server = asyncio.create_task(self.hub.serve("127.0.0.1", self.port, ready))
        await ready.wait()
        self.page = await self.client(f"http://127.0.0.1:{self.port}", "page")
        self.reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.reader.cancel()
        await self.page.close()
        self.server.cancel()
        await asyncio.gather(self.server, self.reader, return_exceptions=True)
        for task in self.hub.waiting:
            task.cancel()
        await asyncio.gather(*self.hub.waiting, *self.hub.indexing, return_exceptions=True)
        if self.hub.sound:
            await self.hub.sound.stop()
        if self.hub.last_sound:
            await self.hub.last_sound.close()
        self.speech_server.close()
        await self.speech_server.wait_closed()

    async def client(self, origin: str, role: str) -> ClientConnection:
        ws = await connect(f"ws://127.0.0.1:{self.port}", origin=Origin(origin))
        await ws.send(json.dumps({"hello": role}))
        return ws

    async def _read(self) -> None:
        async for raw in self.page:
            self.messages.append(json.loads(raw))

    async def send(self, ws: ClientConnection, **message: Any) -> None:
        await ws.send(json.dumps(message))
        await asyncio.sleep(0.05)

    async def start(self, **message: Any) -> None:
        await self.send(self.page, type="start", **message)
        await asyncio.wait_for(self.speech.connected.wait(), 2)

    async def say(self, text: str, voice: str = "v1", start: float = 1) -> None:
        stream = "me" if voice == "me" else "others"
        await self.speech.say(stream, voice, text, start)
        await asyncio.sleep(0.05)

    async def wait(self, kind: str) -> dict[str, Any]:
        for _ in range(100):
            for m in self.messages:
                if m["type"] == kind:
                    return m
            await asyncio.sleep(0.05)
        raise AssertionError(f"no '{kind}' message; got {[m['type'] for m in self.messages]}")

    async def stop(self) -> dict[str, Any]:
        """Stops the call and returns its done message."""
        await self.send(self.page, type="action", name="stop")
        return await self.wait("done")

    def last_state(self) -> dict[str, Any]:
        return [m for m in self.messages if m["type"] == "state"][-1]


def add_tile(
    meeting: Meeting, tile_id: str, keys: list[str], size: str = "word", source: str = ""
) -> None:
    meeting.emit(
        "tile",
        t="12:00:00.0",
        op="add",
        id=tile_id,
        group="prep",
        title=tile_id,
        line="",
        points=[],
        keys=keys,
        size=size,
        source=source,
    )


def sizes(meeting: Meeting) -> dict[str, str]:
    return {i: t["size"] for i, t in meeting.tiles.items()}

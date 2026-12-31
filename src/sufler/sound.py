"""Text source for sound: your microphone and what your speakers play, recorded with `parec`
and streamed to the best speech service within reach, which sends phrases back."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from .config import SpeechConfig

RATE = 16000
CHUNK = RATE * 2 // 10  # 100 ms of 16-bit samples
RETRY_S = 2
END_WAIT_S = 30
# How often a call on a lesser option looks for a better one, and whether it may stay.
CHECK_S = 10
OPEN_S = 5
MIC, OTHERS = 0, 1

SERVER_GPU, LAPTOP_GPU, LAPTOP_CPU = "server GPU", "laptop GPU", "laptop CPU"
# No speech service may run: the sound waits for the server or mains power, except in a
# Private call, which keeps nothing.
KEEP, OFF = "keep", "off"


@dataclass(frozen=True)
class Machine:
    gpu: bool
    mains: bool


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def this_machine() -> Machine:
    """An NVIDIA GPU, and mains power: a machine with no battery is always on mains."""
    gpu = any(Path("/proc/driver/nvidia/gpus").glob("*"))
    supplies = list(Path("/sys/class/power_supply").glob("*"))
    batteries = [p for p in supplies if _read(p / "type") == "Battery"]
    plugged = any(_read(p / "online") == "1" for p in supplies if p not in batteries)
    return Machine(gpu, plugged or not batteries)


def options(config: SpeechConfig, machine: Machine) -> list[tuple[str, str]]:
    """The speech services to use, best first, as (option, url). On battery the laptop's CPU
    does no speech work."""
    found = [(SERVER_GPU, config.server)] if config.server else []
    if config.url and machine.gpu:
        found.append((LAPTOP_GPU, config.url))
    elif config.url and machine.mains:
        found.append((LAPTOP_CPU, config.url))
    return found


def parec(device: str) -> list[str]:
    return [
        "parec",
        f"--device={device}",
        "--format=s16le",
        f"--rate={RATE}",
        "--channels=1",
        "--latency-msec=100",
        "--client-name=sufler",
    ]


class Sound:
    """While a meeting from sound runs: records both streams and sends them while not paused to
    the best speech service it reaches, and hands each phrase that comes back to `on_phrase`.
    The choice is made again when a service goes, and every CHECK_S while a better one may
    come, so the call never stops because one option went away."""

    def __init__(
        self,
        config: SpeechConfig,
        words: list[str],
        on_phrase: Callable[[dict[str, Any], datetime], Awaitable[None]],
        on_trouble: Callable[[str], None],
        paused: Callable[[], bool],
        recorder: Callable[[str], list[str]] = parec,
        machine: Callable[[], Machine] = this_machine,
        private: Callable[[], bool] = lambda: False,
        on_option: Callable[[str], None] = lambda option: None,
    ) -> None:
        self.config, self.words = config, words
        self.on_phrase, self.on_trouble, self.paused = on_phrase, on_trouble, paused
        self.recorder, self.machine, self.private = recorder, machine, private
        self.on_option = on_option
        self.option = ""
        self.ws: ClientConnection | None = None
        # Each service groups voices on its own: voices of the sessions after the first carry
        # the session's number, so two people never share a name.
        self.session = 0
        self.stopping = False
        self.procs: list[asyncio.subprocess.Process] = []
        self.ended = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.drains: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    def _choose(self, option: str) -> None:
        if option != self.option:
            self.option = option
            self.on_option(option)

    async def _run(self) -> None:
        streams = {MIC: self.config.mic, OTHERS: self.config.others}
        for device in streams.values():
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.recorder(device),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except OSError as exc:
                self.on_trouble(f"Cannot record {device}: {exc}")
                return
            self.procs.append(proc)
        pumps = [
            asyncio.create_task(self._pump(n, proc))
            for n, proc in zip(streams, self.procs, strict=True)
        ]
        try:
            while not self.ended.is_set() and not self.stopping:
                found = options(self.config, self.machine())
                opened = await self._open(found)
                if opened:
                    await self._use(found, *opened)
                else:
                    self._choose(OFF if self.private() else KEEP)
                    await asyncio.sleep(RETRY_S)
        finally:
            for pump in pumps:
                pump.cancel()

    async def _open(
        self, found: list[tuple[str, str]], quiet: bool = False
    ) -> tuple[str, ClientConnection] | None:
        """The first of `found` that answers, with the meeting's hello sent. `quiet` while a
        lesser option works: then a better one that does not answer is no trouble."""
        token = os.environ.get(self.config.token_env, "") if self.config.token_env else ""
        hello = {
            "hello": "hub",
            "token": token,
            "languages": list(self.config.languages),
            "words": self.words,
        }
        trouble = []
        for option, url in found:
            try:
                ws = await connect(url, max_size=2**20, open_timeout=OPEN_S)
                await ws.send(json.dumps(hello))
            except (OSError, ConnectionClosed) as exc:
                trouble.append(f"Speech service not reachable at {url}: {exc}")
                continue
            return option, ws
        # What is said until a service is back is not heard; the meeting goes on.
        if trouble and not quiet:
            self.on_trouble(" ".join(trouble))
        return None

    async def _use(self, found: list[tuple[str, str]], option: str, ws: ClientConnection) -> None:
        while True:
            self.session += 1
            self.ws = ws
            self._choose(option)
            self.on_trouble("")
            listen = asyncio.create_task(self._listen(ws, datetime.now(), self.session))
            while not listen.done():
                await asyncio.wait([listen], timeout=CHECK_S)
                if listen.done() or self.stopping:
                    continue
                found = options(self.config, self.machine())
                allowed = [name for name, _ in found]
                better = found[: allowed.index(option)] if option in allowed else found
                opened = await self._open(better, quiet=True) if better else None
                if opened:
                    self._drain(ws, listen)
                    option, ws = opened
                    break
                if option not in allowed:  # unplugged on the laptop's CPU: it stops speech work
                    self.ws = None
                    self._drain(ws, listen)
                    return
            else:
                self.ws = None
                if not self.ended.is_set() and not self.stopping:
                    self.on_trouble(f"The speech service on the {option} went away.")
                return

    def _drain(self, ws: ClientConnection, listen: asyncio.Task[None]) -> None:
        """The service left behind still sends the phrases it is working on, then closes."""

        async def drain() -> None:
            with contextlib.suppress(ConnectionClosed, TimeoutError):
                await ws.send(json.dumps({"type": "end"}))
                await asyncio.wait_for(asyncio.shield(listen), END_WAIT_S)
            await ws.close()
            listen.cancel()

        task = asyncio.create_task(drain())
        self.drains.add(task)
        task.add_done_callback(self.drains.discard)

    async def _listen(self, ws: ClientConnection, since: datetime, session: int) -> None:
        with contextlib.suppress(OSError, ConnectionClosed):
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "phrase":
                    voice = msg.get("voice")
                    if session > 1 and isinstance(voice, str) and voice != "me":
                        msg["voice"] = f"{voice}/{session}"
                    at = since + timedelta(seconds=float(msg.get("start") or 0))
                    await self.on_phrase(msg, at)
                elif msg.get("type") == "ended":
                    if ws is not self.ws:
                        return
                    # The session stays open for the labels you give after the meeting.
                    self.ended.set()
        if ws is self.ws:
            self.ws = None

    async def _pump(self, stream: int, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout
        head = bytes([stream])
        while chunk := await proc.stdout.read(CHUNK):
            ws = self.ws
            if ws:
                # A pause sends silence: nothing said leaves, and the service's clock keeps time.
                data = bytes(len(chunk)) if self.paused() else chunk
                with contextlib.suppress(ConnectionClosed):  # the session loop reconnects
                    await ws.send(head + data)

    async def label(self, voice: str, name: str) -> None:
        """Only the service that still holds the voice's group can keep its label."""
        base, _, session = voice.partition("/")
        if self.ws and int(session or 1) == self.session:
            await self.ws.send(json.dumps({"type": "label", "voice": base, "name": name}))

    async def stop(self) -> None:
        """Stops recording, then waits for the phrases still being worked on."""
        self.stopping = True
        for proc in self.procs:
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()
        ws = self.ws
        if ws:
            try:
                await ws.send(json.dumps({"type": "end"}))
                await asyncio.wait_for(self.ended.wait(), END_WAIT_S)
            except (ConnectionClosed, TimeoutError):
                self.on_trouble("The speech service did not send the last phrases.")
        if not self.ended.is_set():
            await self.close()

    async def close(self) -> None:
        """Ends the session that `stop` kept open for labels."""
        tasks = [t for t in (self.task, *self.drains) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.ws:
            await self.ws.close()

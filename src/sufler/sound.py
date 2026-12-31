"""Text source for sound: your microphone and what your speakers play, recorded with `parec`
and streamed to the speech service on your GPU server, which sends phrases back."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from .config import SpeechConfig

RATE = 16000
CHUNK = RATE * 2 // 10  # 100 ms of 16-bit samples
RETRY_S = 2
END_WAIT_S = 30
MIC, OTHERS = 0, 1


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
    """While a meeting from sound runs: records both streams and sends them while not paused,
    and hands each phrase that comes back to `on_phrase`."""

    def __init__(
        self,
        config: SpeechConfig,
        words: list[str],
        on_phrase: Callable[[dict[str, Any], datetime], Awaitable[None]],
        on_trouble: Callable[[str], None],
        paused: Callable[[], bool],
        recorder: Callable[[str], list[str]] = parec,
    ) -> None:
        self.config, self.words = config, words
        self.on_phrase, self.on_trouble, self.paused = on_phrase, on_trouble, paused
        self.recorder = recorder
        self.ws: ClientConnection | None = None
        self.since = datetime.now()  # when the service's stream time began
        self.procs: list[asyncio.subprocess.Process] = []
        self.ended = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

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
            while True:
                await self._session()
                if self.ended.is_set():
                    return
                await asyncio.sleep(RETRY_S)
        finally:
            for pump in pumps:
                pump.cancel()

    async def _session(self) -> None:
        token = os.environ.get(self.config.token_env, "") if self.config.token_env else ""
        hello = {
            "hello": "hub",
            "token": token,
            "languages": list(self.config.languages),
            "words": self.words,
        }
        try:
            async with connect(self.config.url, max_size=2**20) as ws:
                await ws.send(json.dumps(hello))
                self.since, self.ws = datetime.now(), ws
                self.on_trouble("")
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "phrase":
                        start = msg.get("start")
                        at = self.since + timedelta(seconds=float(start or 0))
                        await self.on_phrase(msg, at)
                    elif msg.get("type") == "ended":
                        # The session stays open for the labels you give after the meeting.
                        self.ended.set()
        except (OSError, ConnectionClosed) as exc:
            if self.ended.is_set():
                return
            # The meeting goes on: what is said until the service is back is not heard.
            self.on_trouble(f"Speech service not reachable at {self.config.url}: {exc}")
        finally:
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
        if self.ws:
            await self.ws.send(json.dumps({"type": "label", "voice": voice, "name": name}))

    async def stop(self) -> None:
        """Stops recording, then waits for the phrases still being worked on."""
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
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

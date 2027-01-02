"""Text source for sound: your microphone and what your speakers play, recorded with `parec`
and streamed to the best speech service within reach, which sends phrases back."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from .config import Machine, Settings, SpeechConfig, this_machine

RATE = 16000  # as the speech service has it, with the stream bytes MIC and OTHERS
CHUNK = RATE * 2 // 10  # 100 ms of 16-bit samples
RETRY_S = 2
# A recorder that ended on its own starts again after 1 s, doubling while it keeps dying.
RECORDER_RETRY_S, RECORDER_RETRY_MAX_S, RECORDER_UP_S = 1.0, 60.0, 30.0
END_WAIT_S = 30
# How often a call on a lesser option looks for a better one, and whether it may stay.
OPEN_S = 5
MIC, OTHERS = 0, 1

SERVER_GPU, LAPTOP_GPU, LAPTOP_CPU = "server GPU", "laptop GPU", "laptop CPU"
# No speech service may run: the sound waits for the server or mains power, except in a
# Private call, which keeps nothing.
KEEP, OFF = "keep", "off"


def options(config: SpeechConfig, machine: Machine) -> list[tuple[str, str]]:
    """The speech services to use, best first, as (option, url): the server while it answers,
    then the laptop's own GPU, then the laptop's CPU. The laptop's service loads its models only
    while no server takes the call (Hub.own_speech_needed). On battery the laptop's CPU does no
    speech work, unless settings.json allows it."""
    found = [(SERVER_GPU, config.server)] if config.server else []
    if config.url and machine.gpu:
        found.append((LAPTOP_GPU, config.url))
    if config.url and not machine.gpu and machine.cpu_allowed:
        found.append((LAPTOP_CPU, config.url))
    return found


def load_key(path: Path) -> bytes:
    """The key of the kept sound, made on first use, readable by you only."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(AESGCM.generate_key(bit_length=256))
    return path.read_bytes()


def kept_bytes(root: Path) -> int:
    """Bytes of kept sound on disk, of every call."""
    return sum(p.stat().st_size for p in root.glob("*/*.kept"))


class Kept:
    """Sound no speech service could take, on disk until its text is written: a file per span
    of time, each chunk an AES-GCM record. `owner` names the meeting's log, so a hub that
    restarts finds the meeting that waits for this text."""

    def __init__(self, folder: Path, key: Path, owner: str, max_bytes: int = 0) -> None:
        self.folder, self.key, self.owner = folder, key, owner
        self._aead: AESGCM | None = None
        self.path: Path | None = None
        self.file: Any = None
        # The kept sound of all calls may not grow past `max_bytes`; 0 means no limit.
        self.max_bytes = max_bytes
        self.full = False
        self._used: int | None = None  # bytes kept, counted again after a span is deleted

    @property
    def aead(self) -> AESGCM:
        if not self._aead:
            self._aead = AESGCM(load_key(self.key))
        return self._aead

    def used(self) -> int:
        return kept_bytes(self.folder.parent)

    def write(self, stream: int, data: bytes) -> bool:
        """False, and nothing written, once the limit is reached."""
        if self.max_bytes:
            if self._used is None:
                self._used = self.used()
            self.full = self._used + len(data) > self.max_bytes
            if self.full:
                return False
        if not self.file:
            self.folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.folder.mkdir(mode=0o700, exist_ok=True)
            (self.folder / "log").write_text(self.owner)
            self.path = self.folder / f"{time.time_ns() // 1_000_000}.kept"
            self.file = os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600), "wb")
        assert self.path
        nonce = os.urandom(12)
        sealed = self.aead.encrypt(nonce, bytes([stream]) + data, self.path.name.encode())
        self.file.write(len(sealed).to_bytes(4, "big") + nonce + sealed)
        self.file.flush()
        if self._used is not None:
            self._used += 16 + len(sealed)
        return True

    def drop(self, path: Path) -> None:
        """A span whose text is written, or that can never have one."""
        path.unlink()
        self._used = None

    def close_span(self) -> None:
        if self.file:
            self.file.close()
            self.file = self.path = None

    def spans(self) -> list[Path]:
        """The spans that are complete, oldest first."""
        found = sorted(self.folder.glob("*.kept"), key=lambda p: int(p.stem))
        return [p for p in found if p != self.path]

    def read(self, path: Path) -> Iterator[bytes]:
        """Each chunk as the stream's byte and its samples. A hub killed in the middle of a
        write leaves a cut last record: it is skipped. Read record by record: an hour of both
        streams is about 230 MB."""
        with path.open("rb") as file:
            while len(head := file.read(16)) == 16:
                size = int.from_bytes(head[:4], "big")
                sealed = file.read(size)
                if len(sealed) < size:
                    return
                yield self.aead.decrypt(head[4:], sealed, path.name.encode())

    def forget(self) -> None:
        self.close_span()
        shutil.rmtree(self.folder, ignore_errors=True)


def started(path: Path) -> datetime:
    return datetime.fromtimestamp(int(path.stem) / 1000)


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
    The choice is made again when a service goes, and every `check_s` while a better one
    may come, so the call never stops because one option went away. The laptop's CPU runs a
    small model that transcribes worse: it is left out until `confirm_cpu`, and while it would
    be the best option left `cpu_ask` is set."""

    def __init__(
        self,
        config: SpeechConfig,
        words: list[str],
        on_phrase: Callable[[dict[str, Any], datetime], Awaitable[None]] | None = None,
        on_trouble: Callable[[str], None] = lambda text: None,
        paused: Callable[[], bool] = lambda: False,
        recorder: Callable[[str], list[str]] = parec,
        machine: Callable[[], Machine] = this_machine,
        on_option: Callable[[str], None] = lambda option: None,
        kept: Kept | None = None,
        on_kept: Callable[[datetime, list[tuple[dict[str, Any], datetime]]], None] = (
            lambda start, phrases: None
        ),
        check_s: float = Settings.speech_check_s,
        on_change: Callable[[], None] = lambda: None,
        always_hq: bool = False,
        on_lost: Callable[[datetime, str], None] = lambda start, why: None,
    ) -> None:
        """`on_change` is told when `cpu_ask` or the kept sound's `full` changes."""
        self.check_s, self.on_change, self.on_lost = check_s, on_change, on_lost
        self.cpu_ok = self.cpu_ask = False
        self.cpu_declined = always_hq
        self.wake = asyncio.Event()
        self.config, self.words = config, words
        self.on_phrase, self.on_trouble, self.paused = on_phrase, on_trouble, paused
        self.recorder, self.machine = recorder, machine
        self.on_option, self.kept, self.on_kept = on_option, kept, on_kept
        self.option = ""
        self.ws: ClientConnection | None = None
        # Each service groups voices on its own: voices of the sessions after the first carry
        # the session's number, so two people never share a name. `live` is the session that
        # takes the call's sound now.
        self.sessions = self.live = 0
        # Each voice's [mean, count] from its session's `ended`, by the voice's name here: a label
        # given after that service stopped still finds the voice. In memory only.
        self.prints: dict[str, list[Any]] = {}
        self.sending: asyncio.Task[bool] | None = None
        self.stopping = False
        self.procs: list[asyncio.subprocess.Process] = []
        self.ended = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.drains: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        self.task = asyncio.create_task(self._run())

    def _options(self) -> list[tuple[str, str]]:
        found = options(self.config, self.machine())
        return [(name, url) for name, url in found if name != LAPTOP_CPU or self.cpu_ok]

    def _ask(self, ask: bool) -> None:
        if ask != self.cpu_ask:
            self.cpu_ask = ask
            self.on_change()

    def confirm_cpu(self) -> None:
        """You accept the small model on the CPU for this call."""
        self.cpu_ok = True
        self._ask(False)
        self.wake.set()

    def decline_cpu(self) -> None:
        """You keep the small model out: the sound waits for the server or a GPU."""
        self.cpu_declined = True
        self._ask(False)

    def _choose(self, option: str) -> None:
        if option != self.option:
            self.option = option
            if self.kept and option != KEEP:
                self.kept.close_span()
            self.on_option(option)

    async def _run(self) -> None:
        streams = {MIC: self.config.mic, OTHERS: self.config.others}
        for device in streams.values():
            proc = await self._record(device)
            if not proc:
                return
            self.procs.append(proc)
        pumps = [
            asyncio.create_task(self._pump(n, device, proc))
            for (n, device), proc in zip(streams.items(), self.procs, strict=True)
        ]
        try:
            while not self.ended.is_set() and not self.stopping:
                found = self._options()
                opened = await self._open(found)
                if opened:
                    self._ask(False)
                    await self._use(found, *opened)
                else:
                    cpu = any(
                        name == LAPTOP_CPU for name, _ in options(self.config, self.machine())
                    )
                    self._ask(cpu and not self.cpu_ok and not self.cpu_declined)
                    self._choose(KEEP if self.kept else OFF)
                    self.wake.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self.wake.wait(), RETRY_S)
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
            self.sessions += 1
            self.live, self.ws = self.sessions, ws
            self._choose(option)
            self.on_trouble("")
            listen = asyncio.create_task(self._listen(ws, datetime.now(), self.live))
            if self.kept and self.kept.spans() and not (self.sending and not self.sending.done()):
                self.sending = asyncio.create_task(self._send_kept(dict(found)[option]))
            while not listen.done():
                await asyncio.wait([listen], timeout=self.check_s)
                if listen.done() or self.stopping:
                    continue
                found = self._options()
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

    async def _kept_text(
        self,
        ws: ClientConnection,
        start: datetime,
        session: int,
        phrases: list[tuple[dict[str, Any], datetime]],
    ) -> bool:
        """The phrases of one kept span as the service writes them; True once it is over."""
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "phrase":
                phrases.append(self._phrase(msg, start, session))
            elif msg.get("type") == "ended":
                self._keep_prints(msg, session)
                return True
        return False

    async def _send_kept(self, url: str) -> bool:
        """Sends each kept span to the service at `url` in a session of its own and hands its
        text to `on_kept`; a span is deleted once its text is there. A span that cannot be
        decrypted (the key was replaced) can never have text: it is deleted and passed to
        `on_lost`. True when none is left."""
        assert self.kept
        # Newest first: what was said last matters most to the call still running.
        for path in reversed(self.kept.spans()):
            opened = await self._open([(KEEP, url)], quiet=True)
            if not opened:
                return False
            ws = opened[1]
            self.sessions += 1
            session, start = self.sessions, started(path)
            phrases: list[tuple[dict[str, Any], datetime]] = []
            # Replies are read while the span is still sent: unread ones would fill the socket
            # on a long span and hold the service.
            receiving = asyncio.create_task(self._kept_text(ws, start, session, phrases))
            try:
                for record in self.kept.read(path):
                    await ws.send(record)
                await ws.send(json.dumps({"type": "end"}))
                if not await receiving:
                    return False
            except (OSError, ConnectionClosed):
                return False
            except InvalidTag:
                self.on_lost(start, "it could not be decrypted with the current key")
                self.kept.drop(path)
                continue
            finally:
                receiving.cancel()
                # Its failure, if any, is the one handled above.
                await asyncio.gather(receiving, return_exceptions=True)
                await ws.close()
            self.on_kept(start, phrases)
            self.kept.drop(path)
        return True

    def kept_count(self) -> int:
        """The kept spans that wait for their text, the one being written included."""
        return len(list(self.kept.folder.glob("*.kept"))) if self.kept else 0

    def forget_kept(self) -> None:
        if self.kept:
            self.kept.forget()

    def has_kept(self) -> bool:
        return bool(self.kept and self.kept.spans())

    async def transcribe_kept(self) -> None:
        """After the call: the kept spans go to the best service as soon as one answers; the
        laptop's CPU only when you confirmed it during the call."""
        if self.sending:
            await asyncio.gather(self.sending, return_exceptions=True)
        while self.has_kept():
            for _, url in self._options():
                if await self._send_kept(url):
                    return
            # No service took it: the laptop's own may have to start (Hub.own_speech_needed).
            self._choose(KEEP)
            await asyncio.sleep(self.check_s)

    def _phrase(
        self, msg: dict[str, Any], since: datetime, session: int
    ) -> tuple[dict[str, Any], datetime]:
        voice = msg.get("voice")
        if session > 1 and isinstance(voice, str) and voice != "me":
            msg["voice"] = f"{voice}/{session}"
        return msg, since + timedelta(seconds=float(msg.get("start") or 0))

    async def _listen(self, ws: ClientConnection, since: datetime, session: int) -> None:
        with contextlib.suppress(OSError, ConnectionClosed):
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "phrase":
                    if self.on_phrase:
                        await self.on_phrase(*self._phrase(msg, since, session))
                elif msg.get("type") == "ended":
                    self._keep_prints(msg, session)
                    if ws is not self.ws:
                        return
                    # The session stays open for the labels you give after the meeting.
                    self.ended.set()
        if ws is self.ws:
            self.ws = None

    async def _record(self, device: str) -> asyncio.subprocess.Process | None:
        try:
            return await asyncio.create_subprocess_exec(
                *self.recorder(device),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            self.on_trouble(f"Cannot record {device}: {exc}")
            return None

    async def _pump(self, stream: int, device: str, proc: asyncio.subprocess.Process) -> None:
        head = bytes([stream])
        wait = RECORDER_RETRY_S
        while True:
            began = time.monotonic()
            assert proc.stdout
            while chunk := await proc.stdout.read(CHUNK):
                ws = self.ws
                # A pause sends silence: nothing said leaves, and the service's clock keeps time.
                data = bytes(len(chunk)) if self.paused() else chunk
                if ws:
                    with contextlib.suppress(ConnectionClosed):  # the session loop reconnects
                        await ws.send(head + data)
                elif self.kept and self.option == KEEP and not self.stopping:
                    was = self.kept.full
                    self.kept.write(stream, data)
                    if self.kept.full != was:
                        self.on_change()
            if self.stopping:
                return
            # parec ended on its own (the sound server restarted, the device went away): it is
            # started again, sooner after a long run, and the page says why the stream paused.
            code = await proc.wait()
            what = "microphone" if stream == MIC else "speakers' sound"
            self.on_trouble(f"The recorder of the {what} stopped (exit code {code}); restarting.")
            wait = RECORDER_RETRY_S if time.monotonic() - began > RECORDER_UP_S else wait
            await asyncio.sleep(wait)
            wait = min(wait * 2, RECORDER_RETRY_MAX_S)
            if self.stopping:
                return
            again = await self._record(device)
            if again and self.stopping:
                again.terminate()
                await again.wait()
                return
            if again:
                self.procs[self.procs.index(proc)] = proc = again

    def knows(self, voice: str) -> bool:
        """Whether a label for `voice` can still reach a service."""
        _, _, session = voice.partition("/")
        return bool(self.ws and int(session or 1) == self.live) or voice in self.prints

    async def label(self, voice: str, name: str) -> bool:
        """True once a service took the label: the one that still holds the voice's group, or
        else the first that answers, given the voice's print. False when none answers."""
        base, _, session = voice.partition("/")
        msg: dict[str, Any] = {"type": "label", "voice": base, "name": name}
        if self.ws and int(session or 1) == self.live:
            with contextlib.suppress(OSError, ConnectionClosed):
                await self.ws.send(json.dumps(msg))
                return True
        msg["print"] = self.prints.get(voice)
        for _, url in self._options():
            opened = await self._open([(KEEP, url)], quiet=True)
            if not opened:
                continue
            async with opened[1] as ws:
                with contextlib.suppress(OSError, ConnectionClosed, TimeoutError):
                    await ws.send(json.dumps(msg))
                    async with asyncio.timeout(OPEN_S):
                        async for raw in ws:
                            if json.loads(raw).get("type") == "labelled":
                                return True
        return False

    def _keep_prints(self, msg: dict[str, Any], session: int) -> None:
        voices = msg.get("voices")
        for voice, print_ in voices.items() if isinstance(voices, dict) else ():
            self.prints[f"{voice}/{session}" if session > 1 else voice] = print_

    async def stop(self) -> None:
        """Stops recording, then waits for the phrases still being worked on."""
        self.stopping = True
        for proc in self.procs:
            if proc.returncode is None:
                proc.terminate()
                await proc.wait()
        if self.kept:
            self.kept.close_span()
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
        tasks = [t for t in (self.task, self.sending, *self.drains) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.ws:
            await self.ws.close()

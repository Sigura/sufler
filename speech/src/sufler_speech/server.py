"""The service the hub streams a meeting's sound to.

Protocol, over one WebSocket per meeting:
- hub: {"hello": "hub", "token": "...", "languages": ["en", "ru"], "words": [...]}
- hub: binary frames, the first byte the stream (0 = your microphone, 1 = the others), then
  16 kHz mono signed 16-bit little-endian samples
- service: {"type": "phrase", "stream": "me" | "others", "voice": "v2", "suggest": "Anna" | null,
  "text": "...", "lang": "en", "start": 12.3, "end": 15.1}, seconds since the stream began
- hub: {"type": "label", "voice": "v2", "name": "Anna"} keeps the label for later meetings;
  with "print": [mean, count] from an earlier session's "ended", in any session;
  {"type": "forget", "name": "Anna"} drops it
- hub: {"type": "end"}; the service sends the phrases still being worked, then
  {"type": "ended", "voices": {"v2": [mean, count]}}, each voice's print, which the hub keeps
  in memory for labels given after this service stopped; labels are still taken until the hub
  closes the socket
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import struct
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from .engine import FRAME, RATE, Engine
from .voices import JOIN_ABOVE, Groups, Labels, cosine

SPEECH_ABOVE = 0.5
END_SILENCE_S = 0.6
PRE_ROLL_S = 0.3
MIN_PIECE_S = 0.3
# Unbroken speech is cut near this mark, so the text does not wait for a long phrase.
LONG_PIECE_S = 6.0
# The cut looks this far to either side of the mark for the frame least likely to be speech.
CUT_WINDOW_S = 1.0
# Shorter pieces give unreliable voice embeddings: they keep the voice heard last.
EMBED_MIN_S = 1.0
# A piece of the others this long is checked, in windows of EMBED_MIN_S, for a second voice.
TURN_MIN_S = 2 * EMBED_MIN_S
STREAMS = {0: "me", 1: "others"}
# In a call of several languages, a voice whose language whisper found this sure keeps it for
# its next RECHECK pieces: whisper's language check is a pass of its encoder of its own.
SURE_LANGUAGE = 0.8
RECHECK = 3
TOKEN_ENV = "SUFLER_SPEECH_TOKEN"
FRAME_BYTES = FRAME * 2


@dataclass
class Piece:
    stream: str
    pcm: bytes
    start: float
    end: float


@dataclass
class Cutter:
    """Cuts one stream into speech pieces at the pauses."""

    stream: str
    chance: Callable[[bytes], float]
    buffer: bytearray = field(default_factory=bytearray)
    piece: bytearray = field(default_factory=bytearray)
    pre: bytearray = field(default_factory=bytearray)
    samples: int = 0
    start: float = 0.0
    silence: int = 0
    voiced: int = 0
    # Per frame of the piece: where it ends in the piece, in bytes, and its chance of speech.
    frames: list[tuple[int, float]] = field(default_factory=list)

    def feed(self, data: bytes) -> list[Piece]:
        self.buffer += data
        out: list[Piece] = []
        while len(self.buffer) >= FRAME_BYTES:
            frame = bytes(self.buffer[:FRAME_BYTES])
            del self.buffer[:FRAME_BYTES]
            self.samples += FRAME
            chance = self.chance(frame)
            speech = chance > SPEECH_ABOVE
            if not self.piece:
                self.pre += frame
                del self.pre[: max(0, len(self.pre) - int(PRE_ROLL_S * RATE) * 2)]
                if speech:
                    self.piece, self.pre = bytearray(self.pre), bytearray()
                    self.start = self.samples / RATE - len(self.piece) / 2 / RATE
                    self.silence, self.voiced = 0, FRAME
                    self.frames = [(len(self.piece), chance)]
                continue
            self.piece += frame
            self.frames.append((len(self.piece), chance))
            self.silence = 0 if speech else self.silence + FRAME
            self.voiced += FRAME if speech else 0
            if self.silence / RATE >= END_SILENCE_S:
                piece = self.cut()
            elif len(self.piece) / 2 / RATE >= LONG_PIECE_S + CUT_WINDOW_S:
                piece = self.cut(self.quietest())
            else:
                continue
            if piece:
                out.append(piece)
        return out

    def quietest(self) -> int:
        """Where the frame least likely to be speech ends, among those around the mark; of equally
        quiet frames, the nearest to the mark."""
        mark, window = int(LONG_PIECE_S * RATE) * 2, int(CUT_WINDOW_S * RATE) * 2
        near = [(c, abs(end - mark), end) for end, c in self.frames if abs(end - mark) <= window]
        return min(near)[2]

    def cut(self, at: int | None = None) -> Piece | None:
        """The piece up to byte `at`, or all of it; what is after `at` starts the next piece."""
        at = len(self.piece) if at is None else at
        pcm, self.piece = bytes(self.piece[:at]), self.piece[at:]
        self.frames = [(end - at, c) for end, c in self.frames if end > at]
        rest = sum(FRAME for _, c in self.frames if c > SPEECH_ABOVE)
        voiced, self.voiced = self.voiced - rest, rest
        start, end = self.start, (self.samples - len(self.piece) // 2) / RATE
        self.start = end
        # Pre-roll and the closing pause do not count: a cough is not a phrase.
        if voiced / RATE < MIN_PIECE_S:
            return None
        return Piece(self.stream, pcm, round(start, 2), round(end, 2))


def _quietest(pcm: bytes, around: int, reach: int) -> int:
    """Where the frame with the least energy ends, of those within `reach` bytes of `around`; of
    equally quiet frames, the nearest to `around`."""
    near = []
    for end in range(FRAME_BYTES, len(pcm) + 1, FRAME_BYTES):
        if abs(end - around) <= reach:
            energy = sum(s * s for (s,) in struct.iter_unpack("<h", pcm[end - FRAME_BYTES : end]))
            near.append((energy, abs(end - around), end))
    return min(near)[2] if near else around


class Session:
    """One meeting: pieces are worked in the order they were cut, one at a time."""

    def __init__(self, engine: Engine, labels: Labels, languages: list[str], words: list[str]):
        self.engine, self.labels = engine, labels
        self.languages, self.words = languages or ["en"], words
        self.cutters = {n: Cutter(name, engine.new_vad()) for n, name in STREAMS.items()}
        self.groups = Groups()
        # voice -> its language and the pieces transcribed in it since it was last checked
        self.known: dict[str, tuple[str, int]] = {}
        self.queue: asyncio.Queue[Piece | None] = asyncio.Queue()

    def feed(self, data: bytes) -> None:
        cutter = self.cutters.get(data[0]) if data else None
        if cutter:
            for piece in cutter.feed(data[1:]):
                self.queue.put_nowait(piece)

    def close(self) -> None:
        for cutter in self.cutters.values():
            piece = cutter.cut()
            if piece:
                self.queue.put_nowait(piece)
        self.queue.put_nowait(None)

    async def work(self, send: Callable[[dict[str, Any]], Any]) -> None:
        while (piece := await self.queue.get()) is not None:
            for part, vector in await self.turns(piece):
                phrase = await self.phrase(part, vector)
                if phrase:
                    await send(phrase)

    async def turns(self, piece: Piece) -> list[tuple[Piece, list[float] | None]]:
        """A piece of the others cut where the voice changes, each part with the mean vector of
        its windows: a fast turn has no pause long enough to end the piece."""
        if piece.stream != "others" or piece.end - piece.start < TURN_MIN_S:
            return [(piece, None)]
        size = int(EMBED_MIN_S * RATE) * 2
        count = len(piece.pcm) // size
        # The last window takes the rest, so every sample is heard.
        windows = [piece.pcm[n * size : (n + 1) * size] for n in range(count - 1)]
        windows.append(piece.pcm[(count - 1) * size :])
        vectors = [await asyncio.to_thread(self.engine.embed, w) for w in windows]
        turns = [n for n in range(1, count) if cosine(vectors[n - 1], vectors[n]) <= JOIN_ABOVE]
        if not turns:
            return [(piece, None)]
        # A turn is cut at the quietest frame within half a window of where the voices meet.
        cuts = [0, *(_quietest(piece.pcm, n * size, size // 2) for n in turns), len(piece.pcm)]
        firsts = [0, *turns, count]
        parts: list[tuple[Piece, list[float] | None]] = []
        for k in range(len(turns) + 1):
            group = vectors[firsts[k] : firsts[k + 1]]
            mean = [sum(column) / len(group) for column in zip(*group, strict=True)]
            start = piece.start + cuts[k] / 2 / RATE
            end = piece.end if k == len(turns) else piece.start + cuts[k + 1] / 2 / RATE
            pcm = piece.pcm[cuts[k] : cuts[k + 1]]
            parts.append((Piece(piece.stream, pcm, round(start, 2), round(end, 2)), mean))
        return parts

    async def phrase(
        self, piece: Piece, vector: list[float] | None = None
    ) -> dict[str, Any] | None:
        others = piece.stream == "others"
        if (
            others
            and vector is None
            and (piece.end - piece.start >= EMBED_MIN_S or not self.groups.last)
        ):
            vector = await asyncio.to_thread(self.engine.embed, piece.pcm)
        # The voice it will join, if any: a piece with no text joins none.
        near = (
            "me"
            if not others
            else self.groups.nearest(vector)
            if vector is not None
            else self.groups.last
        )
        languages, detected = self.languages, None
        known = self.known.get(near or "")
        reused = known if len(languages) > 1 and near and known and known[1] < RECHECK else None
        if reused:
            languages = [reused[0]]
        elif len(languages) > 1:
            detected = await asyncio.to_thread(self.engine.detect, piece.pcm, languages)
            languages = [detected[0]]
        text, lang = await asyncio.to_thread(
            self.engine.transcribe, piece.pcm, languages, self.words
        )
        if not text:
            return None
        if reused and near:
            # Only a piece with words counts: coughs would use up the recheck unheard.
            self.known[near] = (reused[0], reused[1] + 1)
        voice, suggest = "me", None
        if others:
            voice = self.groups.assign(vector) if vector is not None else self.groups.last or ""
            suggest = self.labels.suggest(self.groups.means[voice][0])
        if detected and detected[1] >= SURE_LANGUAGE:
            self.known[voice] = (detected[0], 0)
        elif detected:
            self.known.pop(voice, None)
        return {
            "type": "phrase",
            "stream": piece.stream,
            "voice": voice,
            "suggest": suggest,
            "text": text,
            "lang": lang,
            "start": piece.start,
            "end": piece.end,
        }

    def label(self, voice: str, name: str, print_: Any = None) -> bool:
        """`print_` is the voice's [mean, count] from an earlier session's `ended`, for a voice
        this session never heard."""
        group = self.groups.means.get(voice)
        if not group and isinstance(print_, list) and len(print_) == 2:
            mean, count = print_
            if isinstance(mean, list) and mean and isinstance(count, int) and count > 0:
                group = ([float(x) for x in mean], count)
        if not group or not name:
            return False
        self.labels.give(name, *group)
        return True


class Service:
    def __init__(self, engine: Engine, labels: Labels, token: str) -> None:
        self.engine, self.labels, self.token = engine, labels, token

    async def handle(self, ws: ServerConnection) -> None:
        try:
            hello = json.loads(await ws.recv())
        except (ConnectionClosed, ValueError):
            return
        if not isinstance(hello, dict) or hello.get("hello") != "hub":
            return
        if self.token and not hmac.compare_digest(str(hello.get("token", "")), self.token):
            await ws.close(4001, "wrong token")
            return
        session = Session(
            self.engine,
            self.labels,
            [str(x) for x in hello.get("languages", [])],
            [str(x) for x in hello.get("words", [])][:200],
        )

        async def send(message: dict[str, Any]) -> None:
            await ws.send(json.dumps(message, ensure_ascii=False))

        worker = asyncio.create_task(session.work(send))

        # A model that fails (out of GPU memory, say) would leave the socket open and deaf: the
        # hub would wait for text forever. Closed, the hub connects again.
        async def watch() -> None:
            try:
                await worker
            except Exception:
                traceback.print_exc()
                await ws.close(1011, "the speech models failed")

        watcher = asyncio.create_task(watch())
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    if not worker.done():
                        session.feed(message)
                    continue
                msg = json.loads(message)
                if msg.get("type") == "end" and not worker.done():
                    # The meeting ended: the last pieces are still worked and sent. The voice
                    # groups stay until the hub closes, for labels given after the meeting.
                    session.close()
                    await worker
                    voices = {v: [m, n] for v, (m, n) in session.groups.means.items()}
                    await send({"type": "ended", "voices": voices})
                    continue
                if msg.get("type") == "label":
                    name = str(msg.get("name", "")).strip()
                    ok = session.label(str(msg.get("voice")), name, msg.get("print"))
                    await send({"type": "labelled", "voice": msg.get("voice"), "ok": ok})
                elif msg.get("type") == "forget":
                    ok = self.labels.forget(str(msg.get("name", "")))
                    await send({"type": "forgotten", "name": msg.get("name"), "ok": ok})
        except ConnectionClosed:
            pass
        # Gone without "end": nobody is left to receive what is queued.
        worker.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="sufler-speech", description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to serve your network")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--whisper", default="large-v3", help="faster-whisper model")
    parser.add_argument("--device", default="cuda", help="cuda, cuda:1 or cpu")
    parser.add_argument(
        "--russian", choices=("gigaam", "whisper"), default="gigaam", help="model for Russian"
    )
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "sufler-speech"
    parser.add_argument("--data", type=Path, default=data, help="labels and model cache")
    args = parser.parse_args()
    token = os.environ.get(TOKEN_ENV, "")
    if args.host not in ("127.0.0.1", "localhost") and not token:
        parser.error(f"serving the network needs a token in {TOKEN_ENV}")
    from .engine import Models

    print("Loading the models...", flush=True)
    service = Service(
        Models(args.whisper, args.device, args.data, args.russian),
        Labels(args.data / "labels.json"),
        token,
    )

    async def run() -> None:
        async with serve(service.handle, args.host, args.port, max_size=2**20):
            print(f"sufler-speech listens on ws://{args.host}:{args.port}", flush=True)
            await asyncio.Future()

    asyncio.run(run())

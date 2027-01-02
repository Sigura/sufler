from __future__ import annotations

import asyncio
import itertools
import json
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from sufler_speech.engine import FRAME, RATE
from sufler_speech.server import RECHECK, Cutter, Piece, Service, Session
from sufler_speech.voices import Groups, Labels

LOUD, QUIET = 1000, 0


def tone(seconds: float, level: int) -> bytes:
    """Samples whose first value tells the fake detector speech from silence, and whose second
    names the voice for the fake embedder."""
    return struct.pack("<h", level) * int(seconds * RATE)


class Fake:
    """Stands in for the models: speech is a loud frame, the voice is the sample value."""

    def __init__(self, sure: float = 1.0) -> None:
        self.texts: list[str] = []
        self.sure = sure  # how sure the fake language check is
        self.checked = 0

    def detect(self, pcm: bytes, languages: list[str]) -> tuple[str, float]:
        self.checked += 1
        return languages[0], self.sure

    def new_vad(self) -> Callable[[bytes], float]:
        return lambda frame: 1.0 if struct.unpack_from("<h", frame)[0] else 0.0

    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        level = struct.unpack_from("<h", pcm, len(pcm) // 2 // 2 * 2)[0]
        return f"said at {level}", languages[0]

    def embed(self, pcm: bytes) -> list[float]:
        level = struct.unpack_from("<h", pcm, len(pcm) // 2 // 2 * 2)[0]
        return [1.0, 0.0] if level < 2000 else [0.0, 1.0]


def test_pieces_are_cut_at_pauses_with_their_times() -> None:
    cutter = Cutter("others", Fake().new_vad())
    pieces = cutter.feed(tone(1.0, QUIET) + tone(2.0, LOUD) + tone(1.0, QUIET))
    assert len(pieces) == 1
    piece = pieces[0]
    assert 0.65 < piece.start < 0.8  # the pre-roll keeps the first syllable
    assert abs(piece.end - 3.6) < 0.05  # cut after 0.6 s of silence
    assert cutter.feed(tone(0.1, LOUD) + tone(1.0, QUIET)) == []  # too short to be speech


def test_a_long_monologue_is_cut_every_6_seconds() -> None:
    # Every sample differs from its neighbours, so a lost or doubled one shows.
    sound = b"".join(struct.pack("<h", n % 1000 + 1) for n in range(31 * RATE))
    cutter = Cutter("others", Fake().new_vad())
    pieces = cutter.feed(sound)
    assert [round(p.end - p.start) for p in pieces] == [6, 6, 6, 6, 6]
    assert all(a.end == b.start for a, b in itertools.pairwise(pieces))
    assert b"".join(p.pcm for p in pieces) + bytes(cutter.piece + cutter.buffer) == sound


def test_a_long_piece_is_cut_at_the_quietest_frame_near_6_seconds() -> None:
    # Unbroken speech whose weakest frame ends at 6.59 s, after the 6 s mark.
    weak = 205
    frames = [tone(FRAME / RATE, 600 if n == weak else LOUD) for n in range(250)]
    cutter = Cutter("others", lambda frame: struct.unpack_from("<h", frame)[0] / 1000)
    (piece,) = cutter.feed(b"".join(frames))
    assert piece.pcm == b"".join(frames[: weak + 1])
    assert (piece.start, piece.end) == (0.0, 6.59)
    assert bytes(cutter.piece) == b"".join(frames[weak + 1 :])  # the rest goes on


def test_voices_are_grouped_and_a_label_comes_back_as_a_suggestion(tmp_path: Path) -> None:
    groups = Groups()
    assert [groups.assign(v) for v in ([1, 0], [0.9, 0.1], [0, 1])] == ["v1", "v1", "v2"]
    labels = Labels(tmp_path / "labels.json")
    labels.give("Anna", *groups.means["v2"])
    again = Labels(tmp_path / "labels.json")
    assert again.suggest([0.1, 0.9]) == "Anna"
    assert again.suggest([1, 0]) is None
    assert (tmp_path / "labels.json").stat().st_mode & 0o777 == 0o600
    assert again.forget("Anna") and Labels(tmp_path / "labels.json").items == {}


async def _run(tmp_path: Path, token: str, frames: list[bytes], hello: dict[str, Any]) -> list[Any]:
    service = Service(Fake(), Labels(tmp_path / "labels.json"), token)
    got: list[Any] = []

    async def until(kind: str, count: int) -> None:
        async with asyncio.timeout(2):
            while len([m for m in got if m["type"] == kind]) < count:
                got.append(json.loads(await ws.recv()))

    async with serve(service.handle, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}") as ws:
            try:
                await ws.send(json.dumps(hello))
                for frame in frames:
                    await ws.send(frame)
                await until("phrase", len(frames))
                await ws.send(json.dumps({"type": "label", "voice": "v1", "name": "Anna"}))
                await until("labelled", 1)
            except ConnectionClosed as exc:
                got.append({"closed": exc.rcvd.code if exc.rcvd else None})
    return got


def test_the_service_sends_phrases_by_stream_and_voice(tmp_path: Path) -> None:
    me = b"\x00" + tone(1.5, 500) + tone(1, QUIET)
    anna = b"\x01" + tone(2, 1000) + tone(1, QUIET)
    boris = b"\x01" + tone(2, 3000) + tone(1, QUIET)
    hello = {"hello": "hub", "token": "t", "languages": ["ru", "en"]}
    got = asyncio.run(_run(tmp_path, "t", [me, anna, boris], hello))
    phrases = [
        (m["stream"], m["voice"], m["text"], m["lang"]) for m in got if m["type"] == "phrase"
    ]
    assert phrases == [
        ("me", "me", "said at 500", "ru"),
        ("others", "v1", "said at 1000", "ru"),
        ("others", "v2", "said at 3000", "ru"),
    ]
    assert got[-1] == {"type": "labelled", "voice": "v1", "ok": True}
    assert "Anna" in Labels(tmp_path / "labels.json").items


def test_a_fast_turn_inside_one_piece_is_split_by_voice(tmp_path: Path) -> None:
    # Boris answers after 0.2 s, too short a pause to end the piece.
    turn = b"\x01" + tone(2, 1000) + tone(0.2, QUIET) + tone(2, 3000) + tone(1, QUIET)
    hello = {"hello": "hub", "languages": ["en"]}
    got = asyncio.run(_run(tmp_path, "", [turn, b"\x01" + tone(0.1, QUIET)], hello))
    phrases = [(m["voice"], m["text"], m["start"], m["end"]) for m in got if m["type"] == "phrase"]
    assert [p[:2] for p in phrases] == [("v1", "said at 1000"), ("v2", "said at 3000")]
    (_, _, start, cut), (_, _, then, end) = phrases
    # The cut falls in the pause, and the two parts cover the piece.
    assert start == 0.0 and 2.0 <= cut == then <= 2.2 and abs(end - 4.8) < 0.05


def test_a_wrong_token_gets_nothing(tmp_path: Path) -> None:
    frames = [b"\x01" + tone(2, 1000) + tone(1, QUIET)]
    got = asyncio.run(_run(tmp_path, "secret", frames, {"hello": "hub", "token": "nope"}))
    assert got == [{"closed": 4001}]


async def _end(tmp_path: Path, frames: list[bytes]) -> list[Any]:
    service = Service(Fake(), Labels(tmp_path / "labels.json"), "")
    got: list[Any] = []
    async with serve(service.handle, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}") as ws:
            await ws.send(json.dumps({"hello": "hub"}))
            for frame in frames:
                await ws.send(frame)
            await ws.send(json.dumps({"type": "end"}))
            async with asyncio.timeout(2):
                while not got or got[-1]["type"] != "ended":
                    got.append(json.loads(await ws.recv()))
                # The voice groups stay for a label given in the view after the meeting.
                await ws.send(json.dumps({"type": "label", "voice": "v1", "name": "Anna"}))
                got.append(json.loads(await ws.recv()))
    return got


class Broken(Fake):
    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        raise RuntimeError("CUDA out of memory")


def test_a_model_that_fails_closes_the_socket(tmp_path: Path) -> None:
    """Left open, the socket would take sound and never answer: the hub waits for text forever."""

    async def run() -> int | None:
        service = Service(Broken(), Labels(tmp_path / "labels.json"), "")
        async with serve(service.handle, "127.0.0.1", 0) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"hello": "hub"}))
                await ws.send(b"\x01" + tone(2, 1000) + tone(1, QUIET))
                try:
                    async with asyncio.timeout(2):
                        await ws.recv()
                except ConnectionClosed as exc:
                    return exc.rcvd.code if exc.rcvd else None
        return None

    assert asyncio.run(run()) == 1011


def test_end_sends_the_phrase_still_being_said(tmp_path: Path) -> None:
    got = asyncio.run(_end(tmp_path, [b"\x01" + tone(2, 1000)]))
    assert [m["type"] for m in got] == ["phrase", "ended", "labelled"]
    assert got[0]["lang"] == "en"
    assert got[-1] == {"type": "labelled", "voice": "v1", "ok": True}
    assert "Anna" in Labels(tmp_path / "labels.json").items


def test_end_after_a_pause_sends_no_phrase_twice(tmp_path: Path) -> None:
    got = asyncio.run(_end(tmp_path, [b"\x01" + tone(2, 1000) + tone(2, QUIET)]))
    assert [m["type"] for m in got] == ["phrase", "ended", "labelled"]


def test_a_voice_sure_of_its_language_is_checked_again_only_every_few_pieces(
    tmp_path: Path,
) -> None:
    async def check_count(engine: Fake, pieces: int) -> int:
        session = Session(engine, Labels(tmp_path / "labels.json"), ["ru", "en"], [])
        for n in range(pieces):
            phrase = await session.phrase(Piece("others", tone(1.5, 1000), n * 2.0, n * 2 + 1.5))
            assert phrase and phrase["lang"] == "ru" and phrase["voice"] == "v1"
        return engine.checked

    # Checked at the first piece, kept for the next RECHECK, checked again at the fifth.
    assert asyncio.run(check_count(Fake(), RECHECK + 2)) == 2
    assert asyncio.run(check_count(Fake(sure=0.5), RECHECK + 2)) == RECHECK + 2


class Coughs(Fake):
    """Every second piece has no words."""

    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        self.texts.append("")
        return (
            ("", languages[0])
            if len(self.texts) % 2 == 0
            else super().transcribe(pcm, languages, words)
        )


def test_a_piece_without_words_does_not_use_up_the_known_language(tmp_path: Path) -> None:
    async def run() -> int:
        engine = Coughs()
        session = Session(engine, Labels(tmp_path / "labels.json"), ["ru", "en"], [])
        for n in range(2 * RECHECK + 1):
            await session.phrase(Piece("others", tone(1.5, 1000), n * 2.0, n * 2 + 1.5))
        return engine.checked

    # The first piece is checked; the RECHECK pieces with words after it keep its language.
    assert asyncio.run(run()) == 1


def test_a_voice_print_from_ended_names_the_voice_in_a_later_session(tmp_path: Path) -> None:
    """The service that heard the voice may have stopped: its print comes back with the label."""

    async def run() -> tuple[Any, Any]:
        service = Service(Fake(), Labels(tmp_path / "labels.json"), "")
        async with serve(service.handle, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
            async with connect(url) as ws:
                await ws.send(json.dumps({"hello": "hub"}))
                await ws.send(b"\x01" + tone(2, 1000))
                await ws.send(json.dumps({"type": "end"}))
                async with asyncio.timeout(2):
                    while (ended := json.loads(await ws.recv()))["type"] != "ended":
                        pass
            async with connect(url) as ws:
                await ws.send(json.dumps({"hello": "hub"}))
                label = {"type": "label", "voice": "v1", "name": "Anna"}
                await ws.send(json.dumps(label | {"print": ended["voices"]["v1"]}))
                async with asyncio.timeout(2):
                    return ended, json.loads(await ws.recv())

    ended, labelled = asyncio.run(run())
    assert ended["voices"] == {"v1": [[1.0, 0.0], 1]}
    assert labelled == {"type": "labelled", "voice": "v1", "ok": True}
    assert "Anna" in Labels(tmp_path / "labels.json").items

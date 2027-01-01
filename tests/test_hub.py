from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import LOCAL, OUTSIDE, Script, batched, make_config, say, stamp, until
from websockets.asyncio.client import ClientConnection, connect
from websockets.asyncio.server import Server, serve
from websockets.exceptions import InvalidStatus
from websockets.typing import Origin

from sufler import board, brief, cli, gathered, writer
from sufler import config as config_module
from sufler import meeting as meeting_module
from sufler import sound as sound_module
from sufler.config import (
    Config,
    ConfigError,
    Machine,
    Profile,
    ProviderConfig,
    Settings,
    SpeechConfig,
)
from sufler.events import read_log
from sufler.hub import Hub
from sufler.kb import KB, Scope, index
from sufler.meeting import Meeting
from sufler.provider import Gate
from sufler.replay import replay, score
from sufler.report import numbers
from sufler.wire import ProviderError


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
                await ws.send(json.dumps({"type": "ended"}))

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

    def last_state(self) -> dict[str, Any]:
        return [m for m in self.messages if m["type"] == "state"][-1]


async def test_the_page_sees_the_outline_after_each_change_not_before_it(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Sync", agenda="Release\nBudget")
        await rig.say("Let us start with the release.")

        def titles() -> list[str]:
            views = [m["sections"] for m in rig.messages if m["type"] == "outline_view"]
            return [s["title"] for s in views[-1]]

        await rig.send(rig.page, type="action", name="new_section")
        await until(lambda: "New section" in titles())
        await rig.send(rig.page, type="action", name="undo_section")
        await until(lambda: "New section" not in titles())
        assert {"Release", "Budget"} <= set(titles())


async def test_cap_06_listens_only_between_start_and_stop(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        first = await rig.wait("state")
        assert not first["listening"] and first["sound"]
        assert rig.speech.ws is None  # nothing is recorded or sent before you start
        await rig.start(title="Mobile sync", agenda="- Release\n- Budget")
        assert rig.last_state()["listening"] and rig.last_state()["profile"] == "company"  # win-08
        assert rig.last_state()["title"] == "Mobile sync"
        await rig.say("We ship on Friday. Artur, is the rollback ready?")
        await rig.say("Yes, it is a feature flag.", voice="me", start=3)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        assert rig.hub.meeting is None and not rig.last_state()["listening"]
        assert rig.hub.sound is None

        # kb-06: the files come from the event log, in a local folder.
        folder = Path(done["folder"])
        assert folder.is_relative_to(config.kb / "meetings")
        transcript = (folder / "transcript.md").read_text()
        assert "**Person 1**: We ship on Friday." in transcript
        assert "**You**: Yes, it is a feature flag." in transcript
        assert "Line one" in (folder / "summary.md").read_text()
        assert "(not discussed)" in (folder / "outline.md").read_text()
        assert not list(folder.glob("*.wav")) and not list(folder.glob("*.ogg"))
        alerts = [m for m in rig.messages if m["type"] == "alert"]
        assert [a["text"] for a in alerts] == ["Artur, is the rollback ready?"]  # cap-05


async def test_a_stored_call_is_searchable_once_you_built_the_index(
    tmp_path: Path, config: Config, script: Script
) -> None:
    index.update(config.kb)  # `sufler index` ran once, with no embedding model
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Mobile sync")
        await rig.say("We ship the rollback flag on Friday.")
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
        await asyncio.gather(*rig.hub.indexing)
    found = KB(config.kb, Scope("company", "")).search("rollback flag")
    assert any(h.path.startswith("meetings/") for h in found)


async def test_a_call_that_ended_never_logs_into_the_next_one(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="First")
        first = rig.hub.gate
        assert first is not None
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
        await rig.start(title="Second")
        second = rig.hub.meeting
        assert second is not None and second.header["title"] == "Second"
        # A late call of the first one, as when its kept sound gets its text and files later.
        first._log_call(stage="summary", provider="late", model="m")
        calls = [e for e in read_log(second.log.path) if e["type"] == "call"]
        assert not [c for c in calls if c.get("provider") == "late"]


async def test_your_own_name_in_your_own_speech_raises_no_alert(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.say("This is Artur speaking.", voice="me")
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
        assert [m for m in rig.messages if m["type"] == "alert"] == []


async def test_kb_06_summary_is_written_with_no_model_in_reach(
    tmp_path: Path, script: Script
) -> None:
    config = make_config(tmp_path, company=())
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.say("We ship on Friday.")
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        assert "- Opening" in Path(done["folder"], "summary.md").read_text()
        assert script.calls == []


async def test_cap_03_private_leaves_no_file_and_calls_local_only(
    tmp_path: Path, script: Script
) -> None:
    config = make_config(tmp_path, company=(OUTSIDE, LOCAL))
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.say("We ship on Friday.")
        await until(
            lambda: ("outside", "keeper") in script.calls
        )  # the keeper asks the company provider
        assert ("outside", "keeper") in script.calls
        await rig.send(rig.page, type="action", name="private")
        before = len(script.calls)
        await rig.say("This part is private.", start=4)
        await rig.send(rig.page, type="label_voice", voice="v1", name="Anna")
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
        assert {name for name, _ in script.calls[before:]} == {"local"}
        assert not any(m.get("type") == "label" for m in rig.speech.texts)
        await rig.send(rig.page, type="label_voice", voice="v1", name="Boris")  # no person file
        left = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert left == []


async def test_cap_03_a_running_call_does_not_reach_the_next_outside_provider(
    tmp_path: Path, script: Script
) -> None:
    second = ProviderConfig("outside2", "https://api2.example.com", "m")
    config = make_config(tmp_path, company=(OUTSIDE, second))
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        gate = rig.hub.gate
        assert gate
        called: list[str] = []

        def first_fails_after_private(provider: ProviderConfig, system: str, material: str):
            called.append(provider.name)
            rig.hub.make_private()
            raise ProviderError(f"{provider.name} timed out")

        gate._chat = first_fails_after_private
        assert await gate.chat("keeper", "", "text") is None
        assert called == ["outside"]


async def test_socket_refuses_other_sites(tmp_path: Path, config: Config, script: Script) -> None:
    async with Rig(tmp_path, config, script) as rig:
        with pytest.raises(InvalidStatus):
            await rig.client("https://evil.example", "page")
        with pytest.raises(InvalidStatus):
            await connect(
                f"ws://127.0.0.1:{rig.port}",
                origin=Origin(f"http://evil.example:{rig.port}"),
                additional_headers={"Host": f"evil.example:{rig.port}"},
            )


async def test_arch_02_killed_hub_continues_from_the_log(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.say("We ship on Friday.")
        await rig.say("The rollback is a flag.", start=3)
        assert rig.hub.meeting
        log = rig.hub.meeting.log.path
    # Killed: no `end` event, and the last line cut in the middle of a write.
    with log.open("a") as f:
        f.write('{"t":"12:00:00.0","type":"phr')
    async with Rig(tmp_path, config, script) as rig:
        assert rig.hub.meeting is not None
        # The recovered meeting listens again by itself.
        await asyncio.wait_for(rig.speech.connected.wait(), 2)
        await rig.say("And then we rest.", start=1)
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    phrases = [e for e in read_log(log) if e["type"] == "phrase"]
    assert [p["text"] for p in phrases] == [
        "We ship on Friday.",
        "The rollback is a flag.",
        "And then we rest.",
    ]
    assert [p["id"] for p in phrases] == [1, 2, 3]


async def test_arch_01_replay_gives_the_same_outline_and_marks(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    script.keeper = [
        {"op": "append"},
        {"op": "append"},
        {"op": "new", "title": "Rollback", "marks": [{"phrase": 3, "mark": "question_to_me"}]},
        {"op": "sub", "title": "Feature flag"},
        {"op": "append", "marks": [{"phrase": 5, "mark": "decision"}]},
    ]
    for i, text in enumerate(
        [
            "Hello all",
            "Release is on Friday",
            "Next topic: what is the rollback plan?",
            "A feature flag",
            "We go with the flag",
        ]
    ):
        await say(meeting, i * 4, text)
    meeting.action("new_section", "12:00:22.0")
    await say(meeting, 24, "Something else")
    await meeting.finish()
    events = read_log(meeting.log.path)
    calls = len(script.calls)

    again = await replay(events, tmp_path / "replayed.jsonl", config)
    assert again.gate is None and len(script.calls) == calls
    assert again.outline.view() == meeting.outline.view()
    assert again.marks == meeting.marks
    assert read_log(tmp_path / "replayed.jsonl") == events

    result = score(events, {"boundaries": [3, 6], "questions": [3]})
    assert result["boundaries_found"] == 2 and result["boundaries_false"] == 1
    assert result["questions_found"] == 1 and result["questions_missed"] == []


async def test_a_replay_at_speed_never_waits_for_a_step_back_in_time(
    meeting: Meeting, config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await say(meeting, 0, "Hello")
    meeting.action("new_section", stamp(4))
    # A phrase is stamped with its start: here 2 s before the section event logged before it.
    await say(meeting, 2, "Release is on Friday")
    await say(meeting, 6, "Rollback plan")
    await meeting.finish(stamp(8))
    events = read_log(meeting.log.path)
    # The header and the model calls have the time of the test run.
    events = [events[0] | {"t": stamp(0)}] + [e for e in events if e["t"].startswith("12:00:")]
    again = await replay(events, tmp_path / "fast.jsonl", config, phrases_only=True)
    assert again.ended and read_log(tmp_path / "fast.jsonl")[-1]["t"] == stamp(8)
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr("sufler.replay.asyncio.sleep", sleep)
    await replay(events, tmp_path / "replayed.jsonl", config, speed=1)
    assert waits and max(waits) < 10


async def test_win_08_company_calls_only_its_listed_providers(
    meeting: Meeting, script: Script
) -> None:
    script.down = {"local"}
    await say(meeting, 0, "Hello")
    await meeting.finish()
    calls = [e for e in read_log(meeting.log.path) if e["type"] == "call"]
    assert calls and {c["provider"] for c in calls} == {"local"}
    assert all("error" in c for c in calls)


def test_private_profile_cannot_list_an_outside_provider(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    base = '[providers.out]\nurl = "https://api.example.com"\nmodel = "m"\n'
    path.write_text(base + '[profiles.private]\nproviders = ["out"]\n')
    with pytest.raises(ConfigError, match="local providers only"):
        config_module.load(path)
    path.write_text(base.replace('model = "m"', 'model = "m"\nlocal = true'))
    with pytest.raises(ConfigError, match="marked local"):
        config_module.load(path)


def test_the_interview_profile_lists_its_own_providers(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    base = '[providers.out]\nurl = "https://api.example.com"\nmodel = "m"\n'
    path.write_text(base + '[profiles.interview]\nproviders = ["out"]\n')
    loaded = config_module.load(path)
    assert [p.name for p in loaded.profile("interview").providers] == ["out"]
    assert loaded.profile("interview").store and not loaded.profile("company").providers
    path.write_text(base + '[profiles.interview]\nproviders = ["gone"]\n')
    with pytest.raises(ConfigError, match="unknown providers"):
        config_module.load(path)


async def test_an_interview_runs_in_the_interview_profile(tmp_path: Path, script: Script) -> None:
    config = make_config(tmp_path)
    config = replace(
        config, profiles=config.profiles | {"interview": Profile("interview", (OUTSIDE,), True)}
    )
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="Acme", profile="company", kind="interview")
        assert (await rig.wait("brief"))["profile"] == "interview"
        await rig.start(title="Acme", profile="company", kind="interview")
        assert rig.last_state()["profile"] == "interview"
        await rig.say("Tell us about your last project.")
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
    assert done["profile"] == "interview"
    assert {name for name, _ in script.calls} == {"outside"}  # none of the Company providers
    assert brief.preset(config.kb, "Acme") == {
        "kind": "interview",
        "profile": "interview",
        "pack": "data-scientist",
    }


async def test_no_speech_warning_comes_and_goes(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sufler.hub.NO_SPEECH_S", 0.6)
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        assert not rig.last_state()["no_speech"]
        await asyncio.sleep(1.2)
        assert rig.last_state()["no_speech"]
        await rig.say("We ship on Friday.")
        assert not rig.last_state()["no_speech"]
        await rig.send(rig.page, type="action", name="pause")
        await asyncio.sleep(1.2)
        assert not rig.last_state()["no_speech"]


async def test_sec_01_live_shift_flag_does_not_hold_up_the_phrases(
    tmp_path: Path, script: Script
) -> None:
    config = make_config(tmp_path, company=(replace(LOCAL, embed_model="e"),))
    async with Rig(tmp_path, config, script) as rig:

        @batched
        def slow_embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
            time.sleep(0.2)
            return ([1.0, 0.1] if "budget" in text else [0.1, 1.0]), 1

        rig.hub.embed = slow_embed
        await rig.start()
        for i in range(6):
            await rig.speech.say("others", "v1", f"The budget, part {i}.", i)
        await rig.speech.say("others", "v1", "Now hiring: two engineers.", 6)
        await asyncio.sleep(0.3)
        assert len([m for m in rig.messages if m["type"] == "phrase"]) == 7
        await until(lambda: any(m["type"] == "flag" for m in rig.messages))
        flags = [m for m in rig.messages if m["type"] == "flag"]
        assert [(f["phrase"], f["reason"]) for f in flags] == [(7, "shift")]


async def test_a_meeting_from_sound_with_voices_you_name(tmp_path: Path, script: Script) -> None:
    async with Rig(tmp_path, make_config(tmp_path), script, languages=("ru",)) as rig:
        fake = rig.speech
        fake.last_words = ["One more thing before we go."]
        await rig.start(title="Standup")
        assert fake.texts[0]["languages"] == ["ru"] and fake.texts[0]["words"] == [
            "Artur",
            "Артур",
        ]
        await rig.say("Artur, can you take the release?", "v1", 1)
        await rig.say("Yes, I will.", "me", 3)
        await rig.say("Then I do the notes.", "v2", 5)
        await until(
            lambda: (
                fake.bytes[0] >= 32000
                and fake.bytes[1] >= 32000
                and len([m for m in rig.messages if m["type"] == "phrase"]) >= 3
            )
        )
        assert fake.bytes[0] >= 32000 and fake.bytes[1] >= 32000
        names = [(m["name"], m["text"]) for m in rig.messages if m["type"] == "phrase"]
        assert names == [
            ("Person 1", "Artur, can you take the release?"),
            ("You", "Yes, I will."),
            ("Person 2", "Then I do the notes."),
        ]
        assert [m["name"] for m in rig.messages if m["type"] == "alert"] == ["Artur"]
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
    assert {"type": "label", "voice": "v2", "name": "Boris"} in fake.texts
    assert fake.texts[-1] == {"type": "end"}
    transcript = Path(done["folder"], "transcript.md").read_text()
    assert "**Boris**: Then I do the notes." in transcript
    assert "**Boris**: One more thing before we go." in transcript
    assert "**Person 1**: Artur, can you take the release?" in transcript


async def test_a_stop_from_two_pages_ends_the_call_once_with_its_last_phrase(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        rig.speech.last_words = ["Said as you pressed stop."]
        other = await rig.client(f"http://127.0.0.1:{rig.port}", "page")

        async def read_other() -> None:
            # A page that never reads holds up its own close.
            async for _ in other:
                pass

        reading = asyncio.create_task(read_other())
        await rig.start(title="Standup")
        await rig.say("We ship on Friday.")
        assert rig.hub.meeting
        log = rig.hub.meeting.log.path
        stop = json.dumps({"type": "action", "name": "stop"})
        await asyncio.gather(rig.page.send(stop), other.send(stop))
        done = await rig.wait("done")
        await other.close()
        await reading
    assert [e["type"] for e in read_log(log)].count("end") == 1
    transcript = Path(done["folder"], "transcript.md").read_text()
    assert "Said as you pressed stop." in transcript


async def test_the_speech_option_and_the_delay_of_each_phrase_are_logged(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await asyncio.sleep(0.3)
        # The phrase ended 0.1 s after the session began, and arrives about 0.3 s after it.
        await rig.speech.say("others", "v1", "We ship on Friday.", 0, end=0.1)
        await rig.say("No end time.", start=1)
        assert rig.hub.meeting
        log = rig.hub.meeting.log.path
        events = read_log(log)
    speech = [(e["option"], e["kept"]) for e in events if e["type"] == "speech"]
    assert speech == [("laptop GPU", 0)]
    first, second = [e for e in events if e["type"] == "phrase"]
    assert 100 <= first["lag_ms"] < 5000
    assert "lag_ms" not in second  # a phrase with no end time, as a replay of phrases has


async def test_ui_03_text_more_than_5_s_late_turns_the_top_bar_red(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        assert rig.last_state()["late"] is False
        # The phrase ended 6 s before the session began, so it arrives about 6 s late.
        await rig.speech.say("others", "v1", "We ship on Friday.", -6.1, end=-6)
        await until(lambda: rig.last_state()["late"] is True)
        assert rig.last_state()["late"] is True
        await asyncio.sleep(0.2)
        await rig.speech.say("others", "v1", "On time again.", 0.1, end=0.15)
        await until(lambda: rig.last_state()["late"] is False)
        assert rig.last_state()["late"] is False


async def test_a_speech_event_follows_the_count_of_kept_spans(
    tmp_path: Path, config: Config, script: Script
) -> None:
    battery = Machine(gpu=False, mains=False)
    async with Rig(tmp_path, config, script, machine=battery) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await asyncio.sleep(1.2)
        assert rig.hub.meeting
        events = read_log(rig.hub.meeting.log.path)
    speech = [(e["option"], e["kept"]) for e in events if e["type"] == "speech"]
    assert speech == [("keep", 0), ("keep", 1)]


async def test_the_hub_sends_debug_numbers_only_while_a_page_has_the_panel_open(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.speech.say("others", "v1", "We ship on Friday.", 0, end=0.5)
        await asyncio.sleep(1.2)
        assert not [m for m in rig.messages if m["type"] == "debug"]
        await rig.send(rig.page, type="debug_tile", tile="agenda-1")
        await rig.send(rig.page, type="debug", on=True)
        first = await rig.wait("debug")
        assert first["speech"]["option"] == "laptop GPU"
        assert first["delays"]["speech"]["count"] == 1
        assert first["tile"]["id"] == "agenda-1"
        await asyncio.sleep(1.2)
        debug = [m for m in rig.messages if m["type"] == "debug"]
        assert 2 <= len(debug) <= 3  # at most one a second
        await rig.send(rig.page, type="debug", on=False)
        await asyncio.sleep(0.6)
        sent = len([m for m in rig.messages if m["type"] == "debug"])
        await asyncio.sleep(1.2)
        assert len([m for m in rig.messages if m["type"] == "debug"]) == sent


async def test_the_report_button_writes_the_report_into_the_meeting_folder(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Mobile sync")
        await rig.speech.say("others", "v1", "We ship on Friday.", 0, end=0.5)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        await rig.send(rig.page, type="report", full=False)
        written = await rig.wait("report")
    folder = Path(done["folder"])
    assert Path(written["path"]) == folder / "report.md"
    text = (folder / "report.md").read_text()
    assert "| Phrase end to text |" in text
    assert "Friday" not in text and "Mobile sync" not in text


def test_the_speech_service_must_be_on_your_network(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[speech]\nurl = "ws://speech.example.com:8790"\n')
    with pytest.raises(ConfigError, match="not a loopback or private"):
        config_module.load(path)
    path.write_text('[speech]\nurl = "ws://10.0.0.5:8790"\n')
    assert config_module.load(path).speech == SpeechConfig("ws://10.0.0.5:8790")
    path.write_text('[speech]\nserver = "ws://speech.example.com:8790"\n')
    with pytest.raises(ConfigError, match=r"server .* not a loopback or private"):
        config_module.load(path)
    path.write_text('[speech]\nserver = "ws://10.0.0.7:8790"\n')
    assert config_module.load(path).speech == SpeechConfig("", server="ws://10.0.0.7:8790")


def test_speech_runs_on_the_best_option_the_laptop_has() -> None:
    both = SpeechConfig("ws://127.0.0.1:8790", server="ws://10.0.0.7:8790")
    laptop = ("ws://127.0.0.1:8790",)
    cases = {
        Machine(gpu=True, mains=False): [("laptop GPU", *laptop), ("server GPU", both.server)],
        Machine(gpu=False, mains=True): [("server GPU", both.server), ("laptop CPU", *laptop)],
        Machine(gpu=False, mains=False): [("server GPU", both.server)],
    }
    for machine, expected in cases.items():
        assert sound_module.options(both, machine) == expected
    assert sound_module.options(replace(both, server=""), Machine(gpu=False, mains=False)) == []


async def started_speech(port: int) -> tuple[FakeSpeech, Server]:
    fake = FakeSpeech()
    return fake, await serve(fake.handle, "127.0.0.1", port)


async def test_a_call_moves_from_the_laptop_cpu_to_the_server_and_keeps_both_voices_apart(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    port = free_port()
    async with Rig(
        tmp_path,
        config,
        script,
        server=f"ws://127.0.0.1:{port}",
        machine=Machine(gpu=False, mains=True),
    ) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await rig.send(rig.page, type="confirm_cpu")
        # The second kept before the confirm goes first, on a connection of its own.
        for _ in range(40):
            if not await kept_spans(rig):
                break
        assert rig.last_state()["speech"] == "laptop CPU"
        assert not rig.last_state()["sound_trouble"]  # the server not answering is no trouble
        await rig.say("The laptop hears Anna.", voice="v1")
        server, listening = await started_speech(port)
        try:
            await asyncio.wait_for(server.connected.wait(), 2)
            await until(lambda: rig.last_state()["speech"] == "server GPU")
            assert rig.last_state()["speech"] == "server GPU"
            assert {"type": "end"} in rig.speech.texts  # the laptop sent its last phrases
            await server.say("others", "v1", "The server hears Boris.", 1)
            await asyncio.sleep(0.05)
            # The third connection: the laptop's kept second and its call came first.
            await rig.send(rig.page, type="label_voice", voice="v1/3", name="Boris")
            await rig.send(rig.page, type="action", name="stop")
            done = await rig.wait("done")
        finally:
            listening.close()
            await listening.wait_closed()
    transcript = (Path(done["folder"]) / "transcript.md").read_text()
    assert "**Person 1**: The laptop hears Anna." in transcript
    assert "**Boris**: The server hears Boris." in transcript
    assert {"type": "label", "voice": "v1", "name": "Boris"} in server.texts


async def test_a_laptop_with_a_gpu_keeps_speech_at_home_while_the_server_answers(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    port = free_port()
    server, listening = await started_speech(port)
    try:
        async with Rig(tmp_path, config, script, server=f"ws://127.0.0.1:{port}") as rig:
            await rig.start(title="Sync")
            await asyncio.sleep(0.3)
            assert rig.last_state()["speech"] == "laptop GPU"
            assert not server.connected.is_set()
    finally:
        listening.close()
        await listening.wait_closed()


async def test_on_battery_with_no_gpu_the_laptop_does_no_speech_work(
    tmp_path: Path, config: Config, script: Script
) -> None:
    battery = Machine(gpu=False, mains=False)
    async with Rig(tmp_path, config, script, machine=battery) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await asyncio.sleep(0.1)
        assert rig.last_state()["speech"] == "keep"
        await rig.send(rig.page, type="action", name="private")
        await asyncio.sleep(sound_module.RETRY_S + 0.2)
        assert rig.last_state()["speech"] == "off"  # a Private call keeps nothing
        assert rig.speech.ws is None
        assert not await kept_spans(rig)  # the sound kept before it went too


async def test_unplugged_on_the_laptop_cpu_the_call_stops_speech_work(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=True)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await rig.send(rig.page, type="confirm_cpu")
        await asyncio.wait_for(rig.speech.connected.wait(), 2)
        await until(lambda: rig.last_state()["speech"] == "laptop CPU")
        assert rig.last_state()["speech"] == "laptop CPU"
        rig.machine = Machine(gpu=False, mains=False)
        await until(lambda: rig.last_state()["speech"] == "keep")
        assert rig.last_state()["speech"] == "keep"
        assert {"type": "end"} in rig.speech.texts
        assert rig.hub.meeting and not rig.hub.meeting.ended  # the call goes on


async def test_the_small_model_on_the_cpu_transcribes_only_once_you_confirm_it(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    port = free_port()
    server = f"ws://127.0.0.1:{port}"
    async with Rig(
        tmp_path, config, script, server=server, machine=Machine(gpu=False, mains=True)
    ) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await until(lambda: rig.last_state()["speech"] == "keep" and rig.last_state()["cpu_ask"])
        assert rig.last_state()["speech"] == "keep" and rig.last_state()["cpu_ask"]
        assert rig.speech.ws is None
        assert len(await kept_spans(rig)) == 1
        await rig.send(rig.page, type="confirm_cpu")
        # Sooner than RETRY_S: the confirm wakes the wait for a service.
        await asyncio.wait_for(rig.speech.connected.wait(), sound_module.RETRY_S / 2)
        for _ in range(40):
            if not await kept_spans(rig):
                break
        assert rig.last_state()["speech"] == "laptop CPU" and not rig.last_state()["cpu_ask"]
        assert rig.speech.bytes[0] >= 32000  # the kept second went to the CPU
        fake, listening = await started_speech(port)
        try:
            await asyncio.wait_for(fake.connected.wait(), 2)
            await until(lambda: rig.last_state()["speech"] == "server GPU")
            assert rig.last_state()["speech"] == "server GPU"  # the server still wins
        finally:
            listening.close()
            await listening.wait_closed()


async def test_a_private_call_asks_for_the_cpu_and_keeps_nothing_meanwhile(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=True)) as rig:
        await rig.send(rig.page, type="start", title="Sync", profile="private")
        await until(lambda: rig.last_state()["speech"] == "off" and rig.last_state()["cpu_ask"])
        assert rig.last_state()["speech"] == "off" and rig.last_state()["cpu_ask"]
        assert not await kept_spans(rig)
        await rig.send(rig.page, type="confirm_cpu")
        await asyncio.wait_for(rig.speech.connected.wait(), 1)
        await until(lambda: rig.last_state()["speech"] == "laptop CPU")
        assert rig.last_state()["speech"] == "laptop CPU"


async def test_dismiss_keeps_the_cpu_out_of_the_call_and_always_hq_out_of_every_call(
    tmp_path: Path, config: Config, script: Script
) -> None:
    on_mains = Machine(gpu=False, mains=True)
    async with Rig(tmp_path, config, script, machine=on_mains) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await until(lambda: rig.last_state()["cpu_ask"])
        assert rig.last_state()["cpu_ask"]
        await rig.send(rig.page, type="dismiss_cpu")
        await asyncio.sleep(sound_module.RETRY_S + 0.2)
        assert rig.last_state()["speech"] == "keep" and not rig.last_state()["cpu_ask"]
        assert rig.speech.ws is None
        assert not (config.kb / "settings.json").exists()  # Dismiss is for this call only
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    config.kb.mkdir(parents=True, exist_ok=True)
    (config.kb / "settings.json").write_text('{"speech_check_s": 5}')
    (tmp_path / "hq").mkdir()
    async with Rig(tmp_path / "hq", config, script, machine=on_mains) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await until(lambda: rig.last_state()["cpu_ask"])
        assert rig.last_state()["cpu_ask"]
        await rig.send(rig.page, type="always_hq")
        assert not rig.last_state()["cpu_ask"]
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    saved = config_module.load_settings(config.kb)
    assert saved.always_hq and saved.speech_check_s == 5
    hq = replace(config, settings=saved)
    (tmp_path / "next").mkdir()
    async with Rig(tmp_path / "next", hq, script, machine=on_mains) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await until(
            lambda: rig.last_state()["speech"] == "keep" and not rig.last_state()["cpu_ask"]
        )
        assert rig.last_state()["speech"] == "keep" and not rig.last_state()["cpu_ask"]


def test_kept_sound_is_encrypted_and_a_cut_last_record_is_skipped(tmp_path: Path) -> None:
    kept = sound_module.Kept(tmp_path / "kept" / "call", tmp_path / "kept.key", "events.jsonl")
    kept.write(0, b"\x01\x02" * 1600)
    kept.write(1, b"\x03\x04" * 1600)
    assert kept.spans() == []  # a span still written is not sent
    kept.close_span()
    [span] = kept.spans()
    assert b"\x01\x02\x01\x02" not in span.read_bytes()
    assert span.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "kept.key").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "kept").stat().st_mode & 0o777 == 0o700
    assert list(kept.read(span)) == [b"\x00" + b"\x01\x02" * 1600, b"\x01" + b"\x03\x04" * 1600]
    span.write_bytes(span.read_bytes()[:-10])  # the hub died in the middle of a write
    assert list(kept.read(span)) == [b"\x00" + b"\x01\x02" * 1600]
    kept.forget()
    assert not (tmp_path / "kept" / "call").exists()


async def kept_spans(rig: Rig) -> list[Path]:
    await asyncio.sleep(0.3)  # the recorder gives one second of each stream at once
    return list((rig.tmp / "kept").glob("*/*.kept"))


async def test_sound_kept_on_battery_gets_its_text_when_mains_power_comes(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sound_module, "RETRY_S", 0.1)
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert rig.last_state()["speech"] == "keep"
        assert len(await kept_spans(rig)) == 1
        rig.speech.last_words = ["The budget is approved."]
        rig.machine = Machine(gpu=False, mains=True)
        await asyncio.sleep(0.3)
        assert rig.last_state()["cpu_ask"] and rig.speech.ws is None
        await rig.send(rig.page, type="confirm_cpu")
        await asyncio.wait_for(rig.speech.connected.wait(), 2)
        for _ in range(40):
            if not await kept_spans(rig):
                break
        assert not await kept_spans(rig)
        assert rig.speech.bytes == {0: 32000, 1: 32000}  # the kept second of both streams
        rig.speech.last_words = []
        assert rig.hub.meeting
        kept = [p for p in rig.hub.meeting.phrases.values() if p.get("kept")]
        assert [p["text"] for p in kept] == ["The budget is approved."]
        assert rig.hub.meeting.outline.view()[-1]["title"].startswith("Kept sound, ")
        assert rig.hub.meeting.outline.view()[-1]["open"] is False  # the talk goes on before it
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
    transcript = (Path(done["folder"]) / "transcript.md").read_text()
    assert "The budget is approved." in transcript
    assert not (tmp_path / "kept").exists() or not list((tmp_path / "kept").iterdir())


async def test_a_call_stopped_with_kept_sound_writes_its_files_once_the_text_is_there(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    port = free_port()
    server = f"ws://127.0.0.1:{port}"
    async with Rig(
        tmp_path, config, script, server=server, machine=Machine(gpu=False, mains=False)
    ) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        assert done["waiting"] and rig.last_state()["waiting"] == 1
        assert rig.hub.meeting is None  # another call can start
        folder = next((config.kb / "meetings").glob("*/*/*"))
        assert not (folder / "summary.md").exists()
        rig.machine = Machine(gpu=False, mains=True)
        await asyncio.sleep(0.3)
        assert rig.speech.ws is None  # the CPU you did not confirm stays out after the call
        fake, listening = await started_speech(port)
        fake.last_words = ["Kept until the end."]
        try:
            for _ in range(60):
                if (folder / "summary.md").exists() and not rig.hub.waiting:
                    break
                await asyncio.sleep(0.05)
        finally:
            listening.close()
            await listening.wait_closed()
        assert "Kept until the end." in (folder / "transcript.md").read_text()
        assert rig.last_state()["waiting"] == 0
        assert not list((tmp_path / "kept").iterdir())


async def test_a_hub_restarted_while_a_call_waits_for_its_kept_sound_goes_on_waiting(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    folder = next((config.kb / "meetings").glob("*/*/*"))
    assert not (folder / "summary.md").exists()
    restarted = Rig(tmp_path, config, script)
    restarted.speech.last_words = ["Said before the restart."]
    async with restarted as rig:
        for _ in range(60):
            if (folder / "summary.md").exists() and not rig.hub.waiting:
                break
            await asyncio.sleep(0.05)
        assert "Said before the restart." in (folder / "transcript.md").read_text()
        assert not rig.hub.meeting  # it does not start listening again


async def test_a_call_made_private_later_deletes_the_sound_kept_before(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.send(rig.page, type="action", name="private")
        assert await kept_spans(rig) == []
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    assert not list((tmp_path / "kept").iterdir())


async def stopped_with_kept_sound(tmp_path: Path, config: Config, script: Script) -> Path:
    """A call stopped on battery with sound kept, and the hub stopped while it waits."""
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    return next((config.kb / "meetings").glob("*/*/*"))


async def test_kept_sound_of_a_deleted_meeting_is_deleted_at_the_next_start(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    shutil.rmtree(await stopped_with_kept_sound(tmp_path, config, script))
    async with Rig(tmp_path, config, script) as rig:
        await asyncio.sleep(0.1)
        assert not rig.hub.waiting
    assert not list((tmp_path / "kept").iterdir())


async def test_kept_sound_that_cannot_be_decrypted_is_deleted_and_logged(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    folder = await stopped_with_kept_sound(tmp_path, config, script)
    (tmp_path / "kept.key").unlink()  # a new key is made: the old sound cannot be read
    async with Rig(tmp_path, config, script) as rig:
        for _ in range(60):
            if (folder / "summary.md").exists() and not rig.hub.waiting:
                break
            await asyncio.sleep(0.05)
    assert (folder / "summary.md").exists()
    assert not list((tmp_path / "kept").iterdir())
    lost = [e for e in read_log(folder / "events.jsonl") if e["type"] == "kept_lost"]
    assert [e["reason"] for e in lost] == ["it could not be decrypted with the current key"]


async def test_kept_sound_stops_at_its_limit_and_the_window_says_so(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(kept_max_mb=0.04))  # 2 s of sound is 64 kB
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await asyncio.sleep(0.3)
        await rig.send(rig.page, type="action", name="pause")  # a state with the full mark
        state = rig.last_state()
        assert state["kept_full"] is True and state["kept_max_mb"] == 0.04
        assert 0 < state["kept_mb"] <= 0.04
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    assert sum(p.stat().st_size for p in (tmp_path / "kept").glob("*/*.kept")) <= 0.04 * 2**20


async def test_kept_sound_older_than_its_age_is_deleted_at_start_and_said(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    folder = await stopped_with_kept_sound(tmp_path, config, script)
    [span] = (tmp_path / "kept").glob("*/*.kept")
    old = datetime.now() - timedelta(days=8)
    span.rename(span.with_name(f"{int(old.timestamp() * 1000)}.kept"))
    async with Rig(tmp_path, config, script) as rig:
        for _ in range(60):
            if (folder / "summary.md").exists() and not rig.hub.waiting:
                break
            await asyncio.sleep(0.05)
        assert "older than 7 days was deleted" in rig.hub._state()["kept_notice"]
    assert rig.speech.bytes == {0: 0, 1: 0}  # the old sound never went to the service
    assert not list((tmp_path / "kept").iterdir())
    lost = [e for e in read_log(folder / "events.jsonl") if e["type"] == "kept_lost"]
    assert [e["reason"] for e in lost] == ["it was older than 7 days"]


def stored(kb: Path, name: str, title: str, decisions: list[str], tasks: list[str]) -> None:
    folder = kb / "meetings" / name[:4] / name[5:7] / name
    folder.mkdir(parents=True)
    (folder / "meeting.md").write_text(f"# {title}\n\n- date: {name[:10]}\n- profile: company\n")
    lines = ["# Summary", "", "- Line one", "", "## Decisions", ""]
    lines += [f"- 12:00:01 **Anna**: {d}" for d in decisions] or ["None marked."]
    lines += ["", "## Tasks for me", ""] + [f"- 12:00:02 **Boris**: {t}" for t in tasks]
    (folder / "summary.md").write_text("\n".join(lines) + "\n")


async def test_brief_tiles_come_from_the_agenda_and_the_series(
    tmp_path: Path, config: Config, script: Script
) -> None:
    pack = config.kb / "packs" / "standup"
    pack.mkdir(parents=True)
    (pack / "agenda.md").write_text("# Agenda\n- Release\n  - date\n  - rollback\n- Budget\n")
    stored(config.kb, "2026-12-28-0900-standup", "Standup", ["Old decision"], ["Write the plan"])
    stored(config.kb, "2026-12-29-0900-standup", "Standup", ["Ship on Friday"], ["Write the plan"])
    stored(config.kb, "2026-12-29-1000-other", "Other", ["Not this series"], ["Not mine"])
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="Standup", profile="company")
        desk = await rig.wait("brief")
        tiles = [(t["group"], t["size"], t["title"], t["line"], t["points"]) for t in desk["tiles"]]
        assert tiles == [
            ("agenda", "card", "Release", "", ["date", "rollback"]),
            ("agenda", "card", "Budget", "", []),
            ("last", "sticker", "Ship on Friday", "Anna, 2026-12-29", []),
            ("tasks", "card", "Write the plan", "Boris, 2026-12-29", []),
        ]
        await rig.send(rig.page, type="brief", title="Standup", profile="private")
        assert [t["group"] for t in rig.messages[-1]["tiles"]] == ["agenda", "agenda"]

        # The tiles stay on screen during the call, for a page that opens late too.
        rig.messages.clear()
        await rig.start(title="Standup", agenda="Release\nBudget")
        await until(
            lambda: len([m for m in rig.messages if m["type"] == "tile"]) >= len(desk["tiles"])
        )
        added = [m for m in rig.messages if m["type"] == "tile"]
        assert [m["id"] for m in added] == [t["id"] for t in desk["tiles"]]
        late = await rig.client(f"http://127.0.0.1:{rig.port}", "page")
        seen: list[dict[str, Any]] = []
        async with asyncio.timeout(2):
            while len([m for m in seen if m["type"] == "tile"]) < len(added):
                seen.append(json.loads(await late.recv()))
        await late.close()


def test_a_tag_typed_in_the_title_goes_into_tags_of_meeting_md(meeting: Meeting) -> None:
    meeting.emit("meeting", date="2026-12-31", profile="company", title="Second round #Acme")
    text = writer.meeting_file(meeting)
    assert text.startswith("# Second round\n\n")
    assert "\n- tags: acme\n" in text


def test_a_second_round_finds_the_first_by_its_tag(tmp_path: Path) -> None:
    kb = tmp_path
    stored(kb, "2026-12-20-1000-first-interview", "First interview", ["Offer a test task"], [])
    stored(kb, "2026-12-21-1000-kickoff", "Kickoff", ["Start in January"], ["Send the CV"])
    stored(kb, "2026-12-22-1000-second-round", "Second round", ["Not this company"], [])
    stored(kb, "2026-12-23-1000-budget", "Budget", ["Only auto tags"], [])
    stored(kb, "2026-12-24-1000-round-table", "Round table", ["Only a shared word"], [])
    meetings = kb / "meetings" / "2026" / "12"
    tagged = {
        "2026-12-20-1000-first-interview": "- tags: acme\n",
        "2026-12-21-1000-kickoff": "- tags: Acme, beta\n",  # edited by hand later
        "2026-12-23-1000-budget": "- tags:\n- tags_auto: acme\n",
    }
    for name, line in tagged.items():
        path = meetings / name / "meeting.md"
        path.write_text(path.read_text() + line)
    tiles = brief.brief(kb, "Second round #acme", "company")
    # The newest call of the series gives "last time"; the same title without the tag does not
    # count, and neither does `tags_auto`.
    assert [(t["group"], t["title"]) for t in tiles] == [
        ("last", "Start in January"),
        ("tasks", "Send the CV"),
    ]
    assert brief.brief(kb, "Second round #acme", "private") == []
    # With no tag, only the same title counts, not a shared word.
    assert [t["title"] for t in brief.brief(kb, "Second round", "company")] == ["Not this company"]


async def test_a_call_you_did_not_name_is_named_from_its_talk(
    tmp_path: Path, config: Config, script: Script
) -> None:
    script.title = '"Release #plan for Friday."'
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="", profile="company")
        assert (await rig.wait("brief"))["tiles"] == []  # no series before it has a name
        await rig.start(title="")
        assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d meeting", rig.last_state()["title"])
        await rig.say("We ship the release on Friday.", "v2", 1)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        meeting_md = (Path(done["folder"]) / "meeting.md").read_text()
        # The model's quotes and a tag it made up are dropped: only you tag a call.
        assert meeting_md.startswith("# Release plan for Friday\n\n- date:")
        assert "\n- tags: \n" in meeting_md
    # A title you typed is never replaced.
    (tmp_path / "typed").mkdir()
    async with Rig(tmp_path / "typed", config, script) as rig:
        await rig.start(title="Standup")
        await rig.say("We ship the release on Friday.", "v2", 1)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        assert (Path(done["folder"]) / "meeting.md").read_text().startswith("# Standup\n")
    assert [c for c in script.calls if c[1] == "title"] == [("local", "title")]
    # The first tile you clicked names it, and no model is asked.
    pack = config.kb / "packs" / "call"
    pack.mkdir(parents=True)
    (pack / "agenda.md").write_text("# Agenda\n- Hiring plan\n- Budget\n")
    (tmp_path / "picked").mkdir()
    async with Rig(tmp_path / "picked", config, script) as rig:
        await rig.start(title="")
        tiles = [m for m in rig.messages if m["type"] == "tile"]
        await rig.send(rig.page, type="focus", tile=tiles[0]["id"])
        await rig.send(rig.page, type="focus", tile=tiles[1]["id"])
        await rig.say("We ship the release on Friday.", "v2", 1)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        assert (Path(done["folder"]) / "meeting.md").read_text().startswith("# Hiring plan\n")
    assert len([c for c in script.calls if c[1] == "title"]) == 1


def test_the_desk_holds_the_newest_notes_of_a_large_pack(tmp_path: Path) -> None:
    notes = tmp_path / "notes" / "standup"
    notes.mkdir(parents=True)
    for n in range(brief.DESK_NOTES + 2):
        path = notes / f"note-{n:02d}.md"
        path.write_text(f"---\nscope: company\n---\n# Note {n}\n\nText.\n")
        os.utime(path, (1_700_000_000 + n, 1_700_000_000 + n))
    tiles = brief.brief(tmp_path, "Standup", "company")
    titles = [t["title"] for t in tiles if t["group"] == "prep"]
    assert len(titles) == brief.DESK_NOTES
    assert "Note 0" not in titles and "Note 1" not in titles and "Note 31" in titles


async def test_voices_are_labelled_in_the_view_after_the_meeting(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Standup")
        await rig.say("We ship on Friday.", "v2", 1)
        await rig.say("Good.", "me", 3)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        rows = [(p["name"], p["voice"], p["text"]) for s in done["sections"] for p in s["phrases"]]
        assert rows == [("Person 2", "v2", "We ship on Friday."), ("You", None, "Good.")]
        assert [s["title"] for s in done["sections"]] == ["Opening"]

        folder = Path(done["folder"])
        (folder / "meeting.md").write_text("# Standup\n\nedited by you\n")
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        await until(
            lambda: "**Boris**: We ship on Friday." in (folder / "transcript.md").read_text()
        )
        assert {"type": "label", "voice": "v2", "name": "Boris"} in rig.speech.texts
        assert "**Boris**: We ship on Friday." in (folder / "transcript.md").read_text()
        assert (folder / "meeting.md").read_text() == "# Standup\n\nedited by you\n"  # kb-02
        assert "Line one" in (folder / "summary.md").read_text()
        assert rig.messages[-1] == {"type": "voice", "voice": "v2", "name": "Boris"}
        voices = [e for e in read_log(folder / "events.jsonl") if e["type"] == "voice"]
        assert [(v["voice"], v["name"]) for v in voices] == [("v2", "Boris")]
        assert rig.hub.done and rig.hub.done["sections"][0]["phrases"][0]["name"] == "Boris"


async def test_sto_decisions_and_tasks_keep_who_when_and_their_transcript_line(
    config: Config, meeting: Meeting, script: Script
) -> None:
    script.keeper = [
        {"op": "append"},
        {"op": "append", "marks": [{"phrase": 2, "mark": "question_to_me"}]},
        {"op": "append", "marks": [{"phrase": 3, "mark": "decision"}]},
        {"op": "append", "marks": [{"phrase": 4, "mark": "task_for_me"}]},
    ]
    await say(meeting, 1, "Hello all")
    await say(meeting, 4, "Artur, is the rollback ready?", "Boris")
    await say(meeting, 8, "We ship on Friday.")
    await say(meeting, 12, "Artur, write the release note.", "Boris")
    await meeting.finish()
    folder = config.kb / "meetings" / "2026" / "12" / "2026-12-30-1200-sync"
    files = await writer.write(meeting, folder, meeting.gate)

    lines = files["transcript.md"].splitlines()
    assert lines[4] == "- 12:00:08 **Anna**: We ship on Friday."
    summary = files["summary.md"]
    assert "- 12:00:08 **Anna**: We ship on Friday. ([line 5](transcript.md#L5))" in summary
    assert (
        "- 12:00:12 **Boris**: Artur, write the release note. ([line 6](transcript.md#L6))"
        in summary
    )
    assert "## Questions to me" in summary and "([line 4](transcript.md#L4))" in summary
    # The brief reads the text without the link.
    tiles = brief.brief(config.kb, "Sync", "company")
    assert [(t["title"], t["line"]) for t in tiles] == [
        ("We ship on Friday.", "Anna, 2026-12-30"),
        ("Artur, write the release note.", "Boris, 2026-12-30"),
    ]


async def test_sto_a_person_file_lists_what_they_asked_and_decided_and_keeps_your_lines(
    tmp_path: Path, config: Config, script: Script
) -> None:
    people = config.kb / "people"
    people.mkdir(parents=True)
    (people / "anna.md").write_text("# Anna\n\nLeads the mobile team. Written by hand.\n")
    async with Rig(tmp_path, config, script) as rig:
        script.keeper = [
            lambda m: {
                "op": "append",
                "marks": [{"phrase": p["id"], "mark": "decision"} for p in m["phrases"]][:1],
            }
        ]
        await rig.start(title="Standup")
        await rig.say("We ship on Friday.", "v2", 1)
        await rig.send(rig.page, type="action", name="stop")
        done = await rig.wait("done")
        assert not (people / "boris.md").exists()
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        await until(lambda: (people / "boris.md").exists())
        folder = Path(done["folder"]).relative_to(config.kb).as_posix()

    boris = (people / "boris.md").read_text()
    # Made after a company call, the file is in the company scope; with none it would be private.
    head = "---\nscope: company\n---\n# Boris\n\n"
    assert boris.startswith(head + writer.GENERATED + "\n## From meetings\n")
    assert f"### [Standup, {folder.split('/')[-1][:10]}](../{folder}/summary.md)" in boris
    assert "- decided: We ship on Friday. ([" in boris
    assert f"](../{folder}/transcript.md#L3))" in boris
    # A hand-written file with nothing from the meetings is left as it is.
    assert (people / "anna.md").read_text() == "# Anna\n\nLeads the mobile team. Written by hand.\n"

    # Your lines around the generated part stay; only the part between the markers is rewritten.
    (people / "boris.md").write_text("Met at the offsite.\n\n" + boris + "\nPrefers mail.\n")
    writer.people(config.kb, [], "company")
    again = (people / "boris.md").read_text()
    assert again == "Met at the offsite.\n\n" + boris + "\nPrefers mail.\n"
    stored(config.kb, "2026-12-31-0900-review", "Review", ["Ship on Monday"], ["Check the flag"])
    (people / "anna.md").write_text("# Anna\n\nWritten by hand.\n")
    writer.people(config.kb, [], "company")
    anna = (people / "anna.md").read_text()
    assert anna.startswith("# Anna\n\nWritten by hand.\n\n<!--")
    assert "- decided: Ship on Monday (12:00:01)" in anna
    boris_now = (people / "boris.md").read_text()
    assert boris_now.startswith("Met at the offsite.\n\n" + head)
    assert boris_now.endswith(f"{writer.GENERATED_END}\n\nPrefers mail.\n")
    assert "- asked: Check the flag (12:00:02)" in boris_now


def test_a_person_file_of_a_scope_takes_only_meetings_of_that_profile(tmp_path: Path) -> None:
    stored(tmp_path, "2026-12-30-1000-standup", "Standup", ["Ship on Friday"], [])
    stored(tmp_path, "2026-12-31-1000-round", "Round", ["Hire in March"], [])
    round_md = tmp_path / "meetings/2026/12/2026-12-31-1000-round/meeting.md"
    round_md.write_text(round_md.read_text().replace("profile: company", "profile: interview"))
    writer.people(tmp_path, ["Anna"], "company")
    anna = (tmp_path / "people/anna.md").read_text()
    assert anna.startswith("---\nscope: company\n---\n# Anna\n")
    assert "Ship on Friday" in anna and "Hire in March" not in anna
    # A file you wrote with no scope is private, which only local models see: it takes them all.
    (tmp_path / "people/anna.md").write_text("# Anna\n\nMine.\n")
    writer.people(tmp_path, [], "company")
    anna = (tmp_path / "people/anna.md").read_text()
    assert "Ship on Friday" in anna and "Hire in March" in anna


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


async def test_pack_08_your_own_key_word_gives_a_sticker_at_most(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"])
    for i in range(3):
        await say(meeting, i * 3, "So the p-value is small here?", name="You")
    assert sizes(meeting) == {"p": "sticker"}


async def test_a_number_key_word_is_not_a_part_of_a_longer_number(meeting: Meeting) -> None:
    add_tile(meeting, "n", ["41"])
    await say(meeting, 1, "The budget is 41,500 this year.")
    people = await say(meeting, 3, "And 41 people signed up.")
    signals = [e["phrase"] for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [people]


async def test_pack_09_the_last_question_makes_its_tile_large_until_the_next_one(
    meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "p", ["p-value", "п-значение"])
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "We ran an A/B test last week.")
    assert sizes(meeting) == {"p": "word", "ab": "sticker"}
    await say(meeting, 3, "And what does the П-значение tell us?")
    assert sizes(meeting) == {"p": "large", "ab": "sticker"}
    signals = [(e["tile"], e["why"]) for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [("ab", "others"), ("p", "question")]
    # A question with no key word leaves it; the next one with a key word takes its place.
    await say(meeting, 5, "Anything else?")
    assert sizes(meeting) == {"p": "large", "ab": "sticker"}
    await say(meeting, 7, "How long did the A/B test run?")
    assert sizes(meeting) == {"p": "card", "ab": "large"}
    # A section that closes takes the subject of its last question with it.
    script.keeper = [{"op": "new", "title": "Hiring", "from": 5}]
    await say(meeting, 20, "Let's move on to hiring.")
    assert sizes(meeting) == {"p": "card", "ab": "card"}


async def test_a_question_to_you_makes_its_tile_large(meeting: Meeting, script: Script) -> None:
    add_tile(meeting, "p", ["p-value"])
    script.keeper = [{"op": "append", "marks": [{"phrase": 1, "mark": "question_to_me"}]}]
    await say(meeting, 1, "Artur, what is a p-value?")
    assert sizes(meeting) == {"p": "large"}


async def test_win_10_limits_shrink_the_oldest_card_and_large_tile(meeting: Meeting) -> None:
    for n in range(7):
        add_tile(meeting, f"t{n}", [f"topic{n}"])
    for n in range(7):
        await say(meeting, n, f"What about topic{n}?")
    # Each question's tile is large until the next question makes it a card.
    expected = {"t0": "sticker"} | {f"t{n}": "card" for n in range(1, 6)} | {"t6": "large"}
    assert sizes(meeting) == expected
    for n in range(3):
        add_tile(meeting, f"L{n}", [f"big{n}"], size="card")
        meeting._grow(None, f"L{n}", 3)
    large = [i for i, size in sizes(meeting).items() if size == "large"]
    assert large == ["L1", "L2"]
    assert list(sizes(meeting).values()).count("card") == 5


async def test_a_tile_with_no_signal_for_2_minutes_shrinks_one_size(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"], size="card")
    await say(meeting, 119, "Something else.")
    assert sizes(meeting) == {"p": "card"}
    await say(meeting, 121, "Still something else.")
    assert sizes(meeting) == {"p": "sticker"}
    await say(meeting, 125, "Back to the p-value.")
    await say(meeting, 124, "Earlier words, said late by the other stream.")
    assert sizes(meeting) == {"p": "sticker"}


def test_notes_of_the_pack_are_tiles_with_their_key_words(tmp_path: Path) -> None:
    notes = tmp_path / "notes" / "interview"
    notes.mkdir(parents=True)
    (notes / "ab-test.md").write_text(
        "---\nscope: company\ntags: [ab-test, p-value]\naliases: [A/B test, сплит-тест]\n---\n"
        "# A/B tests\n\nSplit the users at random.\n"
    )
    tile = brief.brief(tmp_path, "Interview", "company")[0]
    assert tile["title"] == "A/B tests" and tile["line"] == "Split the users at random."
    assert tile["keys"] == ["ab-test", "p-value", "A/B test", "сплит-тест"]
    assert (tile["group"], tile["size"], tile["source"]) == (
        "prep",
        "sticker",
        "notes/interview/ab-test.md",
    )


async def test_a_replay_of_the_phrases_gives_the_same_tile_sizes(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"])
    await say(meeting, 1, "What is a p-value?")
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting) == {"p": "large"}


async def test_win_02_a_click_gathers_the_tile_with_its_related_ones(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"])
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "n", ["sample size"])
    add_tile(meeting, "far", ["budget"])
    await say(meeting, 1, "The sample size and the p-value go together.")
    meeting.focus("p", "12:00:02.0")
    focus = [e for e in read_log(meeting.log.path) if e["type"] == "focus"][-1]
    assert (focus["tile"], focus["related"]) == ("p", ["ab", "n"])
    assert sizes(meeting) == {"p": "card", "ab": "card", "n": "card", "far": "word"}

    # The gathered tile neither fades nor gives way to newer cards.
    for n in range(6):
        add_tile(meeting, f"t{n}", [f"topic{n}"])
        await say(meeting, 3 + n, f"What about topic{n}?")
    await say(meeting, 200, "Much later.")
    assert meeting.focused == "p" and sizes(meeting)["p"] == "card"
    meeting.focus(None, "12:03:30.0")
    assert meeting.focused is None


async def test_a_stronger_model_orders_the_gathered_tiles_and_sizes_never_wait(
    meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "p", ["p-value"])
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "n", ["sample size", "p-value"])
    script.order, script.order_s = ["n", "made-up", "ab"], 0.0
    meeting.focus("p", stamp(1))
    assert sizes(meeting) == {"p": "card", "ab": "card", "n": "card"}
    assert meeting.gathered.ordering
    await meeting.gathered.ordering
    orders = [e for e in read_log(meeting.log.path) if e["type"] == "order"]
    assert [(e["tile"], e["related"]) for e in orders] == [("p", ["n", "ab"])]
    # Past the wait the frame keeps the first order: the late reply is logged and not used.
    script.order_s = gathered.ORDER_WAIT_S + 0.3
    meeting.focus("ab", stamp(2))
    await meeting.gathered.ordering
    late = [e for e in read_log(meeting.log.path) if e["type"] == "order"][-1]
    assert (late["tile"], late["related"], late["late"]) == ("ab", None, True)


async def test_win_16_a_double_click_divides_a_tile_into_its_points(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    meeting.emit(
        "tile",
        t="12:00:00.0",
        op="add",
        id="release",
        group="agenda",
        title="Release",
        line="",
        points=["date", "rollback", "flag"],
        keys=["Release"],
        size="card",
        source="packs/standup/agenda.md",
    )
    meeting.focus("release", "12:00:01.0")
    meeting.divide("release", "12:00:02.0")
    parts = {i: (t["group"], t["title"], t["keys"], t["size"]) for i, t in meeting.tiles.items()}
    assert parts == {
        "release.1": ("agenda", "date", ["date"], "card"),
        "release.2": ("agenda", "rollback", ["rollback"], "card"),
        "release.3": ("agenda", "flag", ["flag"], "card"),
    }
    assert meeting.focused is None
    meeting.focus("release.2", "12:00:03.0")  # a part can be gathered
    await say(meeting, 4, "Is the rollback ready?")
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting) and again.focused == "release.2"


async def test_win_10_a_pinned_card_keeps_its_size_and_the_oldest_unpinned_shrinks(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    for n in range(7):
        add_tile(meeting, f"t{n}", [f"topic{n}"])
    for n in range(6):
        await say(meeting, n, f"What about topic{n}?")
    meeting.pin("t0", "12:00:06.0")
    await say(meeting, 7, "What about topic6?")
    expected = {"t1": "sticker", "t6": "large"} | {f"t{n}": "card" for n in (0, 2, 3, 4, 5)}
    assert sizes(meeting) == expected
    # A pinned tile neither fades nor grows.
    await say(meeting, 200, "Much later.")
    assert sizes(meeting)["t0"] == "card"
    meeting.pin("t0", "12:03:21.0")
    await say(meeting, 330, "Even later.")
    assert sizes(meeting)["t0"] == "sticker"
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


async def test_dismiss_removes_the_tile_and_counts_it_as_not_useful(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"])
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "What is a p-value?")
    meeting.focus("p", "12:00:02.0")
    meeting.dismiss("p", "12:00:03.0")
    assert sizes(meeting) == {"ab": "word"} and meeting.focused is None
    dismissed = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"]
    assert [(e["tile"], e["useful"]) for e in dismissed] == [("p", False)]
    await say(meeting, 4, "The p-value again?")
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


async def test_a_dismissed_subject_does_not_come_back_from_the_keeper(
    meeting: Meeting, script: Script
) -> None:
    script.keeper = [
        {"op": "append", "tiles": [{"phrase": 1, "title": "Sample size", "keys": ["sample size"]}]},
        {
            "op": "append",
            "tiles": [
                {"phrase": 2, "title": "Picking the sample size", "keys": ["sample size"]},
                {"phrase": 2, "title": "Seasonality", "keys": ["seasonality"]},
            ],
        },
    ]
    await say(meeting, 1, "What sample size do we need?")
    meeting.dismiss("talk-1", stamp(2))
    await say(meeting, 5, "The sample size depends on seasonality.")
    assert [t["title"] for t in meeting.tiles.values()] == ["Seasonality"]


def penalties(meeting: Meeting) -> list[tuple[str, bool]]:
    return [
        (e["tile"], bool(e.get("penalty")))
        for e in read_log(meeting.log.path)
        if e["type"] == "signal" and e["phrase"] is not None
    ]


async def test_a_dismiss_makes_its_siblings_need_one_more_signal(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"], source="notes/stats.md")
    add_tile(meeting, "ab", ["A/B test", "p-value"])  # a shared key word
    add_tile(meeting, "var", ["variance"], source="notes/stats.md")  # the same document
    add_tile(meeting, "far", ["holiday"])
    meeting.dismiss("p", stamp(1))
    dismiss = next(e for e in read_log(meeting.log.path) if e["type"] == "dismiss")
    assert dismiss["siblings"] == ["ab", "var"] and "mute" not in dismiss
    await say(meeting, 2, "We ran an A/B test on the variance and the holiday.")
    assert sizes(meeting) == {"ab": "word", "var": "word", "far": "sticker"}
    await say(meeting, 4, "The A/B test and the variance again.")
    assert sizes(meeting) == {"ab": "sticker", "var": "sticker", "far": "sticker"}
    assert penalties(meeting) == [
        ("ab", True),
        ("var", True),
        ("far", False),
        ("ab", False),
        ("var", False),
    ]
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


def close_by_meaning(meeting: Meeting) -> None:
    """A stand-in embedding model: rollout and canary texts are close, and not the same."""

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        lower = text.lower()
        if "rollout" in lower:
            return [1.0, 0.1], 1
        return ([1.0, 0.6] if "canary" in lower else [0.0, 1.0]), 1

    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    assert meeting.gate
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)


async def test_a_dismiss_spreads_to_tiles_close_in_meaning(meeting: Meeting) -> None:
    close_by_meaning(meeting)
    add_tile(meeting, "rollout", ["rollout"])
    add_tile(meeting, "canary", ["canary"])
    add_tile(meeting, "budget", ["budget"])
    await say(meeting, 1, "Something to start with.")
    meeting.dismiss("rollout", stamp(2))
    dismiss = next(e for e in read_log(meeting.log.path) if e["type"] == "dismiss")
    assert dismiss["siblings"] == ["canary"]


async def test_the_second_dismiss_in_a_group_mutes_it(meeting: Meeting, script: Script) -> None:
    add_tile(meeting, "a", ["release"], size="sticker")
    add_tile(meeting, "b", ["release", "date"], size="sticker")
    add_tile(meeting, "c", ["release", "rollback"], size="sticker")
    add_tile(meeting, "d", ["date"], size="sticker")
    add_tile(meeting, "far", ["budget"], size="sticker")
    meeting.dismiss("a", stamp(1))
    assert sizes(meeting) == {"b": "sticker", "c": "sticker", "d": "sticker", "far": "sticker"}
    meeting.dismiss("b", stamp(2))
    mute = [e.get("mute") for e in read_log(meeting.log.path) if e["type"] == "dismiss"]
    assert mute == [None, ["a", "b"]]
    # The group of both dismissed tiles shrinks to words and no longer grows from the talk.
    assert sizes(meeting) == {"c": "word", "d": "word", "far": "sticker"}
    await say(meeting, 10, "The release date and the rollback.")
    await say(meeting, 20, "Again the release date and the rollback.")
    assert sizes(meeting) == {"c": "word", "d": "word", "far": "sticker"}
    # A click on a word brings its tile back; a muted sibling does not gather with it.
    meeting.focus("d", stamp(21))
    focus = [e for e in read_log(meeting.log.path) if e["type"] == "focus"][-1]
    assert (focus["tile"], focus["related"]) == ("d", [])
    assert sizes(meeting)["d"] == "card" and sizes(meeting)["c"] == "word"
    meeting.focus(None, stamp(22))
    # A question to you that names a muted subject brings that tile back.
    script.keeper = [{"op": "append", "marks": [{"phrase": 3, "mark": "question_to_me"}]}]
    await say(meeting, 30, "Artur, is the rollback ready?")
    assert sizes(meeting)["c"] == "large"


PYTHON_DESK = {
    "decorators": ["python", "decorators"],
    "generators": ["python", "generators"],
    "gil": ["python", "threads"],
    "asyncio": ["python", "asyncio"],
    "pandas": ["python", "pandas"],
    "numpy": ["python", "numpy"],
    "typing": ["python", "typing"],
    "packaging": ["python", "pip"],
    "sql": ["sql", "postgres"],
    "docker": ["docker", "deploy"],
    "threads": ["threads", "concurrency"],
    "ab": ["statistics", "a/b test"],
}


async def test_a_broad_key_word_makes_no_siblings_and_two_dismisses_mute_nothing(
    meeting: Meeting,
) -> None:
    # Before this rule, `python` on 8 tiles made 7 siblings and the second dismiss muted 6 of
    # the 10 tiles left.
    for tile_id, keys in PYTHON_DESK.items():
        add_tile(meeting, tile_id, keys, size="sticker")
    meeting.dismiss("decorators", stamp(1))
    meeting.dismiss("generators", stamp(2))
    first, second = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"]
    assert first["siblings"] == [] and "mute" not in second
    assert set(sizes(meeting).values()) == {"sticker"}
    # A key word on two tiles still names a subject: the dismiss spreads through it.
    meeting.dismiss("gil", stamp(3))
    third = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"][-1]
    assert third["siblings"] == ["threads"]


async def test_broad_key_in_settings_json_says_when_a_key_word_is_broad(
    meeting: Meeting,
) -> None:
    meeting.config.kb.mkdir(parents=True, exist_ok=True)
    (meeting.config.kb / "settings.json").write_text('{"broad_key": 1}')
    settings = config_module.load_settings(meeting.config.kb)
    meeting.config = replace(meeting.config, settings=settings)
    for tile_id, keys in PYTHON_DESK.items():
        add_tile(meeting, tile_id, keys, size="sticker")
    # `threads` on two tiles is broad now: the dismiss of one does not spread to the other.
    meeting.dismiss("gil", stamp(1))
    dismissed = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"][-1]
    assert dismissed["siblings"] == []
    (meeting.config.kb / "settings.json").write_text('{"broad_key": 1.5}')
    with pytest.raises(ConfigError, match="'broad_key' must be a int"):
        config_module.load_settings(meeting.config.kb)


async def test_pin_or_gather_clears_the_penalty_of_a_sibling(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"], source="notes/stats.md")
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "n", ["sample size"], source="notes/stats.md")
    add_tile(meeting, "var", ["variance"], source="notes/stats.md")
    meeting.dismiss("p", stamp(1))
    meeting.pin("ab", stamp(2))
    meeting.pin("ab", stamp(3))
    meeting.focus("n", stamp(4))
    meeting.focus(None, stamp(5))
    await say(meeting, 6, "The p-value, the sample size and the variance.")
    # `var`, a sibling neither pinned nor gathered, still pays its penalty.
    assert penalties(meeting) == [("ab", False), ("n", False), ("var", True)]
    assert sizes(meeting) == {"ab": "sticker", "n": "card", "var": "word"}


async def test_one_undo_brings_back_the_last_dismissed_tile(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"], size="card")
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "far", ["budget"])
    meeting.dismiss("far", stamp(1))
    meeting.dismiss("p", stamp(2))
    meeting.action("undo_dismiss", stamp(3))
    meeting.action("undo_dismiss", stamp(4))  # one undo only: `far` stays away
    assert sizes(meeting) == {"ab": "word", "p": "card"}
    await say(meeting, 5, "We ran an A/B test.")
    assert penalties(meeting) == [("ab", False)]
    assert sizes(meeting)["ab"] == "sticker"
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


async def test_a_tile_from_the_talk_that_says_the_same_as_a_note_merges_into_it(
    meeting: Meeting, script: Script
) -> None:
    close_by_meaning(meeting)
    add_tile(meeting, "rollout", ["rollout"])
    talk = {"phrase": 1, "title": "Rollout plan", "keys": ["plan"], "size": "card"}
    script.keeper = [{"op": "append", "tiles": [talk]}, {"op": "append", "tiles": [talk]}]
    await say(meeting, 1, "What is the plan?")
    assert set(sizes(meeting)) == {"rollout", "talk-1"}
    await say(meeting, 5, "And the plan after that?")
    removed = [e for e in read_log(meeting.log.path) if e["type"] == "tile" and e["op"] == "remove"]
    assert [(e["id"], e["why"], e["into"]) for e in removed] == [("talk-1", "duplicate", "rollout")]
    # The note stays, at the size of the tile merged into it, and the subject does not come back.
    assert set(sizes(meeting)) == {"rollout"}
    assert sizes(meeting)["rollout"] in ("card", "large")


async def test_win_15_words_sit_beside_the_tile_closest_to_them(meeting: Meeting) -> None:
    add_tile(meeting, "host", ["release"], size="sticker")
    add_tile(meeting, "card", ["budget"], size="card")
    for n in range(4):
        add_tile(meeting, f"w{n}", ["release"])
    add_tile(meeting, "alone", ["holiday"])
    # A sticker takes 2 words, the closest next to it on either side; a word with no close
    # tile, and words over the count, are not placed.
    assert board.near_words(meeting.tiles, meeting.matched) == {
        "host": {"above": ["w0"], "below": ["w1"]}
    }
    meeting._resize(None, "host", 2, "signal")
    assert board.near_words(meeting.tiles, meeting.matched) == {
        "host": {"above": ["w2", "w0"], "below": ["w1", "w3"]}
    }


async def test_win_15_a_word_that_faded_sits_by_the_tile_it_was_said_with(
    meeting: Meeting,
) -> None:
    add_tile(meeting, "budget", ["budget"])
    add_tile(meeting, "rollback", ["rollback"])
    await say(meeting, 1, "The budget for the rollback.")
    await say(meeting, 100, "What about the budget?")
    await say(meeting, 125, "Something else.")
    assert sizes(meeting) == {"budget": "large", "rollback": "word"}
    assert board.near_words(meeting.tiles, meeting.matched) == {
        "budget": {"above": ["rollback"], "below": []}
    }


async def test_win_15_a_click_on_a_word_gathers_its_subject(meeting: Meeting) -> None:
    add_tile(meeting, "host", ["release"], size="card")
    add_tile(meeting, "w", ["release", "date"])
    add_tile(meeting, "d", ["date"])
    meeting.focus("w", "12:00:01.0")
    assert meeting.focused == "w"
    assert sizes(meeting) == {"host": "card", "w": "card", "d": "card"}


async def test_a_question_no_tile_covers_becomes_a_large_tile_from_the_talk(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "p", ["p-value"])
    seen: list[dict[str, Any]] = []

    def second(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material)
        return {
            "op": "append",
            "tiles": [
                # Covered by the p-value tile, and by the tile from the first question.
                {"phrase": 2, "title": "P-values", "keys": ["p-value"]},
                {"phrase": 2, "title": "Sample size again", "keys": ["sample size"]},
                # A key word nobody said leaves the subject with none.
                {"phrase": 2, "title": "Budget", "keys": ["budget"]},
                {"phrase": 2, "title": "Seasonality of the traffic", "keys": ["seasonality"]},
            ],
        }

    first = {
        "op": "append",
        "marks": [{"phrase": 1, "mark": "question_to_me"}],
        "tiles": [
            {"phrase": 1, "title": "Choice of sample size", "keys": ["sample size", "power"]}
        ],
    }
    script.keeper = [first, second]
    await say(meeting, 1, "Artur, how do you pick the sample size?")
    await say(meeting, 5, "We looked at the p-value and the seasonality.")
    talk = {
        i: (t["title"], t["keys"], t["size"])
        for i, t in meeting.tiles.items()
        if t["group"] == "talk"
    }
    assert talk == {
        "talk-1": ("Choice of sample size", ["sample size"], "large"),
        "talk-2": ("Seasonality of the traffic", ["seasonality"], "sticker"),
    }
    assert seen[0]["tiles"] == ["p", "Choice of sample size"]
    # The title is the keeper's wording: no phrase of the talk on screen (win-17).
    assert not {t[0] for t in talk.values()} & {p["text"] for p in meeting.phrases.values()}
    # Later phrases give it signals like any other tile.
    await say(meeting, 9, "And the seasonality, what about it?")
    assert sizes(meeting)["talk-2"] == "large"
    await meeting.finish()
    # A replay of the phrases makes the tiles from the talk again from the keeper; it does not
    # copy them from the log. With no keeper in reach it makes none.
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == {"p": "sticker"}


async def test_win_02_03_details_are_written_once_from_your_note(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    note = config.kb / "notes" / "sync" / "ab-test.md"
    note.parent.mkdir(parents=True)
    note.write_text("---\nscope: company\n---\n# A/B tests\n\nPower 0.8 at alpha 0.05.\n")
    (tmp_path / "secret.md").write_text("not part of the knowledge base")
    add_tile(meeting, "ab", ["A/B test"], source="notes/sync/ab-test.md")
    add_tile(meeting, "p", ["A/B test", "p-value"], source="../secret.md")
    add_tile(meeting, "far", ["budget"])
    await say(meeting, 1, "Did the A/B test reach significance?")
    seen: list[dict[str, Any]] = []

    def written(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material)
        # A document that was not listed is no source.
        return {"explain": "Power 0.8 at alpha 0.05.", "example": "Two buttons.", "sources": [1, 9]}

    script.details = [written, lambda m: seen.append(m) or {"explain": "The p-value."}]
    meeting.focus("ab", "12:00:02.0")
    await asyncio.gather(*meeting.gathered.tasks)
    assert seen[0]["note"] == note.read_text()
    assert seen[0]["said"] == [{"name": "Anna", "text": "Did the A/B test reach significance?"}]
    assert [d["path"] for d in seen[0]["documents"]] == ["notes/sync/ab-test.md", "../secret.md"]
    assert meeting.tiles["ab"]["details"] == {
        "explain": "Power 0.8 at alpha 0.05.",
        "example": "Two buttons.",
        "sources": [{"path": "notes/sync/ab-test.md", "title": "ab"}],
    }
    # Let go and gather again: the details show at once and are not written again.
    meeting.focus(None, "12:00:03.0")
    meeting.focus("ab", "12:00:04.0")
    assert not meeting.gathered.tasks
    # Another tile gets its own; a source outside the knowledge base is never read.
    meeting.focus("p", "12:00:05.0")
    await meeting.finish()
    assert seen[1]["note"] == ""
    assert [stage for _, stage in script.calls].count("details") == 2
    again = await replay(read_log(meeting.log.path), tmp_path / "again.jsonl", config)
    assert again.tiles["ab"]["details"] == meeting.tiles["ab"]["details"]


FLOW = "flowchart LR\n  A[Request] --> B[Cache]\n  B --> C[Database]"


async def test_a_diagram_comes_with_the_details_and_replays(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "cache", ["cache"])
    add_tile(meeting, "long", ["budget"])
    # A %% line may carry a directive that changes the renderer's settings: it is dropped.
    directive = '%%{init: {"securityLevel": "loose"}}%%\n'
    script.details = [
        lambda m: {"explain": "Reads go through the cache.", "diagram": directive + FLOW},
        lambda m: {"explain": "Too long to draw.", "diagram": "flowchart LR\n" + "A-->B\n" * 400},
    ]
    meeting.focus("cache", "12:00:01.0")
    await asyncio.gather(*meeting.gathered.tasks)
    meeting.focus("long", "12:00:02.0")
    await meeting.finish()
    details = {e["tile"]: e for e in read_log(meeting.log.path) if e["type"] == "details"}
    assert details["cache"]["diagram"] == FLOW
    assert "diagram" not in details["long"]
    assert numbers(read_log(meeting.log.path))["tiles"]["diagrams"] == 1
    again = await replay(read_log(meeting.log.path), tmp_path / "again.jsonl", config)
    assert again.tiles["cache"]["diagram"] == FLOW


async def test_a_diagram_that_does_not_parse_is_logged_once_and_counted(
    tmp_path: Path, config: Config, script: Script
) -> None:
    script.details = [
        lambda m: {"explain": "Reads go through the cache.", "diagram": "flowchart ->"}
    ]
    pack = config.kb / "packs" / "call"
    pack.mkdir(parents=True)
    (pack / "agenda.md").write_text("# Agenda\n- Cache\n- Budget\n")
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        tile = next(m for m in rig.messages if m["type"] == "tile")["id"]
        await rig.send(rig.page, type="focus", tile=tile)
        sent = await rig.wait("details")
        assert sent["diagram"] == "flowchart ->" and sent["explain"]
        # The page could not draw it, and a page that opens later fails on it again.
        for _ in range(2):
            await rig.send(
                rig.page, type="diagram_failed", tile=tile, error="Parse error on line 1"
            )
        # A tile with no diagram logs nothing.
        other = [m for m in rig.messages if m["type"] == "tile"][1]["id"]
        await rig.send(rig.page, type="diagram_failed", tile=other, error="made up")
        await asyncio.sleep(0.2)
        m = rig.hub.meeting
        assert m is not None
        failed = [e for e in read_log(m.log.path) if e["type"] == "diagram_failed"]
        assert [(e["tile"], e["error"]) for e in failed] == [(tile, "Parse error on line 1")]
        await rig.send(rig.page, type="debug", on=True)
        debug = await rig.wait("debug")
        assert (debug["tiles"]["diagrams"], debug["tiles"]["diagrams_failed"]) == (1, 1)


async def test_a_removed_tile_cancels_its_details_call(meeting: Meeting, script: Script) -> None:
    add_tile(meeting, "gone", ["budget"])
    add_tile(meeting, "pack", ["hiring"], source="notes/sync/hiring.md")
    add_tile(meeting, "whole", ["release"])
    meeting.tiles["whole"]["points"] = ["date", "rollback"]
    removals = {
        "gone": lambda: meeting.dismiss("gone", "12:00:02.0"),
        "pack": lambda: meeting.swap_notes("sync", [], "12:00:02.0"),
        "whole": lambda: meeting.divide("whole", "12:00:02.0"),
    }
    for tile_id, remove in removals.items():
        meeting.focus(tile_id, "12:00:01.0")
        (task,) = meeting.gathered.tasks
        remove()
        assert tile_id not in meeting.tiles and not meeting.gathered.tasks
        await asyncio.sleep(0)
        assert task.cancelled()
    await meeting.finish()
    assert "details" not in [stage for _, stage in script.calls]


async def test_a_tile_removed_while_the_meeting_finishes_does_not_break_the_finish(
    meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "gone", ["budget"])
    started, release = threading.Event(), threading.Event()

    def slow(material: dict[str, Any]) -> dict[str, Any]:
        started.set()
        release.wait(5)
        return {"explain": "Late."}

    script.details = [slow]
    meeting.focus("gone", "12:00:01.0")
    finishing = asyncio.create_task(meeting.finish())
    await asyncio.to_thread(started.wait, 5)
    meeting.dismiss("gone", "12:00:02.0")
    try:
        await finishing
    finally:
        release.set()
    assert meeting.ended


async def test_pack_01_the_packs_terms_go_to_speech_to_text(
    tmp_path: Path, config: Config, script: Script
) -> None:
    backend = config.kb / "packs" / "backend"
    backend.mkdir(parents=True)
    (backend / "PACK.md").write_text("# Backend\n")
    (backend / "terms.txt").write_text("Kafka\n\n  Artur \nPostgreSQL\n")
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(kind="interview", pack="backend", title="Acme")
    assert rig.speech.texts[0]["words"] == ["Artur", "Артур", "Kafka", "PostgreSQL"]


async def test_win_07_14_an_interview_loads_its_type_and_can_change_it(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(meeting_module, "KEEPER_EVERY_S", 0.2)
    backend = config.kb / "packs" / "backend"
    (backend / "skills" / "system-design").mkdir(parents=True)
    (backend / "PACK.md").write_text("# Backend\n")
    (backend / "skills" / "system-design" / "SKILL.md").write_text(
        "Design a service.\n\nParts, a diagram, 2 trade-offs.\n"
    )
    notes = config.kb / "notes" / "data-scientist"
    notes.mkdir(parents=True)
    (notes / "ab.md").write_text("---\nscope: interview\ntags: [A/B test]\n---\n# A/B tests\n")
    (config.kb / "notes" / "backend").mkdir()
    (config.kb / "notes" / "backend" / "queues.md").write_text(
        "---\nscope: interview\ntags: [Kafka]\n---\n# Queues\n"
    )
    seen: list[list[dict[str, str]]] = []

    def first(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material["skills"])
        return {
            "op": "append",
            # Not a skill of the Data Scientist pack: the mark stays, the skill goes.
            "marks": [{"phrase": 1, "mark": "question_to_me", "skill": "system-design"}],
            "tiles": [{"phrase": 1, "title": "Test length", "keys": ["how long"]}],
        }

    def second(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material["skills"])
        return {
            "op": "append",
            "marks": [{"phrase": 2, "mark": "question_to_me", "skill": "system-design"}],
        }

    script.keeper = [first, second]
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="Acme", profile="company", kind="interview")
        assert [t["title"] for t in (await rig.wait("brief"))["tiles"]] == ["A/B tests"]
        await rig.start(title="Acme", kind="interview")
        state = rig.last_state()
        assert (state["kind"], state["pack"]) == ("interview", "data-scientist")
        assert state["packs"] == {"backend": "Backend", "data-scientist": "Data Scientist"}
        await rig.say("Artur, how long should the A/B test run?")
        await until(lambda: "talk-1" in (rig.hub.meeting.tiles if rig.hub.meeting else {}))
        m = rig.hub.meeting
        assert m
        outline = [(s["id"], s["title"]) for s in m.outline.view()]

        await rig.send(rig.page, type="pack", pack="backend")
        assert rig.last_state()["pack"] == "backend"
        await rig.say("Artur, how would you design the event collector?", start=3)
        await until(lambda: len(seen) == 2)
        await until(lambda: len(m.marks) == 2)
        assert [s["name"] for s in seen[0]] == ["behaviour", "case", "coding", "estimate", "plain"]
        assert seen[1] == [{"name": "system-design", "when": "Design a service."}]
        assert [(k["phrase"], k.get("skill")) for k in m.marks] == [(1, None), (2, "system-design")]
        # The outline and the tiles from the talk stay; the notes are those of the new type.
        assert [(s["id"], s["title"]) for s in m.outline.view()] == outline
        assert {t["title"] for t in m.tiles.values()} == {"Queues", "Test length"}
        assert m.tiles["prep-backend-1"]["source"] == "notes/backend/queues.md"
        # Back to the first type and its notes; nothing changes for the type already in use.
        await rig.send(rig.page, type="pack", pack="data-scientist")
        await rig.send(rig.page, type="pack", pack="data-scientist")
        assert {t["title"] for t in m.tiles.values()} == {"A/B tests", "Test length"}
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    again = await replay(read_log(m.log.path), tmp_path / "again.jsonl", config, phrases_only=True)
    assert {t["title"] for t in again.tiles.values() if t["group"] == "prep"} == {"A/B tests"}


async def test_a_meeting_has_no_interview_type(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Mobile sync", pack="backend")
        await rig.send(rig.page, type="pack", pack="data-scientist")
        m = rig.hub.meeting
        assert m and (m.header["kind"], m.pack, m.skills) == ("meeting", "mobile-sync", [])
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")


def by_meaning(meeting: Meeting) -> list[str]:
    """A stand-in embedding model: text about splitting users is close to the A/B test note."""
    embedded: list[str] = []

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        embedded.append(text)
        about = any(w in text.lower() for w in ("split", "сплит", "a/b"))
        return ([1.0, 0.1] if about else [0.1, 1.0]), 1

    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    assert meeting.gate
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)
    return embedded


async def test_pack_05_a_key_word_and_a_close_embedding_make_a_card(meeting: Meeting) -> None:
    embedded = by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test", "сплит-тест"])
    add_tile(meeting, "far", ["budget"])
    await say(meeting, 1, "Мы запускали сплит-тест на прошлой неделе.")
    assert sizes(meeting) == {"ab": "card", "far": "word"}
    signals = [(e["tile"], e["why"]) for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [("ab", "others"), ("ab", "embedding")]
    # Each tile is embedded once, then only the phrases, bare and with their section in front.
    await say(meeting, 3, "Something else entirely.")
    assert len(embedded) == 6


async def test_pack_06_only_a_close_embedding_gives_a_sticker(meeting: Meeting) -> None:
    by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "We split the users at random into two groups?")
    assert sizes(meeting) == {"ab": "sticker"}
    meeting.focus("ab", "12:00:02.0")
    assert meeting.focused == "ab"


async def test_a_note_is_matched_by_its_full_text_not_only_its_title(meeting: Meeting) -> None:
    embedded = by_meaning(meeting)
    meeting.emit("pack", pack="growth", skills=[])
    note = meeting.config.kb / "notes" / "growth" / "experiments.md"
    note.parent.mkdir(parents=True)
    note.write_text(
        "---\nscope: company\n---\n# Experiments\n\nHow we learn.\n\n"
        "## Method\n\nSplit the users at random.\n"
    )

    def vectors(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.1] if "split" in t.lower() else [0.1, 1.0] for t in texts]

    index.update(meeting.config.kb, vectors, "e")
    add_tile(meeting, "experiments", ["experiments"], source="notes/growth/experiments.md")
    await say(meeting, 1, "Do we split the users into two groups?")
    assert sizes(meeting) == {"experiments": "sticker"}
    # The note's vector comes from the index; only the phrases are embedded in the call.
    assert not [t for t in embedded if "experiments" in t.lower()]


async def test_pack_08_your_own_phrase_gives_one_weak_signal_by_meaning_too(
    meeting: Meeting,
) -> None:
    by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test"])
    add_tile(meeting, "split", ["holdout"])
    await say(meeting, 1, "I ran an A/B test with a holdout split.", name="You")
    assert sizes(meeting) == {"ab": "sticker", "split": "sticker"}
    signals = [(e["tile"], e["why"]) for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [("ab", "own"), ("split", "own")]


async def test_a_phrase_is_matched_with_its_root_and_open_section_in_front(
    meeting: Meeting,
) -> None:
    embedded = by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "Hello all.")
    meeting.emit("outline", t=stamp(2), op="new", id=2, title="Split testing", **{"from": 2})
    meeting.emit("outline", t=stamp(2), op="sub", id=3, parent=2, title="Results", **{"from": 2})
    await say(meeting, 3, "The second group converted better.")
    # The bare phrase says nothing about the tile; under its section titles it is close.
    assert sizes(meeting) == {"ab": "sticker"}
    # The bare phrase is embedded too: the topic-shift flag compares bare phrases.
    assert embedded[-2:] == [
        "The second group converted better.",
        "Split testing Results The second group converted better.",
    ]


async def test_a_tile_tied_to_the_open_section_gets_a_stronger_signal(meeting: Meeting) -> None:
    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        if "half" in text:
            return [0.55, 0.835], 1  # 0.55 from the tile: below CLOSE_ABOVE on its own
        return ([1.0, 0.0] if "a/b" in text.lower() else [0.0, 1.0]), 1

    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    assert meeting.gate
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "We ran the A/B test.")
    await say(meeting, 3, "A half related answer.")
    meeting.action("new_section", stamp(4))
    # In a new section no phrase has given the tile a signal yet.
    await say(meeting, 5, "Another half related answer.")
    signals = [
        (e["phrase"], e["why"], e.get("boost"))
        for e in read_log(meeting.log.path)
        if e["type"] == "signal"
    ]
    assert signals == [(1, "others", None), (1, "embedding", None), (2, "embedding", 1.2)]


async def test_win_11_the_last_preset_of_a_title_is_offered(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Acme", kind="interview")
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
        rig.messages.clear()
        await rig.send(rig.page, type="brief", title="Acme", profile="company")
        assert (await rig.wait("brief"))["preset"] == {
            "kind": "interview",
            "profile": "interview",
            "pack": "data-scientist",
        }
        rig.messages.clear()
        await rig.send(rig.page, type="brief", title="Other", profile="company")
        assert (await rig.wait("brief"))["preset"] is None
    # A private meeting leaves no trace of its title.
    async with Rig(tmp_path, config, Script()) as rig:
        await rig.start(title="Secret", profile="private")
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    assert "Secret" not in (config.kb / "presets.json").read_text()


def test_each_role_is_one_command(
    tmp_path: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []

    def execve(path: str, argv: list[str], env: dict[str, str]) -> None:
        started.append(argv)
        assert env["SUFLER_CPU_WHISPER"] == "small"
        raise SystemExit(0)

    class Child:
        def __init__(self, argv: list[str], env: dict[str, str]) -> None:
            started.append(argv)
            assert env["SUFLER_CPU_WHISPER"] == "small"

        def terminate(self) -> None:
            started.append(["terminated"])

        def wait(self) -> None:
            pass

    monkeypatch.setattr(cli.os, "execve", execve)
    plugged = config_module.Machine(gpu=False, mains=True)
    monkeypatch.setattr(config_module, "this_machine", lambda: plugged)
    monkeypatch.setattr(cli.subprocess, "Popen", Child)
    monkeypatch.setattr(cli, "_run", lambda args, config: started.append(["hub"]) or 0)
    script = str(cli.SPEECH_SCRIPT)
    with pytest.raises(SystemExit):
        cli._serve(argparse.Namespace(role="server"), config)
    assert started == [[script, "--host", "0.0.0.0"]]  # speech for your network

    started.clear()
    laptop = replace(
        config, speech=SpeechConfig("ws://127.0.0.1:8790", server="ws://10.0.0.7:8790")
    )
    assert cli._serve(argparse.Namespace(role="laptop"), laptop) == 0
    assert started == [[script], ["hub"], ["terminated"]]

    started.clear()
    battery = config_module.Machine(gpu=False, mains=False)
    monkeypatch.setattr(config_module, "this_machine", lambda: battery)
    assert cli._serve(argparse.Namespace(role="laptop"), laptop) == 0
    assert started == [["hub"]]  # on battery with no GPU no speech service runs here

    started.clear()
    no_own = replace(config, speech=SpeechConfig("", server="ws://10.0.0.7:8790"))
    assert cli._serve(argparse.Namespace(role="laptop"), no_own) == 0
    assert started == [["hub"]]


def test_the_laptop_starts_its_speech_service_again_when_it_stopped(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    class Crashed:
        def __init__(self, argv: list[str], env: dict[str, str]) -> None:
            started.append("speech")

        def poll(self) -> int:
            return 1

        def terminate(self) -> None:
            pass

        def wait(self) -> None:
            pass

    plugged = config_module.Machine(gpu=False, mains=True)
    monkeypatch.setattr(config_module, "this_machine", lambda: plugged)
    monkeypatch.setattr(cli.subprocess, "Popen", Crashed)
    monkeypatch.setattr(cli, "_run", lambda args, config: time.sleep(0.3) or 0)
    laptop = replace(
        config,
        speech=SpeechConfig("ws://127.0.0.1:8790"),
        settings=replace(config.settings, power_check_s=0.05),
    )
    assert cli._serve(argparse.Namespace(role="laptop"), laptop) == 0
    assert len(started) >= 3

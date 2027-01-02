"""Where speech runs (laptop, server, kept for later) and what happens to kept sound."""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from conftest import Script, logged, until
from hub_rig import FakeSpeech, Rig, free_port
from websockets.asyncio.server import Server, serve

from sufler import config as config_module
from sufler import sound as sound_module
from sufler.config import (
    Config,
    Machine,
    Settings,
    SpeechConfig,
)
from sufler.hub import Hub


def test_speech_runs_on_the_best_option_the_laptop_has() -> None:
    both = SpeechConfig("ws://127.0.0.1:8790", server="ws://10.0.0.7:8790")
    laptop = ("ws://127.0.0.1:8790",)
    cases = {
        Machine(gpu=True, mains=False): [("server GPU", both.server), ("laptop GPU", *laptop)],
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
            done = await rig.stop()
        finally:
            listening.close()
            await listening.wait_closed()
    transcript = (Path(done["folder"]) / "transcript.md").read_text()
    assert "**Person 1**: The laptop hears Anna." in transcript
    assert "**Boris**: The server hears Boris." in transcript
    assert {"type": "label", "voice": "v1", "name": "Boris"} in server.texts


async def test_a_recorder_that_ends_on_its_own_starts_again(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sound_module, "RECORDER_RETRY_S", 0.05)
    starts: list[str] = []

    def recorder(device: str) -> list[str]:
        starts.append(device)
        # The first recorder, the microphone's, dies at once, like parec when the sound server
        # restarts; the others keep running.
        return [sys.executable, "-c", f"import time; time.sleep({0 if len(starts) == 1 else 60})"]

    async with Rig(tmp_path, config, script) as rig:
        rig.hub.recorder = recorder
        await rig.send(rig.page, type="start", title="Sync")
        await until(lambda: len(starts) == 3)
        assert starts[0] == starts[2]
        assert "recorder of the microphone stopped" in rig.hub.sound_trouble
        await asyncio.sleep(0.3)
        assert len(starts) == 3  # a recorder that keeps running is not started again
        await rig.stop()


async def test_a_laptop_with_a_gpu_needs_its_own_speech_only_when_the_server_goes(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    port = free_port()
    server, listening = await started_speech(port)
    async with Rig(tmp_path, config, script, server=f"ws://127.0.0.1:{port}") as rig:
        await rig.send(rig.page, type="brief", title="Sync")
        assert not rig.hub.own_speech_needed(gpu=True)  # the server comes first
        await rig.send(rig.page, type="start", title="Sync")
        await until(lambda: rig.last_state()["speech"] == "server GPU")
        assert server.connected.is_set() and rig.speech.ws is None  # the laptop is not asked
        assert not rig.hub.own_speech_needed(gpu=True)
        listening.close()
        await listening.wait_closed()
        await until(lambda: rig.last_state()["speech"] == "laptop GPU")
        assert rig.hub.own_speech_needed(gpu=True)


class CallSound:
    """What the hub reads of a call's sound to decide on the laptop's speech service."""

    def __init__(self, option: str) -> None:
        self.option, self.cpu_ok = option, False


def test_the_laptop_speech_service_runs_while_a_call_needs_it_and_a_while_after(
    tmp_path: Path, config: Config
) -> None:
    settings = replace(config.settings, speech_idle_s=0.2)
    no_server = replace(config, speech=SpeechConfig("ws://127.0.0.1:8790"), settings=settings)
    hub = Hub(no_server, state=tmp_path)
    assert not hub.own_speech_needed(gpu=True)
    hub.form_at = time.monotonic()  # the start form asked for its brief
    assert not hub.own_speech_needed(gpu=False)  # the CPU waits for you to accept it
    assert hub.own_speech_needed(gpu=True)  # no server: the models load while you fill it in
    time.sleep(0.25)
    assert not hub.own_speech_needed(gpu=True)

    call = CallSound(sound_module.KEEP)
    hub.sound = cast(sound_module.Sound, call)
    assert not hub.own_speech_needed(gpu=False)
    call.cpu_ok = True
    assert hub.own_speech_needed(gpu=False)
    call.option = sound_module.SERVER_GPU
    assert hub.own_speech_needed(gpu=False)  # still within speech_idle_s
    time.sleep(0.25)
    assert not hub.own_speech_needed(gpu=False)
    hub.sound = None
    hub.kept_sounds.add(cast(sound_module.Sound, CallSound(sound_module.KEEP)))
    assert hub.own_speech_needed(gpu=True)  # an ended call's kept sound waits for its text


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
        assert rig.last_state()["speech"] == "keep"  # kept until its text is in, then deleted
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


async def test_a_private_call_asks_for_the_cpu_and_keeps_its_sound_meanwhile(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=True)) as rig:
        await rig.send(rig.page, type="start", title="Sync", profile="private")
        await until(lambda: rig.last_state()["speech"] == "keep" and rig.last_state()["cpu_ask"])
        assert rig.last_state()["speech"] == "keep" and rig.last_state()["cpu_ask"]
        assert len(await kept_spans(rig)) == 1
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
        await rig.stop()
    config.kb.mkdir(parents=True, exist_ok=True)
    (config.kb / "settings.json").write_text('{"speech_check_s": 5}')
    (tmp_path / "hq").mkdir()
    async with Rig(tmp_path / "hq", config, script, machine=on_mains) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        await until(lambda: rig.last_state()["cpu_ask"])
        assert rig.last_state()["cpu_ask"]
        await rig.send(rig.page, type="always_hq")
        assert not rig.last_state()["cpu_ask"]
        await rig.stop()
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
        done = await rig.stop()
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
        done = await rig.stop()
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
        await rig.stop()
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


async def test_kept_sound_no_service_takes_after_a_restart_needs_the_laptop_speech_service(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.stop()
    restarted = Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False))
    async with restarted as rig:
        assert rig.hub.kept_sounds
        await until(lambda: rig.hub.own_speech_needed(gpu=True))
        assert rig.hub.speech_nudge.is_set()
        assert rig.hub.speech_option != sound_module.KEEP  # not taken for a live call's option


async def test_a_call_made_private_later_deletes_the_sound_kept_before(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.send(rig.page, type="action", name="private")
        assert await kept_spans(rig) == []
        await rig.stop()
    assert not list((tmp_path / "kept").iterdir())


async def stopped_with_kept_sound(tmp_path: Path, config: Config, script: Script) -> Path:
    """A call stopped on battery with sound kept, and the hub stopped while it waits."""
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync")
        assert len(await kept_spans(rig)) == 1
        await rig.stop()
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
    lost = logged(folder / "events.jsonl", "kept_lost")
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
        await rig.stop()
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
    lost = logged(folder / "events.jsonl", "kept_lost")
    assert [e["reason"] for e in lost] == ["it was older than 7 days"]


async def test_a_private_call_keeps_its_sound_until_its_text_is_in(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sound_module, "RETRY_S", 0.1)
    async with Rig(tmp_path, config, script, machine=Machine(gpu=False, mains=False)) as rig:
        await rig.send(rig.page, type="start", title="Sync", profile="private")
        assert len(await kept_spans(rig)) == 1
        rig.speech.last_words = ["Said while no service answered."]
        rig.machine = Machine(gpu=True, mains=True)
        meeting = rig.hub.meeting
        assert meeting
        await until(lambda: any(p.get("kept") for p in meeting.phrases.values()))
        assert not await kept_spans(rig)  # deleted once its text is in
        await rig.stop()


async def test_a_voice_named_after_the_speech_service_stopped_starts_it_again(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=Settings(speech_check_s=0.1))
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Standup")
        await rig.say("We ship on Friday.", "v2", 1)
        await rig.stop()
        port = next(iter(rig.speech_server.sockets)).getsockname()[1]
        rig.speech_server.close()  # stopped after speech_idle_s with no call
        await rig.speech_server.wait_closed()
        await until(lambda: rig.hub.last_sound is not None and rig.hub.last_sound.ws is None)
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        await until(lambda: rig.last_state()["labels_waiting"] == 1)
        assert rig.hub.own_speech_needed(gpu=True)
        texts = len(rig.speech.texts)
        rig.speech_server = await serve(rig.speech.handle, "127.0.0.1", port)
        await until(lambda: rig.last_state()["labels_waiting"] == 0)
        label = {"type": "label", "voice": "v2", "name": "Boris", "print": [[1.0, 0.0], 3]}
        assert label in rig.speech.texts[texts:]


def test_free_gpu_stops_the_laptop_speech_service_unless_a_call_waits_for_it(
    tmp_path: Path, config: Config
) -> None:
    no_server = replace(config, speech=SpeechConfig("ws://127.0.0.1:8790"))
    hub = Hub(no_server, state=tmp_path)
    hub.form_at = time.monotonic()
    assert hub.own_speech_needed(gpu=True)
    hub.free_gpu()
    assert not hub.own_speech_needed(gpu=True)
    assert hub.speech_nudge.is_set()
    hub.kept_sounds.add(cast(sound_module.Sound, CallSound(sound_module.KEEP)))
    hub.free_gpu()
    assert hub.own_speech_needed(gpu=True)  # an ended call still waits for its text

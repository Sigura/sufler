from __future__ import annotations

import argparse
import asyncio
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import LOCAL, OUTSIDE, Script, batched, logged, make_config, say, stamp, until
from hub_rig import Rig
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus
from websockets.typing import Origin

from sufler import brief, cli
from sufler import config as config_module
from sufler import hub as hub_module
from sufler.config import (
    Config,
    ConfigError,
    Machine,
    Profile,
    ProviderConfig,
    SpeechConfig,
)
from sufler.events import read_log
from sufler.kb import KB, Scope, index
from sufler.meeting import Meeting
from sufler.replay import replay, score
from sufler.wire import ProviderError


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
        done = await rig.stop()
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
        await rig.stop()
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
        await rig.stop()
        await rig.start(title="Second")
        second = rig.hub.meeting
        assert second is not None and second.header["title"] == "Second"
        # A late call of the first one, as when its kept sound gets its text and files later.
        first._log_call(stage="summary", provider="late", model="m")
        calls = logged(second.log.path, "call")
        assert not [c for c in calls if c.get("provider") == "late"]


async def test_your_own_name_in_your_own_speech_raises_no_alert(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.say("This is Artur speaking.", voice="me")
        await rig.stop()
        assert [m for m in rig.messages if m["type"] == "alert"] == []


async def test_kb_06_summary_is_written_with_no_model_in_reach(
    tmp_path: Path, script: Script
) -> None:
    config = make_config(tmp_path, company=())
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        await rig.say("We ship on Friday.")
        done = await rig.stop()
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
        await rig.stop()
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
        await rig.stop()
    phrases = logged(log, "phrase")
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
    calls = logged(meeting.log.path, "call")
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
        done = await rig.stop()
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
        assert rig.hub.meeting
        log = rig.hub.meeting.log.path
        assert len(logged(log, "phrase")) == 7
        await until(lambda: logged(log, "flag"))
        flags = logged(log, "flag")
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
        assert rig.hub.meeting
        log = rig.hub.meeting.log.path
        await until(
            lambda: (
                fake.bytes[0] >= 32000
                and fake.bytes[1] >= 32000
                and len(logged(log, "phrase")) >= 3
            )
        )
        assert fake.bytes[0] >= 32000 and fake.bytes[1] >= 32000
        names = [(m["name"], m["text"]) for m in logged(log, "phrase")]
        # The transcript stays in the log: the page shows it only after the meeting.
        assert not [m for m in rig.messages if m["type"] == "phrase"]
        assert names == [
            ("Person 1", "Artur, can you take the release?"),
            ("You", "Yes, I will."),
            ("Person 2", "Then I do the notes."),
        ]
        assert [m["name"] for m in rig.messages if m["type"] == "alert"] == ["Artur"]
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        done = await rig.stop()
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
        done = await rig.stop()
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


async def test_win_11_the_last_preset_of_a_title_is_offered(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Acme", kind="interview")
        await rig.stop()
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
        await rig.stop()
    assert "Secret" not in (config.kb / "presets.json").read_text()


async def test_win_11_a_start_before_the_offer_takes_the_last_preset(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Acme", kind="interview")
        await rig.stop()
        # Enter pressed right after typing the title: the page had no time to offer the preset.
        rig.messages.clear()
        await rig.start(title="Acme", kind="meeting", profile="company", remembered=True)
        await until(lambda: rig.last_state()["listening"])
        assert (rig.last_state()["kind"], rig.last_state()["profile"]) == ("interview", "interview")
        await rig.stop()
        # A kind you chose by hand stays.
        rig.messages.clear()
        await rig.start(title="Acme", kind="meeting", profile="company", remembered=False)
        await until(lambda: rig.last_state()["listening"])
        assert (rig.last_state()["kind"], rig.last_state()["profile"]) == ("meeting", "company")
        await rig.stop()


async def test_stop_says_at_once_that_the_summary_is_being_written(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Sync")
        rig.messages.clear()
        await rig.stop()
        kinds = [
            (m["type"], m.get("stopping")) for m in rig.messages if m["type"] in ("state", "done")
        ]
        assert kinds[0] == ("state", True) and ("done", None) in kinds
        first = next(m for m in rig.messages if m["type"] == "state")
        assert not first["listening"] and not first["paused"]
        assert rig.last_state()["stopping"] is False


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
    monkeypatch.setattr(cli, "Hub", NeedyHub)
    monkeypatch.setattr(cli, "_run", lambda args, config, hub=None: started.append(["hub"]) or 0)
    script = str(cli.SPEECH_SCRIPT)
    with pytest.raises(SystemExit):
        cli._serve(argparse.Namespace(role="server"), config)
    assert started == [[script, "--host", "0.0.0.0"]]  # speech for your network

    started.clear()
    laptop = replace(
        config, speech=SpeechConfig("ws://127.0.0.1:8790", server="ws://10.0.0.7:8790")
    )
    assert cli._serve(LAPTOP, laptop) == 0
    assert started == [[script], ["hub"], ["terminated"]]

    started.clear()
    NeedyHub.needed = False
    assert cli._serve(LAPTOP, laptop) == 0
    assert started == [["hub"]]  # no call needs it: no models load
    NeedyHub.needed = True

    started.clear()
    battery = config_module.Machine(gpu=False, mains=False)
    monkeypatch.setattr(config_module, "this_machine", lambda: battery)
    assert cli._serve(LAPTOP, laptop) == 0
    assert started == [["hub"]]  # on battery with no GPU no speech service runs here

    started.clear()
    no_own = replace(config, speech=SpeechConfig("", server="ws://10.0.0.7:8790"))
    assert cli._serve(LAPTOP, no_own) == 0
    assert started == [["hub"]]


LAPTOP = argparse.Namespace(role="laptop", allow_host=[])


class NeedyHub:
    """The hub as `sufler serve` sees it: whether a call needs the laptop's speech service."""

    needed = True

    def __init__(self, config: Config, allow_hosts: tuple[str, ...]) -> None:
        self.speech_nudge = threading.Event()

    def own_speech_needed(self, gpu: bool) -> bool:
        return self.needed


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
    monkeypatch.setattr(cli, "Hub", NeedyHub)
    # A service that dies at once waits 0.05, 0.1, 0.2, 0.4 s between starts: about 5 starts
    # in 1.2 s, where a retry every check would make 24.
    monkeypatch.setattr(cli, "_run", lambda args, config, hub=None: time.sleep(1.2) or 0)
    laptop = replace(
        config,
        speech=SpeechConfig("ws://127.0.0.1:8790"),
        settings=replace(config.settings, power_check_s=0.05),
    )
    assert cli._serve(LAPTOP, laptop) == 0
    assert 3 <= len(started) <= 7, started


def test_the_hub_sends_the_page_the_log_events_it_shows() -> None:
    page = (Path(__file__).parent.parent / "web" / "page.ts").read_text()
    handled = set(re.findall(r'case "(\w+)":', page))
    # Messages of the hub itself, never written to the log.
    own = {"state", "reset", "brief", "details_text", "words_view", "rated", "replayed"}
    own |= {"outline_view", "coding_text", "done", "debug", "report"}
    assert handled - own == hub_module.FOR_PAGE


async def test_the_hub_serves_the_page_and_its_modules_only(
    tmp_path: Path, config: Config, script: Script
) -> None:
    def status(url: str) -> int:
        try:
            with urllib.request.urlopen(url) as reply:
                return int(reply.status)
        except urllib.error.HTTPError as exc:
            return exc.code

    async with Rig(tmp_path, config, script) as rig:
        base = f"http://127.0.0.1:{rig.port}"
        for path, code in [
            ("/", 200),
            ("/page.js", 200),
            ("/mermaid.js", 200),
            ("/missing.js", 404),
            ("/../hub.py", 404),
            ("/%2e%2e/hub.py", 404),
            ("/page.ts", 404),
        ]:
            assert await asyncio.to_thread(status, base + path) == code, path

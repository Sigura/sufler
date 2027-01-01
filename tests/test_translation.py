from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import LOCAL, OUTSIDE, Script, make_config, until

from sufler import config as config_module
from sufler import limits
from sufler.config import Config, ConfigError, Profile, ProviderConfig
from sufler.events import EventLog, read_log
from sufler.limits import take_slot
from sufler.meeting import Meeting
from sufler.provider import Gate
from sufler.replay import replay
from sufler.report import numbers
from sufler.wire import ProviderError, chat_once

T2A = ProviderConfig("nllb", "", "nllb-3.3b", local=True, kind="text2audio", dir="/t2a")


def make_meeting(
    tmp_path: Path, config: Config, script: Script, profile: str, realtime: bool
) -> Meeting:
    tmp_path.mkdir(parents=True, exist_ok=True)
    m = Meeting(EventLog(tmp_path / "events.jsonl"), config, None, realtime=realtime)
    m.gate = Gate(config.profile(profile), lambda **f: m.emit("call", **f), script)
    m.emit("meeting", date="2026-12-31", profile=profile, title="Sync", app="sound")
    return m


async def hear(m: Meeting, second: float, text: str, lang: str, name: str = "Anna") -> None:
    speaker = "me" if name == "You" else "others"
    await m.phrase(f"12:00:{second:04.1f}", speaker=speaker, name=name, lang=lang, text=text)


def translations(m: Meeting) -> list[dict[str, Any]]:
    return [e for e in read_log(m.log.path) if e["type"] == "translation"]


def translation_calls(m: Meeting) -> list[dict[str, Any]]:
    return [e for e in read_log(m.log.path) if e["type"] == "call" and e["stage"] == "translation"]


async def test_tr_01_others_speech_in_a_language_you_do_not_read_gets_a_translation(
    meeting: Meeting, script: Script
) -> None:
    await hear(meeting, 0, "Релиз в пятницу", "ru")
    await meeting.finish()
    [tr] = translations(meeting)
    assert tr["phrase"] == 1 and tr["name"] == "Anna" and tr["lang"] == "en"
    assert tr["text"] == "(en) Релиз в пятницу" and tr["ms"] >= 0
    [call] = translation_calls(meeting)
    assert call["provider"] == "local" and "ms" in call


async def test_your_own_speech_and_speech_you_read_get_no_translation(
    meeting: Meeting, script: Script
) -> None:
    await hear(meeting, 0, "Я скажу по-русски", "ru", name="You")
    await hear(meeting, 2, "Release is on Friday", "en")
    await meeting.finish()
    assert translations(meeting) == [] and translation_calls(meeting) == []


async def test_a_private_call_translates_with_local_providers_only(
    tmp_path: Path, script: Script
) -> None:
    config = make_config(tmp_path, (OUTSIDE, LOCAL))
    m = make_meeting(tmp_path, config, script, "company", realtime=False)
    script.down = {"outside"}
    await hear(m, 0, "Привет", "ru")
    # The outside provider fails, so the next one of the list answers.
    assert [c["provider"] for c in translation_calls(m)] == ["outside", "local"]

    private = make_meeting(tmp_path / "p", config, script, "private", realtime=False)
    private.gate = Gate(
        Profile("private", (OUTSIDE, LOCAL), False), lambda **f: private.emit("call", **f), script
    )
    await hear(private, 0, "Привет", "ru")
    assert [c["provider"] for c in translation_calls(private)] == ["local"]


async def test_the_translation_stage_calls_the_provider_its_profile_names(
    tmp_path: Path, script: Script
) -> None:
    config = make_config(tmp_path, (OUTSIDE, LOCAL))
    profile = Profile("company", (OUTSIDE, LOCAL), True, stages={"translation": LOCAL})
    m = make_meeting(tmp_path, config, script, "company", realtime=False)
    m.gate = Gate(profile, lambda **f: m.emit("call", **f), script)
    await hear(m, 0, "Привет", "ru")
    assert [c["provider"] for c in translation_calls(m)] == ["local"]
    assert ("outside", "translation") not in script.calls


async def test_a_late_translation_is_dropped_and_the_phrase_does_not_wait_for_it(
    tmp_path: Path, config: Config, script: Script
) -> None:
    config = replace(config, settings=replace(config.settings, translation_wait_s=0.1))
    m = make_meeting(tmp_path, config, script, "company", realtime=True)
    script.translate_s = 0.4
    start = time.monotonic()
    await hear(m, 0, "Релиз в пятницу", "ru")
    assert time.monotonic() - start < 0.1
    await m.finish()
    [tr] = translations(m)
    assert tr["late"] is True and "text" not in tr and tr["ms"] == 100
    # The report shows the drop in the translation delay.
    assert numbers(read_log(m.log.path))["delays"]["translation"]["worst"] == 100


async def test_replay_of_a_stored_log_gives_the_same_strip(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    await hear(meeting, 0, "Релиз в пятницу", "ru")
    await hear(meeting, 3, "Fine", "en", name="You")
    await hear(meeting, 6, "Откат через флаг", "ru", name="Boris")
    await meeting.finish()
    events = read_log(meeting.log.path)
    calls = len(script.calls)
    await replay(events, tmp_path / "replayed.jsonl", config)
    assert len(script.calls) == calls
    again = [e for e in read_log(tmp_path / "replayed.jsonl") if e["type"] == "translation"]
    assert again == translations(meeting)
    assert [(t["phrase"], t["name"]) for t in again] == [(1, "Anna"), (3, "Boris")]


async def test_a_text2audio_provider_translates_on_this_machine_also_in_private(
    tmp_path: Path, config: Config, script: Script
) -> None:
    asked: list[tuple[str, str, str, str]] = []

    def local(p: ProviderConfig, text: str, source: str, target: str) -> tuple[str, int]:
        asked.append((p.name, text, source, target))
        return f"[{target}] {text}", 0

    m = make_meeting(tmp_path, config, script, "private", realtime=False)
    m.gate = Gate(
        Profile("private", (T2A,), False),
        lambda **f: m.emit("call", **f),
        script,
        local_translate=local,
        local_warm=lambda p, source, target: None,
    )
    await hear(m, 0, "Привет", "ru")
    assert asked == [("nllb", "Привет", "ru", "en")]
    assert translations(m)[0]["text"] == "[en] Привет"
    assert [c["provider"] for c in translation_calls(m)] == ["nllb"]


async def test_a_text2audio_model_that_cannot_load_is_logged_when_warmed() -> None:
    logged: list[dict[str, Any]] = []
    gate = Gate(Profile("company", (T2A,), True), lambda **f: logged.append(f))
    await gate.warm(["ru"], "en")
    [call] = logged
    assert call["stage"] == "translation" and call["provider"] == "nllb"
    assert "cannot start text2audio in /t2a" in call["error"]


async def test_the_model_is_warmed_before_the_first_translation(
    tmp_path: Path, config: Config, script: Script
) -> None:
    done: list[str] = []
    m = make_meeting(tmp_path, config, script, "private", realtime=False)
    m.gate = Gate(
        Profile("private", (T2A,), False),
        lambda **f: m.emit("call", **f),
        script,
        local_translate=lambda p, text, source, target: (done.append("translate") or text, 0),
        local_warm=lambda p, source, target: done.append(f"warm {source}-{target}"),
    )
    await hear(m, 0, "Привет", "ru")
    await hear(m, 2, "Ещё", "ru")
    assert done == ["warm ru-en", "translate", "translate"]


def write_config(tmp_path: Path, providers: str, stages: str = "") -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        providers
        + '[profiles.company]\nproviders = ["giga", "nllb"]\n'
        + (f"[profiles.company.stages]\n{stages}" if stages else "")
        + '[profiles.private]\nproviders = ["nllb"]\n'
    )
    return path


def test_config_offers_chat_and_text2audio_translators(tmp_path: Path) -> None:
    providers = (
        '[providers.giga]\nurl = "https://api.aistudio.giga.chat/v1"\n'
        'model = "GigaChat-4-37B-A4B"\nkey_env = "GIGA_TOKEN"\n'
        '[providers.nllb]\nkind = "text2audio"\ndir = "~/text2audio"\nmodel = "nllb-3.3b"\n'
    )
    loaded = config_module.load(
        write_config(tmp_path, providers, 'translation = { provider = "giga" }\n')
    )
    company = loaded.profile("company")
    giga, nllb = company.providers
    assert giga.kind == "openai" and giga.can_chat and not giga.local
    assert nllb.local and nllb.dir == str(Path("~/text2audio").expanduser())
    assert company.stages["translation"].name == "giga"
    # A text2audio model runs on this machine, so the private profile may list it.
    assert [p.name for p in loaded.profile("private").providers] == ["nllb"]
    with pytest.raises(ConfigError, match="unknown kind 'claude'"):
        config_module.load(write_config(tmp_path, providers.replace('"text2audio"', '"claude"')))


async def test_a_text2audio_model_only_translates(
    tmp_path: Path, config: Config, script: Script
) -> None:
    m = make_meeting(tmp_path, config, script, "private", realtime=False)
    m.gate = Gate(
        Profile("private", (T2A, LOCAL), False),
        lambda **f: m.emit("call", **f),
        script,
        local_translate=lambda p, text, source, target: (text, 0),
        local_warm=lambda p, source, target: None,
    )
    await hear(m, 0, "Привет", "ru")
    await m.finish()
    calls = [e for e in read_log(m.log.path) if e["type"] == "call"]
    # The outline and the summary skip it; the translation takes it first.
    assert {c["provider"] for c in calls if c["stage"] != "translation"} == {"local"}
    assert [c["provider"] for c in calls if c["stage"] == "translation"] == ["nllb"]
    providers = (
        '[providers.giga]\nurl = "https://api.aistudio.giga.chat/v1"\nmodel = "GigaChat"\n'
        '[providers.nllb]\nkind = "text2audio"\ndir = "/t2a"\nmodel = "nllb-3.3b"\n'
    )
    with pytest.raises(ConfigError, match="which only translates"):
        config_module.load(write_config(tmp_path, providers, 'keeper = { provider = "nllb" }\n'))


async def test_phrases_that_come_while_a_translation_is_out_go_in_one_request(
    tmp_path: Path, config: Config, script: Script
) -> None:
    m = make_meeting(tmp_path, config, script, "company", realtime=True)
    script.translate_s = 0.2
    await hear(m, 0, "Раз", "ru")
    await until(lambda: any("translation" in kind for _, kind in script.calls))
    await hear(m, 1, "Два", "ru")
    await hear(m, 2, "Три", "ru")
    await m.finish()
    assert [t["text"] for t in translations(m)] == ["(en) Раз", "(en) Два", "(en) Три"]
    assert [kind for _, kind in script.calls if "translation" in kind] == [
        "translation",
        "translation batch",
    ]
    assert [c.get("phrases") for c in translation_calls(m)] == [1, 2]


async def test_a_batch_reply_that_loses_a_number_goes_to_the_next_provider(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path, (OUTSIDE, LOCAL))
    m = make_meeting(tmp_path, config, script, "company", realtime=True)
    real = script._reply

    def lossy(provider: ProviderConfig, system: str, material: str) -> tuple[str, int]:
        text, tokens = real(provider, system, material)
        if provider.name == "outside" and "numbered" in system:
            return text.split("\n", 1)[0], tokens
        return text, tokens

    monkeypatch.setattr(script, "_reply", lossy)
    script.translate_s = 0.2
    for i, text in enumerate(["Раз", "Два", "Три"]):
        await hear(m, i, text, "ru")
    await m.finish()
    assert sorted(t["text"] for t in translations(m)) == ["(en) Два", "(en) Раз", "(en) Три"]
    errors = [c for c in translation_calls(m) if "error" in c]
    assert [c["provider"] for c in errors] == ["outside"]
    assert "the numbers [1]" in errors[0]["error"]


async def test_a_provider_past_its_rpm_is_skipped_for_the_next_one(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    limited = replace(OUTSIDE, rpm=2)
    config = make_config(tmp_path, (limited, LOCAL))
    m = make_meeting(tmp_path, config, script, "company", realtime=False)
    for i, text in enumerate(["Раз", "Два", "Три"]):
        await hear(m, i, text, "ru")
    calls = [e for e in read_log(m.log.path) if e["type"] == "call"]
    # The outline's calls count against the same key as the translations.
    sent = [c for c in calls if c["provider"] == "outside" and "skipped" not in c]
    assert len(sent) == 2
    skipped = [c for c in calls if c.get("skipped")]
    assert skipped and {c["skipped"] for c in skipped} == {"2 requests a minute"}
    assert [t["text"] for t in translations(m)] == ["(en) Раз", "(en) Два", "(en) Три"]
    assert translation_calls(m)[-1]["provider"] == "local"


def test_the_limit_is_shared_through_a_file_by_every_process_of_one_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("LIMIT_TEST_KEY", "k1")
    one = ProviderConfig("one", "https://api.aistudio.giga.chat/v1", "a", "LIMIT_TEST_KEY", rpm=3)
    other = replace(one, name="other", url="https://api.aistudio.giga.chat", model="b")
    path = limits.limit_file(one)
    assert path == limits.limit_file(other)
    assert path.parent == tmp_path / "llm-limits" and len(path.stem) == 16
    # Another tool sent one request 30 s ago and one 70 s ago, which no longer counts.
    path.parent.mkdir(parents=True)
    path.write_text(f"{time.time() - 70:.3f}\n{time.time() - 30:.3f}\n")
    assert take_slot(one) and take_slot(other)
    assert not take_slot(one)
    assert len(path.read_text().split()) == 3
    monkeypatch.setenv("LIMIT_TEST_KEY", "k2")
    assert limits.limit_file(one) != path and take_slot(one)


def test_a_429_teaches_the_key_a_lower_limit_that_climbs_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    class Refuse(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(429)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    giga = ProviderConfig("giga", f"http://127.0.0.1:{server.server_address[1]}/v1", "m", rpm=20)
    try:
        # Six requests are counted, as the Gate counts each before sending; the sixth is refused.
        for _ in range(6):
            assert take_slot(giga)
        with pytest.raises(ProviderError, match="returned 429"):
            chat_once(giga, "Translate", "Hello")
    finally:
        server.shutdown()
    path = limits.limit_file(giga)
    lines = path.read_text().splitlines()
    # Five requests went through this minute and the sixth was refused: the key allows five.
    assert lines[6].startswith("limit 5 ")
    assert float(lines[7].split()[1]) == pytest.approx(float(lines[0]) + 60, abs=0.01)
    assert not take_slot(giga)
    # Two minutes later the pause is over and the limit has climbed to seven.
    past = time.time() - 120
    path.write_text(
        "".join(f"{past + i:.3f}\n" for i in range(3)) + f"limit 5 {past:.3f}\nfull {past:.3f}\n"
    )
    assert [take_slot(giga) for _ in range(8)] == [True] * 7 + [False]
    assert path.read_text().splitlines()[-1].startswith("limit 5 ")
    # Once it climbs back to rpm the learned limit is forgotten.
    path.write_text(f"limit 5 {time.time() - 20 * 60:.3f}\n")
    assert take_slot(giga)
    assert "limit" not in path.read_text()


def test_retry_after_sets_the_pause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    giga = ProviderConfig("giga", "https://api.aistudio.giga.chat/v1", "m", rpm=20)
    assert take_slot(giga)
    limits.note_refused(giga, "120")
    full = float(limits.limit_file(giga).read_text().split("full ")[1])
    assert full == pytest.approx(time.time() + 120, abs=1)


def card(m: Meeting, tile_id: str, line: str) -> None:
    group = tile_id.split("-")[0]
    m.emit("tile", op="add", id=tile_id, group=group, size="card", title=tile_id, line=line,
           points=[], keys=[tile_id], source="")  # fmt: skip


def card_lines(m: Meeting) -> list[dict[str, Any]]:
    return [e for e in read_log(m.log.path) if e["type"] == "card_line"]


async def test_a_card_gets_its_line_in_the_language_the_others_speak(
    meeting: Meeting, script: Script
) -> None:
    """You read English; the others speak Russian. A card shown before they spoke and one added
    after both get their line in Russian, to say aloud, after the card itself."""
    card(meeting, "prep-1", "Crash rate fell to 0.2%")
    await hear(meeting, 0, "Какой сейчас процент падений?", "ru")
    card(meeting, "talk-1", "The old build stays ready")
    card(meeting, "talk-2", "")
    card(meeting, "last-3", "Anna, 2026-12-24")
    await meeting.finish()
    said = {e["tile"]: e for e in card_lines(meeting)}
    assert set(said) == {"prep-1", "talk-1"}
    assert (
        said["prep-1"]["lang"] == "ru" and said["prep-1"]["text"] == "(ru) Crash rate fell to 0.2%"
    )
    assert said["talk-1"]["text"] == "(ru) The old build stays ready"
    log = [(e["type"], e.get("id") or e.get("tile")) for e in read_log(meeting.log.path)]
    assert log.index(("tile", "talk-1")) < log.index(("card_line", "talk-1"))
    assert meeting.tiles["prep-1"]["call_line"] == "(ru) Crash rate fell to 0.2%"


async def test_tr_09_a_call_in_the_language_you_read_keeps_cards_in_one_language(
    meeting: Meeting, script: Script
) -> None:
    card(meeting, "prep-1", "Crash rate fell to 0.2%")
    await hear(meeting, 0, "What is the crash rate now?", "en")
    await hear(meeting, 2, "Я отвечу по-русски", "ru", name="You")
    await meeting.finish()
    assert card_lines(meeting) == []


async def test_a_card_line_in_a_language_the_others_left_is_not_shown(
    meeting: Meeting, script: Script
) -> None:
    card(meeting, "prep-1", "Crash rate fell to 0.2%")
    # The Russian wording is asked for, then the others go back to English before it comes.
    for n, lang in enumerate(["ru", "en", "en"], 1):
        meeting.emit("phrase", t=f"12:00:0{n}.0", id=n, speaker="others", name="Anna", lang=lang,
                     text="...")  # fmt: skip
    await meeting.finish()
    assert card_lines(meeting) == []


async def test_one_phrase_in_another_language_does_not_change_the_cards(
    meeting: Meeting, script: Script
) -> None:
    """A misheard phrase or a quote: the others' language changes on the second phrase in a row."""
    await hear(meeting, 0, "Какой сейчас процент падений?", "ru")
    card(meeting, "prep-1", "Crash rate fell to 0.2%")
    # The Russian line comes before the others switch: a slower one is dropped as late, by design.
    await asyncio.gather(*meeting.subtitles.tasks)
    await hear(meeting, 2, "Rollback", "en")
    await hear(meeting, 4, "Откат готов?", "ru")
    await hear(meeting, 6, "Yes, the old build is ready.", "en")
    assert meeting.subtitles.call_lang == "ru"
    await hear(meeting, 8, "And the release is on Friday.", "en")
    assert meeting.subtitles.call_lang == "en"
    await meeting.finish()
    assert [e["lang"] for e in card_lines(meeting)] == ["ru"]

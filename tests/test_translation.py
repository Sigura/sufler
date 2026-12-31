from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import LOCAL, OUTSIDE, Script, make_config

from sufler import config as config_module
from sufler import provider as provider_module
from sufler.config import Config, ConfigError, Profile, ProviderConfig
from sufler.events import EventLog, read_log
from sufler.meeting import Meeting
from sufler.provider import Gate, ProviderError, chat_once
from sufler.replay import replay
from sufler.report import numbers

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


def test_config_offers_gigachat_and_text2audio_translators(tmp_path: Path) -> None:
    providers = (
        '[providers.giga]\nkind = "gigachat"\nmodel = "GigaChat"\nkey_env = "GIGA_TOKEN"\n'
        'ca_file = "~/ca.crt"\n'
        '[providers.nllb]\nkind = "text2audio"\ndir = "~/text2audio"\nmodel = "nllb-3.3b"\n'
    )
    loaded = config_module.load(
        write_config(tmp_path, providers, 'translation = { provider = "giga" }\n')
    )
    company = loaded.profile("company")
    giga, nllb = company.providers
    assert giga.url == "https://gigachat.devices.sberbank.ru/api/v1"
    assert giga.ca_file == str(Path("~/ca.crt").expanduser()) and not giga.local
    assert nllb.local and nllb.dir == str(Path("~/text2audio").expanduser())
    assert company.stages["translation"].name == "giga"
    # A text2audio model runs on this machine, so the private profile may list it.
    assert [p.name for p in loaded.profile("private").providers] == ["nllb"]
    with pytest.raises(ConfigError, match="unknown kind 'claude'"):
        config_module.load(write_config(tmp_path, providers.replace('"gigachat"', '"claude"')))


@pytest.fixture
def gigachat() -> Iterator[tuple[ProviderConfig, list[dict[str, Any]]]]:
    """GigaChat's token endpoint and chat on one local server; each request is recorded."""
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            seen.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            if self.path == "/oauth":
                end = int((time.time() + 1800) * 1000)
                reply: dict[str, Any] = {"access_token": "tok", "expires_at": end}
            else:
                reply = {"choices": [{"message": {"content": "Привет"}}], "usage": {}}
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    old = provider_module.GIGACHAT_OAUTH
    provider_module.GIGACHAT_OAUTH = f"{base}/oauth"
    provider_module._tokens.clear()
    yield (
        ProviderConfig("giga", f"{base}/api/v1", "GigaChat", "GIGA_TEST_KEY", kind="gigachat"),
        seen,
    )
    provider_module.GIGACHAT_OAUTH = old
    provider_module._tokens.clear()
    server.shutdown()


def test_gigachat_gets_a_token_with_its_key_and_keeps_it(
    gigachat: tuple[ProviderConfig, list[dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    giga, seen = gigachat
    monkeypatch.delenv("GIGA_TEST_KEY", raising=False)
    with pytest.raises(ProviderError, match="GIGA_TEST_KEY is empty"):
        chat_once(giga, "Translate", "Hello")
    monkeypatch.setenv("GIGA_TEST_KEY", "a2V5")
    assert chat_once(giga, "Translate", "Hello")[0] == "Привет"
    assert chat_once(giga, "Translate", "Hi")[0] == "Привет"
    oauth, chat, again = seen
    assert oauth["path"] == "/oauth" and oauth["body"] == "scope=GIGACHAT_API_PERS"
    assert oauth["headers"]["authorization"] == "Basic a2V5" and oauth["headers"]["rquid"]
    assert chat["path"] == again["path"] == "/api/v1/chat/completions"
    assert chat["headers"]["authorization"] == again["headers"]["authorization"] == "Bearer tok"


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
        '[providers.giga]\nkind = "gigachat"\nmodel = "GigaChat"\n'
        '[providers.nllb]\nkind = "text2audio"\ndir = "/t2a"\nmodel = "nllb-3.3b"\n'
    )
    with pytest.raises(ConfigError, match="which only translates"):
        config_module.load(write_config(tmp_path, providers, 'keeper = { provider = "nllb" }\n'))

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import LOCAL, OUTSIDE, Script, batched

from sufler import config as config_module
from sufler.config import ConfigError, Profile, ProviderConfig
from sufler.events import read_log
from sufler.meeting import Meeting
from sufler.provider import Gate
from sufler.replay import replay
from sufler.wire import ProviderError, chat_once


def add_tile(meeting: Meeting, tile_id: str) -> None:
    meeting.emit(
        "tile",
        t="12:00:00.0",
        op="add",
        id=tile_id,
        group="prep",
        title=tile_id,
        line="",
        points=[],
        keys=[tile_id],
        size="sticker",
        source="",
    )


@pytest.fixture
def sse() -> Iterator[ProviderConfig]:
    """A provider that streams "Hel", "lo", " there" and the tokens as server-sent events."""
    events = [{"choices": [{"delta": {"content": p}}]} for p in ("Hel", "lo", " there")]
    events.append({"choices": [], "usage": {"total_tokens": 12}})

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert body["stream"] is True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            lines = [f"data: {json.dumps(event)}\n\n".encode() for event in events]
            try:
                for line in [*lines, b"data: [DONE]\n\n"]:
                    self.wfile.write(line)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return  # a stopped stream hangs up: that is what the test checks

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield replace(LOCAL, url=f"http://127.0.0.1:{server.server_address[1]}/v1")
    server.shutdown()


def test_a_streamed_reply_arrives_in_pieces_with_its_tokens(sse: ProviderConfig) -> None:
    pieces: list[str] = []
    assert chat_once(sse, "system", "material", pieces.append) == ("Hello there", 12)
    assert pieces == ["Hel", "lo", " there"]


def test_a_stopped_stream_reads_no_further(sse: ProviderConfig) -> None:
    stop = threading.Event()
    pieces: list[str] = []

    def first_only(piece: str) -> None:
        pieces.append(piece)
        stop.set()

    assert chat_once(sse, "system", "material", first_only, stop)[0] == "Hel"
    assert pieces == ["Hel"]


async def test_details_stream_to_the_page_and_the_log_keeps_the_final_text_once(
    tmp_path: Path, meeting: Meeting, script: Script
) -> None:
    sent: list[dict[str, Any]] = []
    meeting.on_stream = sent.append
    add_tile(meeting, "ab")
    explain = 'Power "0.8" at alpha 0.05, for both groups.'
    script.details = [lambda m: {"explain": explain, "example": "", "sources": []}]
    meeting.focus("ab", "12:00:01.0")
    await asyncio.gather(*meeting.gathered.tasks)
    assert len(sent) > 1 and {m["type"] for m in sent} == {"details_text"}
    assert "".join(m["more"] for m in sent) == explain
    log = read_log(meeting.log.path)
    assert [e["explain"] for e in log if e["type"] == "details"] == [explain]
    assert "details_text" not in {e["type"] for e in log}
    [call] = [e for e in log if e["type"] == "call" and e["stage"] == "details"]
    assert isinstance(call["first_ms"], int) and call["first_ms"] <= call["ms"]
    await meeting.finish()
    again = await replay(log, tmp_path / "again.jsonl", meeting.config)
    assert again.tiles["ab"]["details"] == meeting.tiles["ab"]["details"]


def failing_after(first: str) -> Callable[..., tuple[str, int]]:
    def chat(
        provider: ProviderConfig,
        system: str,
        material: str,
        on_text: Callable[[str], None] | None = None,
        stop: threading.Event | None = None,
    ) -> tuple[str, int]:
        if provider.name == "outside":
            return '{"explain": "From the second provider."}', 1
        if on_text and first:
            on_text(first)
        raise ProviderError("dropped")

    return chat


async def test_the_next_provider_is_tried_only_while_nothing_has_arrived(
    meeting: Meeting,
) -> None:
    profile = Profile("company", (LOCAL, OUTSIDE), True)
    for first, explain in (("", "From the second provider."), ('{"explain": "Hal', None)):
        sent: list[dict[str, Any]] = []
        meeting.on_stream = sent.append
        meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), failing_after(first))
        tile_id = f"t{len(meeting.tiles)}"
        add_tile(meeting, tile_id)
        meeting.focus(tile_id, "12:00:01.0")
        await asyncio.gather(*meeting.gathered.tasks)
        assert meeting.tiles[tile_id].get("details", {}).get("explain") == explain
    # The page dropped the half it showed.
    assert sent == [
        {"type": "details_text", "tile": "t1", "more": "Hal"},
        {"type": "details_text", "tile": "t1", "clear": True},
    ]


async def test_a_removed_tile_closes_its_running_stream(meeting: Meeting) -> None:
    streaming, stopped = threading.Event(), threading.Event()
    read: list[str] = []

    def endless(
        provider: ProviderConfig,
        system: str,
        material: str,
        on_text: Callable[[str], None] | None = None,
        stop: threading.Event | None = None,
    ) -> tuple[str, int]:
        assert on_text and stop
        while not stop.wait(0.01):
            read.append("x")
            on_text('{"explain": "x' if len(read) == 1 else "x")
            streaming.set()
        stopped.set()
        return "".join(read), 0

    sent: list[dict[str, Any]] = []
    meeting.on_stream = sent.append
    assert meeting.gate
    meeting.gate = Gate(meeting.gate.profile, lambda **f: meeting.emit("call", **f), endless)
    add_tile(meeting, "gone")
    meeting.focus("gone", "12:00:01.0")
    await asyncio.to_thread(streaming.wait, 3)
    meeting.dismiss("gone", "12:00:02.0")
    assert await asyncio.to_thread(stopped.wait, 3)
    shown = len(sent)
    await asyncio.gather(*meeting.gathered.tasks, return_exceptions=True)
    # The page drops the half it showed, and nothing comes after.
    assert len(sent) == shown and sent[-1] == {
        "type": "details_text",
        "tile": "gone",
        "clear": True,
    }
    calls = [e for e in read_log(meeting.log.path) if e["type"] == "call"]
    assert [(c["stage"], c.get("cancelled")) for c in calls] == [("details", True)]


def write_config(tmp_path: Path, stages: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        '[providers.local]\nurl = "http://127.0.0.1:8080/v1"\nmodel = "small"\nlocal = true\n'
        '[providers.out]\nurl = "https://api.example.com"\nmodel = "fast"\n'
        '[profiles.company]\nproviders = ["out", "local"]\n'
        f"[profiles.company.stages]\n{stages}"
    )
    return path


async def test_a_stage_calls_the_provider_and_model_its_profile_names(
    tmp_path: Path, script: Script
) -> None:
    path = write_config(
        tmp_path,
        'keeper = { provider = "local" }\ndetails = { provider = "out", model = "strong" }\n',
    )
    profile = config_module.load(path).profile("company")
    asked: list[tuple[str, str]] = []

    def chat(provider: ProviderConfig, system: str, material: str, *rest: Any) -> tuple[str, int]:
        asked.append((provider.name, provider.model))
        raise ProviderError("down")

    gate = Gate(profile, lambda **f: None, chat)
    for stage in ("keeper", "details", "summary"):
        await gate.chat(stage, "system", "material")
    # A named stage calls only its provider, even when it is down; the rest call the list.
    assert asked == [("local", "small"), ("out", "strong"), ("out", "fast"), ("local", "small")]


def test_a_stage_names_a_known_stage_and_a_provider_of_its_profile(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown stage 'answers'"):
        config_module.load(write_config(tmp_path, 'answers = { provider = "out" }\n'))
    with pytest.raises(ConfigError, match="must name one of its providers"):
        config_module.load(write_config(tmp_path, 'keeper = { provider = "other" }\n'))
    # Private lists local providers only, so a stage there cannot reach outside either.
    path = write_config(tmp_path, "")
    path.write_text(
        path.read_text()
        + '[profiles.private]\nproviders = ["local"]\n[profiles.private.stages]\n'
        + 'details = { provider = "out" }\n'
    )
    with pytest.raises(ConfigError, match="stage 'details' of profile 'private'"):
        config_module.load(path)
    assert config_module.load(write_config(tmp_path, "")).profile("company").stages == {}


async def test_on_battery_with_no_gpu_no_embedding_runs_on_this_laptops_cpu() -> None:
    here = replace(LOCAL, embed_model="bge-m3")
    server = ProviderConfig(
        "server", "http://10.0.0.7:8080/v1", "m", local=True, embed_model="bge-m3"
    )
    machine = config_module.Machine(gpu=False, mains=False)
    asked: list[str] = []
    calls: list[dict[str, Any]] = []

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        asked.append(provider.name)
        return [1.0], 1

    gate = Gate(
        Profile("private", (here, server), False),
        lambda **f: calls.append(f),
        embed=embed,
        machine=lambda: machine,
    )
    await gate.embed("one")
    await gate.embed("two")
    assert asked == ["server", "server"]
    assert [c for c in calls if c.get("skipped")] == [
        {
            "stage": "embed",
            "provider": "local",
            "model": "bge-m3",
            "skipped": "on battery",
        }  # logged once
    ]
    machine = config_module.Machine(gpu=False, mains=True)
    await gate.embed("three")
    assert asked[-1] == "local"
    machine = config_module.Machine(gpu=True, mains=False)
    await gate.embed("four")
    assert asked[-1] == "local"  # its GPU does the work, not its CPU


def test_settings_json_in_the_kb_lets_this_laptops_cpu_work_on_battery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sufler import sound as sound_module

    kb = tmp_path / "kb"
    kb.mkdir()
    path = tmp_path / "config.toml"
    path.write_text(f'kb = "{kb}"\n[speech]\nurl = "ws://127.0.0.1:8790"\n')
    monkeypatch.setattr(config_module, "this_machine", lambda: config_module.Machine(False, False))
    here = "http://127.0.0.1:8080/v1"

    config = config_module.load(path)
    assert config_module.on_battery_cpu(here, config_module.machine_for(config))
    assert (
        config.speech
        and sound_module.options(config.speech, config_module.machine_for(config)) == []
    )

    (kb / "settings.json").write_text(
        '{"cpu_work_on_battery": true, "speech_check_s": 5, "cpu_whisper_model": "base"}'
    )
    config = config_module.load(path)
    assert config.settings == config_module.Settings(True, 5.0, 10.0, "base")
    assert not config_module.on_battery_cpu(here, config_module.machine_for(config))
    assert config.speech and sound_module.options(
        config.speech, config_module.machine_for(config)
    ) == [("laptop CPU", "ws://127.0.0.1:8790")]

    for text, error in (
        ('{"cpu_on_battery": true}', "unknown setting 'cpu_on_battery'"),
        ('{"cpu_work_on_battery": "yes"}', "'cpu_work_on_battery' must be a bool"),
        ("{cpu_work_on_battery: true}", "not valid JSON"),
        ('{"speech_check_s": 0}', "'speech_check_s' must be a number of seconds above 0"),
        ('{"power_check_s": true}', "'power_check_s' must be a number of seconds above 0"),
        ('{"cpu_whisper_model": ""}', "'cpu_whisper_model' must be a str"),
    ):
        (kb / "settings.json").write_text(text)
        with pytest.raises(ConfigError, match=error):
            config_module.load(path)

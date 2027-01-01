"""The browser extension: what it sends about the task in the bound tab, and what the hub keeps."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import subprocess
import textwrap
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import LOCAL, OUTSIDE, Script, make_config
from test_hub import Rig
from websockets.exceptions import InvalidStatus

from sufler import config as config_module
from sufler import tasks
from sufler.config import Config, ConfigError, Profile, ProviderConfig
from sufler.provider import Gate, ProviderError

ROOT = Path(__file__).parent.parent
PAGES = ROOT / "extension/test/pages"
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n fake pixels").decode()
VISION_LOCAL = replace(LOCAL, vision_model="qwen-vl")
VISION_OUTSIDE = replace(OUTSIDE, name="giga", vision_model="giga-vl")


class Eyes:
    """Stands in for the vision models: reads a fixed text and records who was asked."""

    def __init__(self, down: tuple[str, ...] = (), busy_once: tuple[str, ...] = ()) -> None:
        self.asked: list[tuple[str, str]] = []
        self.down = down
        self.busy = set(busy_once)  # answer 503 the first time

    def __call__(self, provider: ProviderConfig, system: str, png: str) -> tuple[str, int]:
        self.asked.append((provider.name, png))
        if provider.name in self.down:
            raise ProviderError(f"{provider.name} unreachable")
        if provider.name in self.busy:
            self.busy.discard(provider.name)
            raise ProviderError(f"{provider.name} returned 503: busy", 503)
        return "Problem 2. Shortest subarray.", 11


def vision_config(tmp_path: Path, *providers: ProviderConfig) -> Config:
    config = make_config(tmp_path, providers)
    private = replace(config.profiles["private"], providers=(VISION_LOCAL,))
    return replace(config, profiles={**config.profiles, "private": private})


def events(rig: Rig, kind: str) -> list[dict[str, Any]]:
    return [m for m in rig.messages if m.get("type") == kind]


async def until(check: Any, seconds: float = 5) -> None:
    for _ in range(int(seconds / 0.05)):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


def test_the_hub_lets_in_the_extension_the_manifest_key_names() -> None:
    key = json.loads((ROOT / "extension/manifest.json").read_text())["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    assert "".join("abcdefghijklmnop"[int(c, 16)] for c in digest) == tasks.EXTENSION_ID


async def test_each_origin_speaks_only_in_its_own_role(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Interview")
        as_page = await rig.client(tasks.EXTENSION_ORIGIN, "page")
        as_extension = await rig.client(f"http://127.0.0.1:{rig.port}", "extension")
        for ws in (as_page, as_extension):
            await asyncio.wait_for(ws.wait_closed(), 2)  # the hub hangs up after the hello
    assert not events(rig, "task")


async def test_another_extension_is_refused(tmp_path: Path, config: Config, script: Script) -> None:
    async with Rig(tmp_path, config, script) as rig:
        try:
            await rig.client("chrome-extension://abcdefghijklmnopabcdefghijklmnop", "extension")
        except InvalidStatus as exc:
            assert exc.response.status_code == 403
        else:
            raise AssertionError("another extension got a socket")


async def test_the_bound_tab_becomes_a_task_event_with_its_signals(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        assert json.loads(await ext.recv()) == {"type": "status", "call": False}
        await rig.start(title="Interview")
        await rig.send(
            ext,
            type="task",
            url="https://pad.example/room/1",
            title="Pad",
            text="Problem 2. Shortest subarray.",
            code="def solve(nums, k):\n    pass\n",
            editor="monaco",
            language="python",
            cursor_line=2,
            edited=[2, 2],
            selection="pass",
            focus="editor",
            hidden=3,
        )
        await until(lambda: events(rig, "task"))
        assert json.loads(await ext.recv()) == {"type": "status", "call": True}
        await ext.close()
    task = events(rig, "task")[0]
    assert task["source"] == "extension" and task["editor"] == "monaco"
    assert task["code"] == "def solve(nums, k):\n    pass\n"
    assert (task["cursor_line"], task["edited"], task["selection"]) == (2, [2, 2], "pass")
    assert task["hidden"] == 3 and task["focus"] == "editor"


async def test_code_12_nothing_from_a_call_app_is_kept(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        await rig.start(title="Interview")
        for url in ("https://meet.google.com/abc", "https://us02web.zoom.us/j/1"):
            await rig.send(ext, type="task", url=url, text="Problem 2")
            await rig.send(ext, type="screenshot", url=url, image=PNG)
        await asyncio.sleep(0.2)
        await ext.close()
    assert not events(rig, "task") and not events(rig, "call")


async def test_a_screenshot_is_read_by_the_first_listed_vision_model(
    tmp_path: Path, script: Script
) -> None:
    eyes = Eyes(down=("giga",))
    config = vision_config(tmp_path, LOCAL, VISION_OUTSIDE, VISION_LOCAL)
    async with Rig(tmp_path, config, script) as rig:
        rig.hub.see = eyes
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        await rig.start(title="Interview")
        await rig.send(ext, type="screenshot", url="https://pad.example/1", title="Pad", image=PNG)
        await until(lambda: events(rig, "task"))
        await ext.close()
    # LOCAL has no vision model; giga is listed first but down, so the local one reads it.
    assert [name for name, _ in eyes.asked] == ["giga", "local"]
    assert eyes.asked[0][1] == PNG.removeprefix("data:image/png;base64,")
    task = events(rig, "task")[0]
    assert (task["source"], task["text"]) == ("screenshot", "Problem 2. Shortest subarray.")
    calls = [c for c in events(rig, "call") if c.get("stage") == "vision"]
    assert [(c["provider"], "error" in c) for c in calls] == [("giga", True), ("local", False)]
    assert all(PNG[30:60] not in json.dumps(m) for m in rig.messages)  # the image is not logged


async def test_image_to_text_on_any_page_answers_the_extension_only(
    tmp_path: Path, script: Script
) -> None:
    eyes = Eyes()
    async with Rig(tmp_path, vision_config(tmp_path, VISION_LOCAL), script) as rig:
        rig.hub.see = eyes
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        await ext.recv()  # its status
        page = {"url": "https://docs.example/slide", "image": PNG}
        await rig.send(ext, type="read_image", id="a1", **page)  # no call running
        assert json.loads(await ext.recv()) == {
            "type": "image_text",
            "id": "a1",
            "text": "Problem 2. Shortest subarray.",
        }
        await rig.send(ext, type="read_image", id="a2", url="https://meet.google.com/x", image=PNG)
        reply = json.loads(await ext.recv())
        assert reply == {"type": "image_text", "id": "a2", "error": "not a page Sufler reads"}
        await rig.start(title="Interview")
        await rig.send(ext, type="read_image", id="a3", **page)
        assert json.loads(await ext.recv())["text"] == "Problem 2. Shortest subarray."
        await ext.close()
    assert len(eyes.asked) == 2 and not events(rig, "task")


async def test_a_private_call_reads_screenshots_with_local_models_only(
    tmp_path: Path, script: Script
) -> None:
    eyes = Eyes()
    config = vision_config(tmp_path, VISION_OUTSIDE, VISION_LOCAL)
    async with Rig(tmp_path, config, script) as rig:
        rig.hub.see = eyes
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        await rig.start(title="Interview", profile="private")
        await rig.send(ext, type="screenshot", url="https://pad.example/1", image=PNG)
        await until(lambda: events(rig, "task"))
        await ext.close()
    assert [name for name, _ in eyes.asked] == ["local"]


VISION_TOML = """
[providers.gpu-vision]
url = "http://127.0.0.1:8196/v1"
model = "qwen"
vision_model = "qwen"
local = true

[providers.gigachat]
url = "https://api.aistudio.giga.chat/v1"
model = "GigaChat-4-37B-A4B"
vision_model = "GigaChat-4-37B-A4B"

[providers.deepseek]
url = "https://api.deepseek.com"
model = "deepseek-flash"
vision_model = "deepseek-flash"

[profiles.company]
providers = ["gigachat", "deepseek"]
vision = {vision}
"""


def vision_of(tmp_path: Path, vision: str) -> tuple[str, ...]:
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(VISION_TOML.format(vision=vision)))
    return tuple(p.name for p in config_module.load(path).profile("company").vision)


def test_a_profile_may_give_screenshots_their_own_order(tmp_path: Path) -> None:
    order = '["gigachat", "gpu-vision", "deepseek"]'
    assert vision_of(tmp_path, order) == ("gigachat", "gpu-vision", "deepseek")
    with pytest.raises(ConfigError, match="unknown providers"):
        vision_of(tmp_path, '["laptop-vision"]')
    path = tmp_path / "config.toml"
    path.write_text(
        VISION_TOML.format(vision="[]") + '\n[profiles.private]\nvision = ["gigachat"]\n'
    )
    with pytest.raises(ConfigError, match="local providers only"):
        config_module.load(path)


async def test_screenshots_follow_the_vision_order_and_retry_a_503_once() -> None:
    giga, deepseek = (
        replace(VISION_OUTSIDE, name="gigachat"),
        replace(VISION_OUTSIDE, name="deepseek"),
    )
    profile = Profile("company", (giga, deepseek), True, vision=(giga, VISION_LOCAL, deepseek))
    calls: list[dict[str, Any]] = []
    eyes = Eyes(busy_once=("gigachat",))
    gate = Gate(profile, lambda **f: calls.append(f), see=eyes)
    assert await gate.read_image("read", "cG5n") == "Problem 2. Shortest subarray."
    assert [name for name, _ in eyes.asked] == ["gigachat", "gigachat"]
    assert [(c["provider"], c.get("retry", False), "error" in c) for c in calls] == [
        ("gigachat", True, True),
        ("gigachat", False, False),
    ]
    eyes = Eyes(down=("gigachat",))
    gate = Gate(profile, lambda **f: None, see=eyes)
    await gate.read_image("read", "cG5n")
    assert [name for name, _ in eyes.asked] == [
        "gigachat",
        "local",
    ]  # the local one before DeepSeek


async def test_the_extension_reads_the_bound_tab_in_chromium(
    tmp_path: Path, script: Script
) -> None:
    """code-13, code-16, code-17 and the hidden-text filter, with the real extension and editors."""
    eyes = Eyes()
    async with Rig(tmp_path, vision_config(tmp_path, VISION_LOCAL), script) as rig:
        rig.hub.see = eyes
        await rig.start(title="Interview")
        drive = await asyncio.create_subprocess_exec(
            "node", str(ROOT / "extension/test/drive.mjs"), str(rig.port),
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        out, _ = await asyncio.wait_for(drive.communicate(), 120)
        await asyncio.sleep(0.3)
    lines = out.decode().splitlines()
    assert drive.returncode == 0 and lines[-1] == "done", out.decode()
    steps = {s["step"] + " " + s["url"].split("/")[-1]: s for s in map(json.loads, lines[:-1])}
    tasks_by_page: dict[str, list[dict[str, Any]]] = {}
    for t in events(rig, "task"):
        tasks_by_page.setdefault(t["url"].split("/")[-1], []).append(t)

    solution = (PAGES / "solution.txt").read_text()
    edited = solution.split("\n")
    edited.insert(2, "# edited")
    for page, editor in (
        ("monaco.html", "monaco"),
        ("codemirror.html", "codemirror"),
        ("ace.html", "ace"),
    ):
        read = [t for t in tasks_by_page[page] if t["source"] == "extension"]
        assert read, f"nothing read from {page}"
        assert read[0]["editor"] == editor
        assert read[0]["code"] == solution  # all 124 lines, most of them off screen (code-17)
        assert "shortest contiguous subarray" in read[0]["text"]
        last = read[-1]
        assert last["code"] == "\n".join(edited)
        assert last["edited"] == [3, 3] and last["cursor_line"] == 4
        assert (
            last["selection"] == edited[3][4:10]
        )  # line 4, characters 5 to 10, as drive.mjs selects
        assert last["focus"] == "editor"
    assert steps["bound monaco.html"]["badge"] in ("…", "on")
    shot = [t for t in tasks_by_page["monaco.html"] if t["source"] == "screenshot"]
    assert shot and shot[0]["text"] == "Problem 2. Shortest subarray."
    assert base64.b64decode(eyes.asked[0][1])[:8] == b"\x89PNG\r\n\x1a\n"

    reloaded = tasks_by_page["ace.html?reload"]
    assert any(t["code"].startswith("# typed after reload\n") for t in reloaded)

    hidden = tasks_by_page["hidden.html"][-1]
    assert "INJECT" not in hidden["text"] + hidden.get("selection", "")
    assert "Given an array of integers" in hidden["text"]
    assert "Summary: each input has exactly one solution." in hidden["text"]
    assert "nums = [2, 7, 11, 15]" in hidden["text"]  # aria-hidden alone hides nothing
    assert "Tag characters are dropped." in hidden["text"]
    assert hidden["hidden"] >= 10
    assert hidden["editor"] == "textarea" and hidden["code"].startswith("def two_sum")
    assert hidden["focus"] == "textarea answer"

    assert steps["copied hidden.html?copy"]["clip"] == "Problem 2. Shortest subarray."
    assert "hidden.html?copy" not in tasks_by_page  # copied for you, not made part of the task
    assert "ace.html?unbound" not in tasks_by_page  # code-13
    assert "hidden.html?front" not in tasks_by_page  # the tab in front while the bound one changed
    assert steps["call app monaco.html"]["badge"] == "no"  # code-12
    assert not [t for t in events(rig, "task") if "meet.google.com" in t["url"]]

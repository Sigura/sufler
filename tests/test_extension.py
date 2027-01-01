"""The browser extension: what it sends about the task in the bound tab, and what the hub keeps."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import re
import subprocess
import textwrap
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import LOCAL, OUTSIDE, Script, logged, make_config, until
from hub_rig import Rig
from PIL import Image
from websockets.exceptions import InvalidStatus

from sufler import cli, gathered, images, limits, tasks, writer
from sufler import config as config_module
from sufler import provider as provider_module
from sufler.config import Config, ConfigError, Profile, ProviderConfig
from sufler.images import image_pieces, join_strips
from sufler.provider import Gate
from sufler.wire import ProviderError

ROOT = Path(__file__).parent.parent
PAGES = ROOT / "extension/test/pages"


def png_of(image: Image.Image) -> str:
    out = io.BytesIO()
    image.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def screen(width: int, height: int) -> Image.Image:
    """A picture full of content, so nothing is cut off as empty margin."""
    return Image.effect_noise((width, height), 80).convert("RGB")


PNG = "data:image/png;base64," + png_of(Image.new("RGB", (8, 8), "white"))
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
    """The call's logged events of one type: task and call events do not go to the page."""
    return logged(rig.hub.meeting.log.path, kind) if rig.hub.meeting else []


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


async def test_a_task_logs_text_and_code_only_when_they_changed(
    tmp_path: Path, config: Config, script: Script
) -> None:
    page = {"type": "task", "url": "https://pad.example/room/1", "title": "Pad", "focus": "editor"}
    text, code = "Problem 2. Shortest subarray.", "def solve(nums, k):\n    pass\n"
    async with Rig(tmp_path, config, script) as rig:
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        await rig.start(title="Interview")
        await rig.send(ext, **page, text=text, code=code, cursor_line=2)
        await rig.send(ext, **page, text=text, code=code, cursor_line=1, selection="def")
        await rig.send(ext, **page, text=text, code=code + "    return 0\n", cursor_line=3)
        await rig.send(ext, **page | {"url": "https://pad.example/room/2"}, text=text, code=code)
        await until(lambda: len(events(rig, "task")) == 4)
        await ext.close()
    first, again, typed, other = events(rig, "task")
    assert (first["text"], first["code"]) == (text, code)
    assert "text" not in again and "code" not in again
    assert (again["cursor_line"], again["selection"], again["focus"]) == (1, "def", "editor")
    assert "text" not in typed and typed["code"] == code + "    return 0\n"
    assert typed["cursor_line"] == 3
    assert (other["text"], other["code"]) == (text, code)  # another url starts afresh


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


def sizes(pieces: list[str]) -> list[tuple[int, int]]:
    return [Image.open(io.BytesIO(base64.b64decode(p))).size for p in pieces]


def test_a_4k_screenshot_is_shrunk_to_the_providers_size_while_its_text_stays_10_px() -> None:
    shot = png_of(screen(3840, 2160))
    assert sizes(image_pieces(shot, 2_000_000, 40)) == [(1885, 1060)]  # text 40 px -> 19.6 px
    # Text of 14 px may shrink to 10 px only: 2742 x 1542 is 4.2 million pixels, so it goes in
    # strips of 2,000,000 // 2742 = 729 rows, each starting 656 rows below the last.
    assert sizes(image_pieces(shot, 2_000_000, 14)) == [(2742, 729), (2742, 729), (2742, 230)]
    assert sizes(image_pieces(shot, 2_000_000, None)) == [(1885, 1060)]
    small = png_of(screen(1200, 800))
    assert image_pieces(small, 2_000_000, 8) == [small]  # fits: sent as it is


def test_a_picture_too_wide_for_even_a_low_strip_shrinks_within_the_size() -> None:
    wide = png_of(screen(4000, 400))
    pieces = sizes(image_pieces(wide, 100_000, 20))
    assert len(pieces) > 1 and all(w * h <= 100_000 for w, h in pieces)


async def test_more_strips_than_the_providers_rpm_wait_for_a_slot_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    clock = iter(range(1_000_000, 2_000_000, 5))  # each look at the limit file 5 s later
    monkeypatch.setattr(limits.time, "time", lambda: float(next(clock)))
    monkeypatch.setattr(provider_module, "SLOT_WAIT_S", 0.01)
    giga = replace(VISION_OUTSIDE, rpm=2, max_image_pixels=1_000_000)
    profile = Profile("company", (giga,), True, vision=(giga, VISION_LOCAL))
    eyes = Eyes()
    gate = Gate(profile, lambda **f: None, see=eyes)
    shot = png_of(screen(1920, 2400))  # 4 strips at 1 MP with 12 px text
    assert await gate.read_image("read", shot, 12) == "Problem 2. Shortest subarray."
    # 2 a minute: the third and fourth strips go once the first two have aged out.
    assert [name for name, _ in eyes.asked] == ["giga"] * 4


async def test_a_strip_with_no_slot_within_a_minute_passes_to_the_next_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(provider_module, "SLOT_WAIT_S", 0.01)
    monkeypatch.setattr(provider_module, "SLOT_WAIT_MAX_S", 0.05)
    giga = replace(VISION_OUTSIDE, rpm=2, max_image_pixels=1_000_000)
    profile = Profile("company", (giga,), True, vision=(giga, VISION_LOCAL))
    eyes = Eyes()
    gate = Gate(profile, lambda **f: None, see=eyes)
    shot = png_of(screen(1920, 2400))
    assert await gate.read_image("read", shot, 12) == "Problem 2. Shortest subarray."
    # The clock stands still, so giga's third strip never gets a slot; local takes 2 MP.
    assert [name for name, _ in eyes.asked] == ["giga", "giga", "local", "local"]


def test_a_16_bit_grey_picture_keeps_its_text_when_shrunk() -> None:
    page = Image.new("I;16", (3000, 1000), 65535)
    page.paste(0, (100, 100, 2900, 900))  # a black block where the text would be
    [piece] = image_pieces(png_of(page), 1_000_000, None)
    with Image.open(io.BytesIO(base64.b64decode(piece))) as shrunk:
        assert shrunk.convert("L").getextrema() == (0, 255)


def test_empty_margins_are_cut_off_and_an_empty_strip_is_not_sent() -> None:
    page = Image.new("RGB", (3840, 2160), "white")
    page.paste(screen(600, 100), (100, 100))  # a block of text in the corner of a 4K screen
    assert sizes(image_pieces(png_of(page), 2_000_000, 24)) == [(632, 132)]
    # A long page with a block at each end, in strips of 100,000 // 263 = 380 rows: the 8
    # empty strips between the first and the last are left out.
    long = Image.new("RGB", (1000, 8000), "white")
    long.paste(screen(600, 100), (100, 100))
    long.paste(screen(600, 100), (100, 7800))
    assert sizes(image_pieces(png_of(long), 100_000, 24)) == [(263, 380), (263, 185)]


def test_strips_are_joined_with_their_overlap_read_once() -> None:
    first = "Задача 2. Кратчайший подмассив\nДан массив nums и число k.\nВерните длину"
    second = "Дан массив nums и число k.\nВерните длину\nкратчайшего подмассива."
    assert join_strips([first, second]) == (
        "Задача 2. Кратчайший подмассив\nДан массив nums и число k.\nВерните длину\n"
        "кратчайшего подмассива."
    )
    # The cut went through a line: its top half ends the first strip, misread.
    cut = "def solve(nums, k):\n    best = len(nums) + 1\n    Ieft = O"
    rest = "    best = len(nums) + 1\n    left = 0\n    return best"
    assert join_strips([cut, rest]) == (
        "def solve(nums, k):\n    best = len(nums) + 1\n    left = 0\n    return best"
    )
    assert join_strips(["a first line", "a second one"]) == "a first line\na second one"


async def test_a_screenshot_with_small_text_is_read_in_strips(
    tmp_path: Path, script: Script
) -> None:
    eyes = Eyes()
    small = replace(VISION_LOCAL, max_image_pixels=1_000_000)
    async with Rig(tmp_path, vision_config(tmp_path, small), script) as rig:
        rig.hub.see = eyes
        ext = await rig.client(tasks.EXTENSION_ORIGIN, "extension")
        await rig.start(title="Interview")
        shot = "data:image/png;base64," + png_of(screen(1920, 1080))
        await rig.send(ext, type="screenshot", url="https://pad.example/1", image=shot, min_font=12)
        await until(lambda: events(rig, "task"))
        await ext.close()
    assert sizes([png for _, png in eyes.asked]) == [(1600, 625), (1600, 338)]
    assert events(rig, "task")[0]["text"] == "Problem 2. Shortest subarray."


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
    assert await gate.read_image("read", PNG.split(",")[1]) == "Problem 2. Shortest subarray."
    assert [name for name, _ in eyes.asked] == ["gigachat", "gigachat"]
    assert [(c["provider"], c.get("retry", False), "error" in c) for c in calls] == [
        ("gigachat", True, True),
        ("gigachat", False, False),
    ]
    eyes = Eyes(down=("gigachat",))
    gate = Gate(profile, lambda **f: None, see=eyes)
    await gate.read_image("read", PNG.split(",")[1])
    assert [name for name, _ in eyes.asked] == [
        "gigachat",
        "local",
    ]  # the local one before DeepSeek


async def test_the_extension_reads_the_bound_tab_in_chromium(
    tmp_path: Path, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    """code-13, code-16, code-17 and the hidden-text filter, with the real extension and editors."""
    eyes = Eyes()
    # The pictures as the extension sends them, not as the hub fits them to a provider.
    monkeypatch.setattr(images, "image_pieces", lambda png, pixels, font: [png])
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
    # A task event carries text and code only when they changed since the last one from the
    # same source and url: carry them forward to see each task whole.
    tasks_by_page: dict[str, list[dict[str, Any]]] = {}
    last: dict[tuple[str, str], dict[str, Any]] = {}
    for t in events(rig, "task"):
        before = last.get((t["source"], t["url"]), {})
        whole = last[t["source"], t["url"]] = {
            k: before[k] for k in ("text", "code") if k in before
        } | t
        tasks_by_page.setdefault(t["url"].split("/")[-1], []).append(whole)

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
    # A 200% screen of 1200 x 900 CSS pixels: sent at 1200 x 900, and a selection cropped to it.
    full, selected, canvas = sizes([png for _, png in eyes.asked])
    assert full == (1200, 900)
    assert 600 < selected[0] < 1000 and selected[1] < 60
    assert canvas == (632, 232)  # the 300 x 100 canvas and 8 px around it, at 2 screen px each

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
    # Read once when bound, and again when bound anew after an unbind, with nothing changed.
    rebound = [t for t in tasks_by_page["hidden.html?rebind"] if t["source"] == "extension"]
    assert len(rebound) == 2, rebound
    assert steps["rebound hidden.html?rebind"]["unboundReads"] == 0

    assert steps["copied hidden.html?copy"]["clip"] == "Problem 2. Shortest subarray."
    assert "hidden.html?copy" not in tasks_by_page  # copied for you, not made part of the task
    assert "ace.html?unbound" not in tasks_by_page  # code-13
    assert "hidden.html?front" not in tasks_by_page  # the tab in front while the bound one changed
    assert steps["call app monaco.html"]["badge"] == "no"  # code-12
    assert not [t for t in events(rig, "task") if "meet.google.com" in t["url"]]


def test_values_the_extension_and_the_page_share_with_the_hub_match() -> None:
    def const(path: str, name: str) -> str:
        found = re.search(rf"const {name}\b[^=]*= ([^;]+);", (ROOT / path).read_text())
        assert found, f"{name} in {path}"
        return found[1]

    background = "extension/src/background.ts"
    assert json.loads(const(background, "BLOCKED_HOSTS")) == list(tasks.BLOCKED_HOSTS)
    assert int(const(background, "MIN_FONT_PX")) == images.MIN_FONT_PX
    assert int(const(background, "DEFAULT_PORT")) == cli.DEFAULT_PORT
    assert tuple(json.loads(const("web/done.ts", "MARKS"))) == writer.RATINGS
    assert int(const("web/page.ts", "ORDER_WAIT_MS")) == round(gathered.ORDER_WAIT_S * 1000)

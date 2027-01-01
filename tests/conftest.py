from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sufler.config import Config, Profile, ProviderConfig
from sufler.events import EventLog, read_log
from sufler.meeting import Meeting
from sufler.provider import Gate
from sufler.wire import ProviderError

LOCAL = ProviderConfig("local", "http://127.0.0.1:8080/v1", "m", local=True)
OUTSIDE = ProviderConfig("outside", "https://api.example.com", "m")


class Script:
    """Stands in for the providers: answers each stage from a script and records every call."""

    def __init__(self) -> None:
        self.keeper: list[dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any]]] = []
        self.details: list[Callable[[dict[str, Any]], dict[str, Any]]] = []
        self.calls: list[tuple[str, str]] = []
        self.down: set[str] = set()
        self.summary = "Line one\nLine two"
        self.piece = 8  # characters per piece of a streamed reply
        self.order: list[str] = []
        self.order_s = 0.0  # how long the order stage takes
        self.title = "Release plan"
        self.translate_s = 0.0  # how long a translation takes
        self.solution = (
            "Approach: a sliding window.\n```python\ndef solve(nums, k):\n    return 0\n```\n"
            "Complexity: O(n) time, O(1) memory."
        )

    def __call__(
        self,
        provider: ProviderConfig,
        system: str,
        material: str,
        on_text: Callable[[str], None] | None = None,
        stop: threading.Event | None = None,
    ) -> tuple[str, int]:
        text, tokens = self._reply(provider, system, material)
        if on_text is None:
            return text, tokens
        sent = []
        for i in range(0, len(text), self.piece):
            if stop is not None and stop.is_set():
                break
            sent.append(text[i : i + self.piece])
            on_text(sent[-1])
        return "".join(sent), tokens

    def _reply(self, provider: ProviderConfig, system: str, material: str) -> tuple[str, int]:
        if provider.name in self.down:
            raise ProviderError(f"{provider.name} unreachable")
        if system.startswith("You keep the outline"):
            self.calls.append((provider.name, "keeper"))
            step = self.keeper.pop(0) if self.keeper else {"op": "append"}
            reply = step(json.loads(material)) if callable(step) else step
        elif system.startswith("You explain one subject"):
            self.calls.append((provider.name, "details"))
            reply = self.details.pop(0)(json.loads(material)) if self.details else {}
        elif system.startswith("You order the tiles"):
            self.calls.append((provider.name, "order"))
            time.sleep(self.order_s)
            reply = {"order": self.order}
        elif system.startswith("You get the phrases"):
            self.calls.append((provider.name, "compactor"))
            phrases = json.loads(material)
            # One true fact per phrase, and one with a rounded number that must be dropped.
            reply = {
                "lines": ["About the section.", "Second line.", "A third line too many."],
                "facts": [{"phrase": p["id"], "text": p["text"]} for p in phrases]
                + [{"phrase": phrases[0]["id"], "text": "about 40"}],
            }
        elif system.startswith("Translate each numbered line"):
            self.calls.append((provider.name, "translation batch"))
            time.sleep(self.translate_s)
            lang = "en" if "English" in system else "ru"
            lines = [line.split(". ", 1) for line in material.splitlines()]
            return "\n".join(f"{n}. ({lang}) {text}" for n, text in lines), 4 * len(lines)
        elif system.startswith("Translate the speech"):
            self.calls.append((provider.name, "translation"))
            time.sleep(self.translate_s)
            return f"({'en' if 'English' in system else 'ru'}) {material}", 4
        elif system.startswith("You solve a coding task"):
            self.calls.append((provider.name, "answer"))
            return self.solution, 9
        elif "Name the meeting" in system:
            self.calls.append((provider.name, "title"))
            return self.title, 3
        else:
            self.calls.append((provider.name, "summary"))
            return self.summary, 7
        return json.dumps(reply), 5


def make_config(tmp_path: Path, company: tuple[ProviderConfig, ...] = (LOCAL,)) -> Config:
    return Config(
        kb=tmp_path / "kb",
        names=("Artur", "Артур"),
        profiles={
            "company": Profile("company", company, True),
            "interview": Profile("interview", company, True),
            "private": Profile("private", (LOCAL,), False),
        },
    )


@pytest.fixture
def script() -> Script:
    return Script()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return make_config(tmp_path)


@pytest.fixture
def meeting(tmp_path: Path, config: Config, script: Script) -> Meeting:
    m = Meeting(EventLog(tmp_path / "events.jsonl"), config, None, realtime=False)
    m.gate = Gate(config.profile("company"), lambda **f: m.emit("call", **f), script)
    m.emit("meeting", date="2026-12-30", profile="company", title="Sync", app="sound")
    return m


def logged(path: Path, kind: str) -> list[dict[str, Any]]:
    """The events of one type in a meeting's log."""
    return [e for e in read_log(path) if e["type"] == kind]


async def until(check: Callable[[], object], seconds: float = 5) -> None:
    """Waits for a condition the hub or meeting reaches in the background, rather than for a
    fixed time that a slow run can overrun."""
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.05)


def stamp(second: float) -> str:
    return f"12:{int(second // 60):02d}:{second % 60:04.1f}"


async def say(m: Meeting, second: float, text: str, name: str = "Anna") -> int:
    speaker = "me" if name == "You" else "others"
    await m.phrase(stamp(second), speaker=speaker, name=name, lang="en", text=text)
    return max(m.phrases)


def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    """Runs `async def` tests; the project has no pytest plugin for them."""
    if not inspect.iscoroutinefunction(pyfuncitem.obj):
        return None
    names = pyfuncitem._fixtureinfo.argnames
    asyncio.run(pyfuncitem.obj(**{name: pyfuncitem.funcargs[name] for name in names}))
    return True


def batched(
    one: Callable[[ProviderConfig, str], tuple[list[float], int]],
) -> Callable[[ProviderConfig, list[str]], tuple[list[list[float]], int]]:
    """A stand-in embedding model of one text, as the batch of texts the gate sends."""

    def embed(provider: ProviderConfig, texts: list[str]) -> tuple[list[list[float]], int]:
        found = [one(provider, text) for text in texts]
        return [vector for vector, _ in found], sum(tokens for _, tokens in found)

    return embed

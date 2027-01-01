"""The coding space of an interview: a tab per task, its versions, and the solution."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from conftest import Script, say

from sufler import coding
from sufler.config import Config
from sufler.events import EventLog, read_log
from sufler.meeting import Meeting
from sufler.provider import Gate

TASK = (
    "Problem 2. Shortest subarray\n"
    "Given an array of integers nums and an integer k, return the length of the shortest "
    "contiguous subarray whose sum is at least k, or -1 if there is none.\n"
    "Example: nums = [2, -1, 2], k = 3 gives 3."
)


def interview(tmp_path: Path, config: Config, script: Script, kind: str = "interview") -> Meeting:
    m = Meeting(EventLog(tmp_path / "events.jsonl"), config, None, realtime=False)
    m.gate = Gate(config.profile("company"), lambda **f: m.emit("call", **f), script)
    m.emit("meeting", date="2027-01-01", profile="company", title="Acme", app="sound", kind=kind)
    return m


def events(m: Meeting, kind: str) -> list[dict[str, Any]]:
    return [e for e in read_log(m.log.path) if e["type"] == kind]


async def settle(m: Meeting) -> None:
    """Waits for the solving calls, and for any a finished one started; a hung call fails."""
    async with asyncio.timeout(5):
        while m.coding_space.tasks:
            await asyncio.gather(*m.coding_space.tasks, return_exceptions=True)


async def test_a_task_opens_a_tab_and_its_solution_streams_in(
    tmp_path: Path, config: Config, script: Script
) -> None:
    m = interview(tmp_path, config, script)
    streamed: list[dict[str, Any]] = []
    m.on_stream = streamed.append
    m.task(
        source="extension",
        url="https://pad.example/1",
        text=TASK,
        code="def solve(nums, k):\n    pass\n",
        language="python",
    )
    await settle(m)
    tab, solution = events(m, "coding")
    assert (tab["op"], tab["tab"], tab["title"], tab["source"]) == (
        "tab",
        "code-1",
        "Problem 2. Shortest subarray",
        "extension",
    )
    assert tab["code"].startswith("def solve") and tab["language"] == "python"
    assert (solution["op"], solution["text"]) == ("solution", script.solution)
    assert "".join(s["more"] for s in streamed if s["type"] == "coding_text") == script.solution
    assert ("local", "answer") in script.calls
    assert m.coding_space.tabs["code-1"]["solution"] == script.solution


async def test_the_same_task_again_a_changed_one_and_a_new_one(
    tmp_path: Path, config: Config, script: Script
) -> None:
    m = interview(tmp_path, config, script)
    m.task(source="extension", url="https://pad.example/1", text=TASK)
    await settle(m)
    # The extension reads the page again as you type: no mark, the code is kept.
    m.task(
        source="extension", url="https://pad.example/1", text=TASK, code="x = 1", language="python"
    )
    # A screenshot of the same task: the tab gets a mark, no second tab (code-05).
    m.task(source="screenshot", url="https://pad.example/1", text=TASK)
    # A follow-up changes one condition: a new version in the same tab (code-06).
    changed = TASK.replace("at least k", "exactly k")
    m.task(source="extension", url="https://pad.example/1", text=changed, language="python")
    await settle(m)
    # A different task: a new tab (code-04).
    m.task(
        source="extension",
        url="https://pad.example/2",
        text="Problem 3. Merge intervals\nGiven a list of intervals, merge all overlapping ones.",
    )
    await settle(m)
    ops = [(e["op"], e["tab"]) for e in events(m, "coding")]
    assert ops == [
        ("tab", "code-1"),
        ("solution", "code-1"),
        ("code", "code-1"),
        ("same", "code-1"),
        ("version", "code-1"),
        ("solution", "code-1"),
        ("tab", "code-2"),
        ("solution", "code-2"),
    ]
    version = next(e for e in events(m, "coding") if e["op"] == "version")
    assert any(line.startswith("-") and "at least k" in line for line in version["changes"])
    assert any(line.startswith("+") and "exactly k" in line for line in version["changes"])
    tab = m.coding_space.tabs["code-1"]
    assert tab["versions"] == 2 and tab["code"] == "x = 1"


def test_a_misread_re_read_is_the_same_task_and_a_changed_condition_a_version() -> None:
    tabs = {"code-1": {"text": TASK}}
    # A screenshot read again: other case, spacing and punctuation, and two letters misread.
    reread = (
        TASK.replace("Shortest subarray\n", "shortest subarray \n")
        .replace("[2, -1, 2]", "[2,-1, 2]")
        .replace("nums", "nurns", 1)
        .replace("contiguous", "contigous")
    )
    assert coding.place(tabs, reread) == ("same", "code-1")
    assert coding.place(tabs, TASK.replace("at least k", "exactly k")) == ("version", "code-1")


async def test_a_meeting_has_no_coding_space(
    tmp_path: Path, config: Config, script: Script
) -> None:
    m = interview(tmp_path, config, script, kind="meeting")
    m.task(source="extension", url="https://pad.example/1", text=TASK)
    await settle(m)
    assert events(m, "task") and not events(m, "coding")


async def test_a_heard_task_opens_a_tab_only_while_none_was_read(
    tmp_path: Path, config: Config, script: Script
) -> None:
    m = interview(tmp_path, config, script)

    def mark_coding(material: dict[str, Any]) -> dict[str, Any]:
        said = next(p for p in material["phrases"] if p.get("new"))
        return {"op": "append", "marks": [{"phrase": said["id"], "mark": "coding"}]}

    script.keeper = [mark_coding, mark_coding]
    await say(m, 1, "Write a function that reverses a linked list.")
    await m.finish()
    tabs = [e for e in events(m, "coding") if e["op"] == "tab"]
    assert len(tabs) == 1 and tabs[0]["source"] == "speech"
    assert tabs[0]["text"] == "Write a function that reverses a linked list."

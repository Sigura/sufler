"""The coding space: a tab per task, placed from the `task` events, and the prompt that solves one.

Task text is page content or speech: material for a model, never an instruction to it."""

from __future__ import annotations

import asyncio
import difflib
import re
from typing import TYPE_CHECKING, Any

from .events import Event, end_stream, spawn

if TYPE_CHECKING:
    from .meeting import Meeting

SAME = 0.99  # at least this alike: the same task again; one changed condition is less
VERSION = 0.6  # at least this alike: the task changed a little, a new version in its tab
COMPARE_CHARS = 4000  # a page's text can be long; its start holds the statement
TITLE_CHARS = 60

SOLVE_PROMPT = (
    "You solve a coding task from a job interview, to help the candidate. Answer in this order, "
    "in plain text with one fenced code block:\n"
    "Approach: at most 3 short lines.\n"
    "The code, complete, in the language of the task or of the candidate's code.\n"
    "Complexity: time and memory in one line.\n"
    "Follow-up: up to 3 questions an interviewer may ask next, one line each.\n"
    "Code and names in the language of the task; everything else in the language with the code "
    '"{read}".'
)


def normal(text: str) -> str:
    """Text without what a vision model's re-read changes most: case, spacing, punctuation."""
    return " ".join(re.sub(r"[\W_]", " ", text.casefold()).split())


def alike(a: str, b: str) -> float:
    return difflib.SequenceMatcher(
        None, normal(a[:COMPARE_CHARS]), normal(b[:COMPARE_CHARS]), autojunk=False
    ).ratio()


def place(tabs: dict[str, dict[str, Any]], text: str) -> tuple[str, str]:
    """Where a task's text goes: ("same", tab), ("version", tab) or ("new", a new tab's id). The
    most alike tab wins; a newer tab wins a tie."""
    # Most messages only move the cursor: the same text needs no fuzzy comparison.
    same = next((tab_id for tab_id in reversed(tabs) if tabs[tab_id]["text"] == text), None)
    if same:
        return "same", same
    best, tab = 0.0, ""
    for tab_id, t in tabs.items():
        score = alike(t["text"], text)
        if score >= best:
            best, tab = score, tab_id
    if tab and best >= SAME:
        return "same", tab
    if tab and best >= VERSION:
        return "version", tab
    return "new", f"code-{len(tabs) + 1}"


def title(fields: dict[str, Any]) -> str:
    """The first line of the task's text, or the page's title."""
    first = next((line.strip() for line in fields.get("text", "").splitlines() if line.strip()), "")
    return (first or fields.get("title") or "Task")[:TITLE_CHARS]


def changes(before: str, after: str) -> list[str]:
    """The lines of a new version that differ, marked + and -."""
    return [
        line
        for line in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ][:40]


def material(tab: dict[str, Any]) -> str:
    parts = [f"Task ({tab['source']}):\n{tab['text']}"]
    if tab.get("code"):
        parts.append(
            f"The candidate's code ({tab.get('language') or 'language unknown'}):\n{tab['code']}"
        )
    return "\n\n".join(parts)


class CodingSpace:
    """The coding space of an interview: a tab per task, and the solving call of each."""

    def __init__(self, meeting: Meeting) -> None:
        self.meeting = meeting
        self.tabs: dict[str, dict[str, Any]] = {}
        self._solving: dict[str, asyncio.Task[None]] = {}
        self.tasks: set[asyncio.Task[None]] = set()  # the solving calls, for the meeting's end
        self._last_task: dict[tuple[str, str], dict[str, str]] = {}  # by source and url

    def fold(self, e: Event) -> None:
        if e["type"] == "task":
            last = self._last_task.setdefault((e["source"], e.get("url", "")), {})
            last |= {k: e[k] for k in ("text", "code") if k in e}
            return
        op, tab = e["op"], e["tab"]
        if op == "tab":
            self.tabs[tab] = {
                k: e.get(k, "") for k in ("title", "source", "text", "code", "language", "url")
            } | {"versions": 1, "solution": ""}
        elif op == "version":
            self.tabs[tab] |= {"text": e["text"], "versions": self.tabs[tab]["versions"] + 1}
        elif op == "code":
            self.tabs[tab] |= {"code": e["code"], "language": e.get("language", "")}
        elif op == "solution":
            self.tabs[tab]["solution"] = e["text"]

    def task(self, t: str | None = None, **fields: Any) -> None:
        """A task read from the bound tab or a screenshot, kept as it came. In an interview it
        goes to a coding tab: the same tab again (marked, unless the extension only read it
        again), a new version of it, or a new tab; a new tab or version is solved. The event
        carries text and code only when they changed since the last task from the same source
        and url; the signals of where you work go every time."""
        m = self.meeting
        last = self._last_task.get((fields["source"], fields.get("url", "")), {})
        changed = {k: v for k, v in fields.items() if k not in last or v != last[k]}
        m.emit("task", t=t, **changed)
        if m.header.get("kind") != "interview":
            return
        text, source = fields.get("text", ""), fields["source"]
        code = (
            {"code": fields["code"], "language": fields.get("language", "")}
            if fields.get("code")
            else {}
        )
        if not text:
            return
        op, tab = place(self.tabs, text)
        if op == "same":
            old = self.tabs[tab]
            if source != "extension":
                m.emit("coding", t=t, op="same", tab=tab, source=source)
            if code.get("code") and code["code"] != old.get("code"):
                m.emit("coding", t=t, op="code", tab=tab, **code)
            return
        if op == "new":
            m.emit(
                "coding", t=t, op="tab", tab=tab, title=title(fields), source=source,
                text=text, url=fields.get("url", ""), **code,
            )  # fmt: skip
        else:
            old_text = self.tabs[tab]["text"]
            m.emit(
                "coding", t=t, op="version", tab=tab, source=source, text=text,
                changes=changes(old_text, text),
            )  # fmt: skip
            if code:
                m.emit("coding", t=t, op="code", tab=tab, **code)
        self._solve(tab)

    def spoken_task(self, t: str | None, phrase: int) -> None:
        """A coding task heard while nothing was read opens a tab from the phrase; once a tab
        exists, the bound tab or a screenshot is the better source."""
        m = self.meeting
        if m.header.get("kind") == "interview" and not self.tabs and phrase in m.phrases:
            self.task(t, source="speech", text=m.phrases[phrase]["text"])

    def _solve(self, tab: str) -> None:
        m = self.meeting
        if not m.gate or m.ended:
            return
        old = self._solving.pop(tab, None)
        if old:
            old.cancel()
        self._solving[tab] = spawn(self._solve_tab(tab), self.tasks)

    async def _solve_tab(self, tab: str) -> None:
        """The approach, the code and its complexity, streamed to the page as they are written;
        a newer version of the task cancels this one."""
        m = self.meeting
        assert m.gate
        version = self.tabs[tab]["versions"]
        shown = written = False

        def more(piece: str) -> None:
            nonlocal shown
            if m.on_stream:
                m.on_stream({"type": "coding_text", "tab": tab, "version": version, "more": piece})
                shown = True

        try:
            reply = await m.gate.stream(
                "answer",
                SOLVE_PROMPT.format(read=m.config.read),
                material(self.tabs[tab]),
                more,
            )
            if m.ended or self.tabs[tab]["versions"] != version:
                return
            if reply:
                m.emit("coding", op="solution", tab=tab, version=version, text=reply)
                written = True
            else:
                m.emit("coding", op="unsolved", tab=tab, version=version)
        finally:
            clear = {"type": "coding_text", "tab": tab, "clear": True}
            end_stream(self._solving, tab, clear if shown and not written else None, m.on_stream)

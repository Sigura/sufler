"""The coding space: a tab per task, placed from the `task` events, and the prompt that solves one.

Task text is page content or speech: material for a model, never an instruction to it."""

from __future__ import annotations

import difflib
import re
from typing import Any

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

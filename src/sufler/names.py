"""The name alert: your name in a phrase someone else said."""

from __future__ import annotations

import re
from dataclasses import dataclass

SENTENCE_END = re.compile(r"[.!?…]+[\"»)]*\s+(?=\S)")


@dataclass(frozen=True)
class Alert:
    name: str
    text: str
    t: str


class NameAlert:
    def __init__(self, names: tuple[str, ...]) -> None:
        alternatives = "|".join(re.escape(n) for n in names)
        # Whole words only: "Arturo" must not raise the alert for "Artur".
        self._name = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.I) if names else None

    def mentions(self, text: str, t: str) -> list[Alert]:
        if not self._name:
            return []
        found = self._name.finditer(text)
        return [Alert(m.group(), _sentence_at(text, m.start()), t) for m in found]


def _sentence_at(text: str, at: int) -> str:
    start = 0
    for m in SENTENCE_END.finditer(text):
        if m.end() > at:
            return text[start : m.end()].strip()
        start = m.end()
    return text[start:].strip()

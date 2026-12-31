"""The event log of one meeting: append-only, one JSON object per line."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

Event = dict[str, Any]


def clock(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return now.strftime("%H:%M:%S.") + str(now.microsecond // 100_000)


def seconds(t: str) -> float:
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def elapsed(start: str, end: str) -> float:
    """Seconds from `start` to `end`; a meeting may pass midnight, never a whole day."""
    return (seconds(end) - seconds(start)) % 86400


def read_log(path: Path, repair: bool = False) -> list[Event]:
    """Events of a log. A hub killed in the middle of a write leaves a cut last line:
    it is skipped, and with `repair` removed from the file so appends start on a clean line."""
    events: list[Event] = []
    good = 0
    with path.open("rb") as f:
        for line in f:
            if not line.endswith(b"\n"):
                break
            try:
                events.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"{path}: line {len(events) + 1} is not JSON") from exc
            good += len(line)
    if repair and good != path.stat().st_size:
        os.truncate(path, good)
    return events


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8")
        self.listeners: list[Callable[[Event], None]] = []

    def append(self, type_: str, t: str | None = None, **fields: Any) -> Event:
        event: Event = {"t": t or clock(), "type": type_, **fields}
        self._file.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._file.flush()
        for listener in self.listeners:
            listener(event)
        return event

    def close(self) -> None:
        self._file.close()

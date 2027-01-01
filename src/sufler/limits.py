"""The per-key request limit, in a file shared with every tool that follows the llm-limits rule."""

from __future__ import annotations

import fcntl
import hashlib
import os
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .config import ProviderConfig


def limit_file(provider: ProviderConfig) -> Path:
    """The requests a key sent in the last minute, one epoch second a line, shared with every
    tool that follows the same rule (llm-limits): sha256 of the host, a newline and the key."""
    host = urllib.parse.urlsplit(provider.url).hostname or provider.url
    key = os.environ.get(provider.key_env, "") if provider.key_env else ""
    name = hashlib.sha256(f"{host}\n{key}".encode()).hexdigest()[:16]
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return state / "llm-limits" / f"{name}.log"


@dataclass
class _Limit:
    """The shared limit file: the requests of the last minute, the limit learned from a 429
    ("limit N SINCE") and the end of a pause after one ("full UNTIL")."""

    sent: list[float]
    learned: int = 0
    since: float = 0.0
    full_until: float = 0.0

    @classmethod
    def read(cls, text: str, now: float) -> _Limit:
        limit = cls([])
        for line in text.splitlines():
            word, *rest = line.split()
            if word == "limit":
                limit.learned, limit.since = int(rest[0]), float(rest[1])
            elif word == "full":
                limit.full_until = float(rest[0])
            elif now - float(word) < 60:
                limit.sent.append(float(word))
        return limit

    def write(self) -> str:
        lines = [f"{t:.3f}" for t in self.sent]
        if self.learned:
            lines.append(f"limit {self.learned} {self.since:.3f}")
        if self.full_until:
            lines.append(f"full {self.full_until:.3f}")
        return "".join(f"{line}\n" for line in lines)

    def allowed(self, rpm: int, now: float) -> int:
        """The learned limit climbs back by one each minute without a 429, up to `rpm`."""
        if not self.learned:
            return rpm
        return min(rpm, self.learned + int((now - self.since) // 60))


@contextmanager
def _shared_limit(provider: ProviderConfig) -> Iterator[tuple[_Limit, float]]:
    path = limit_file(provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        now = time.time()
        limit = _Limit.read(f.read(), now)
        yield limit, now
        if limit.allowed(provider.rpm, now) >= provider.rpm:
            limit.learned = 0
        if limit.full_until <= now:
            limit.full_until = 0.0
        f.seek(0)
        f.truncate()
        f.write(limit.write())


def take_slot(provider: ProviderConfig, count: int = 1) -> bool:
    """Counts `count` requests against the provider's limit; False, counting nothing, when its
    key has no room for them in the last minute, from this or any other tool sharing the file, or is
    paused after a 429. The limit is `rpm`, or less while one learned from a 429 climbs back."""
    if not provider.rpm:
        return True
    with _shared_limit(provider) as (limit, now):
        room = limit.allowed(provider.rpm, now) - len(limit.sent)
        free = now >= limit.full_until and room >= count
        if free:
            limit.sent.extend([now] * count)
    return free


def note_refused(provider: ProviderConfig, retry_after: str | None) -> None:
    """A 429: the key allows fewer requests than were sent this minute. It rests until a
    request of that minute ages out, or for the server's Retry-After."""
    if not provider.rpm:
        return
    with _shared_limit(provider) as (limit, now):
        allowed = limit.allowed(provider.rpm, now)
        limit.learned, limit.since = max(1, min(allowed, len(limit.sent) - 1)), now
        rest = min(limit.sent) + 60 if limit.sent else now + 60
        if retry_after and retry_after.strip().isdigit():
            rest = now + int(retry_after)
        limit.full_until = max(limit.full_until, rest)

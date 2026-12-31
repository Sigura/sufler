"""Voice groups of one meeting, and the labels you gave voices in earlier ones.

A group is only "the same voice as before", never a confirmed identity: a saved label comes
back as a suggestion, which you take or ignore."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

# Starting values for ECAPA embeddings; to be tuned on recorded meetings.
JOIN_ABOVE = 0.5
SUGGEST_ABOVE = 0.55


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return -1.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else -1.0


def _merge(mean: list[float], count: int, vector: list[float]) -> list[float]:
    return [(m * count + v) / (count + 1) for m, v in zip(mean, vector, strict=True)]


class Labels:
    """The labels you gave, each with the mean embedding of the voice it was given to."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: dict[str, tuple[list[float], int]] = {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.items = {k: (v["vector"], v["count"]) for k, v in raw.items()}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        data = {k: {"vector": v, "count": n} for k, (v, n) in self.items.items()}
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def give(self, name: str, vector: list[float], count: int) -> None:
        old = self.items.get(name)
        if old and len(old[0]) == len(vector):
            mean, n = old
            merged = [(m * n + v * count) / (n + count) for m, v in zip(mean, vector, strict=True)]
            self.items[name] = (merged, n + count)
        else:
            self.items[name] = (vector, count)
        self.save()

    def forget(self, name: str) -> bool:
        if self.items.pop(name, None) is None:
            return False
        self.save()
        return True

    def suggest(self, vector: list[float]) -> str | None:
        best = max(self.items.items(), key=lambda kv: cosine(kv[1][0], vector), default=None)
        if best and cosine(best[1][0], vector) > SUGGEST_ABOVE:
            return best[0]
        return None


class Groups:
    """Voices of one meeting, grouped as they come: v1, v2, ..."""

    def __init__(self) -> None:
        self.means: dict[str, tuple[list[float], int]] = {}
        self.last: str | None = None

    def assign(self, vector: list[float]) -> str:
        best = max(self.means.items(), key=lambda kv: cosine(kv[1][0], vector), default=None)
        if best and cosine(best[1][0], vector) > JOIN_ABOVE:
            voice, (mean, n) = best
            self.means[voice] = (_merge(mean, n, vector), n + 1)
        else:
            voice = f"v{len(self.means) + 1}"
            self.means[voice] = (vector, 1)
        self.last = voice
        return voice

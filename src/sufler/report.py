"""The numbers of a call, from its event log: for the debug panel during the call and for the
report after it. The numbers-only form holds no text of the call: no phrase, title, name, query
or file path."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .board import Penalties
from .events import Event, clock, elapsed, read_log, since
from .kb import write_whole

LAST_LOOKUPS = 10
HISTORY = 20  # signals and size changes shown for the tile under the pointer
MINUTE_S = 60


def _delay(values: list[int]) -> dict[str, Any]:
    if not values:
        return {"last": None, "median": None, "worst": None, "count": 0}
    return {
        "last": values[-1],
        "median": int(statistics.median(values)),
        "worst": max(values),
        "count": len(values),
    }


def numbers(
    events: list[Event],
    full: bool = False,
    tile: str | None = None,
    now: str | None = None,
    lookups: int | None = LAST_LOOKUPS,
) -> dict[str, Any]:
    """Delays, speech, models, rates, lookups and what you did to tiles. Rates per minute are
    over the last minute before `now` (the last event when not given) and over the whole call.
    `lookups` is how many of the last lookups to list, None for all. With `tile`, that tile's
    signals, sizes, penalty and mute state. `full` adds queries, file paths and titles."""
    header = next((e for e in events if e["type"] == "meeting"), events[0] if events else None)
    start = header["t"] if header else clock()
    now = now or (events[-1]["t"] if events else start)
    length = max(since(start, now), 1.0)

    def rate(found: list[Event], count: Callable[[Event], int] = lambda e: 1) -> dict[str, Any]:
        recent = [e for e in found if length - MINUTE_S < since(start, e["t"]) <= length]
        return {
            "last_minute": sum(map(count, recent)),
            "average": round(sum(map(count, found)) * MINUTE_S / length, 1),
        }

    calls = [e for e in events if e["type"] == "call"]
    phrases = [e for e in events if e["type"] == "phrase" and not e.get("kept")]
    speech = [e for e in events if e["type"] == "speech"]
    options: list[str] = []
    for e in speech:
        if not options or options[-1] != e["option"]:
            options.append(e["option"])
    models: dict[tuple[str, str, str], dict[str, Any]] = {}
    for c in calls:
        if c.get("skipped") or c.get("cancelled"):
            continue
        key = (str(c.get("stage", "")), str(c.get("provider", "")), str(c.get("model", "")))
        row = models.setdefault(
            key,
            {"stage": key[0], "provider": key[1], "model": key[2], "calls": 0, "errors": 0},
        )
        row["calls"] += 1
        row["errors"] += "error" in c
        row["tokens"] = row.get("tokens", 0) + int(c.get("tokens") or 0)
    embeds = [c for c in calls if c.get("stage") == "embed" and "ms" in c]
    searches = [e for e in events if e["type"] == "lookup"]
    titles = {
        e["id"]: e.get("title", "") for e in events if e["type"] == "tile" and e["op"] == "add"
    }
    shown = searches[-lookups:] if lookups else searches
    found: dict[str, Any] = {
        "minutes": round(length / MINUTE_S, 1),
        "delays": {
            "speech": _delay([int(p["lag_ms"]) for p in phrases if "lag_ms" in p]),
            "outline": _delay(
                [int(c["ms"]) for c in calls if c.get("stage") == "keeper" and "ms" in c]
            ),
            "details": _delay(
                [
                    int(c["first_ms"])
                    for c in calls
                    if c.get("stage") == "details" and c.get("first_ms") is not None
                ]
            ),
            "translation": _delay(
                [int(e["ms"]) for e in events if e["type"] == "translation" and "ms" in e]
            ),
        },
        "speech": {
            "option": options[-1] if options else "",
            "options": options,
            "pieces": rate(phrases),
            "waiting": int(speech[-1].get("kept", 0)) if speech else 0,
        },
        "models": sorted(models.values(), key=lambda r: (r["stage"], r["provider"], r["model"])),
        "embeddings": rate(embeds, lambda e: int(e.get("texts", 1))),
        "searches": rate(searches),
        "lookups": [_lookup(e, titles, full) for e in shown],
        "tiles": {
            "clicked": _count(events, "focus", "tile"),
            "pinned": _count(events, "pin", "on"),
            "dismissed": _count(events, "dismiss"),
            "diagrams": _count(events, "details", "diagram"),
            "diagrams_failed": _count(events, "diagram_failed"),
        },
    }
    if tile is not None:
        found["tile"] = _tile(events, tile, full)
    return found


def _count(events: list[Event], kind: str, key: str = "") -> int:
    """Events of a kind; with `key`, only those where it is set."""
    return sum(1 for e in events if e["type"] == kind and (not key or e.get(key)))


def _lookup(e: Event, titles: dict[str, str], full: bool) -> dict[str, Any]:
    results = e.get("results") or []
    row: dict[str, Any] = {
        "t": e["t"],
        "results": [
            {"path": r["path"], "line": r["line"], "close": r["close"]} if full else r["close"]
            for r in results
        ],
        "tile": e.get("tile"),
    }
    if full:
        row["query"] = e.get("query", "")
        row["title"] = titles.get(e.get("tile") or "", "")
    return row


def _tile(events: list[Event], tile_id: str, full: bool) -> dict[str, Any]:
    """The tile's history as the log tells it; the penalty is folded the way the meeting does."""
    added = next(
        (e for e in events if e["type"] == "tile" and e["op"] == "add" and e["id"] == tile_id),
        None,
    )
    sizes: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    penalties = Penalties()
    pinned = False
    for e in events:
        penalties.fold(e)
        kind = e["type"]
        if kind == "tile" and e["id"] == tile_id and e["op"] != "remove":
            sizes.append({"t": e["t"], "size": e.get("size"), "why": e.get("why", e["op"])})
        elif kind == "signal" and e["tile"] == tile_id:
            signal = {"t": e["t"], "why": e["why"]}
            signal |= {k: e[k] for k in ("close", "boost", "penalty") if k in e}
            signals.append(signal)
        elif kind == "pin" and e["tile"] == tile_id:
            pinned = bool(e["on"])
    found: dict[str, Any] = {
        "id": tile_id,
        "group": added.get("group", "") if added else "",
        "size": sizes[-1]["size"] if sizes else None,
        "signals": signals[-HISTORY:],
        "sizes": sizes[-HISTORY:],
        "penalty": max(penalties.left.get(tile_id, 0), 0),
        "muted": bool(sizes) and sizes[-1]["why"] == "muted",
        "pinned": pinned,
    }
    if full:
        found["title"] = added.get("title", "") if added else ""
    return found


def _cell(value: Any) -> str:
    return "" if value is None else str(value)


def _table(heading: str, head: list[str], rows: list[list[Any]]) -> list[str]:
    def row(cells: list[Any]) -> str:
        return f"| {' | '.join(_cell(c) for c in cells)} |"

    return [f"## {heading}", "", row(head), "|" + "---|" * len(head), *map(row, rows), ""]


def markdown(found: dict[str, Any], full: bool) -> str:
    """The report as Markdown. It is kept out of the index: a later call never finds it."""
    rows = ["---", "index: false", "---", "", "# Report", ""]
    rows += [f"The call ran {found['minutes']} minutes.", ""]
    names = {
        "speech": "Phrase end to text",
        "outline": "Text to outline update",
        "details": "Click to first words of details",
        "translation": "Text to translation",
    }
    delays = [
        [name, *(found["delays"][key][k] for k in ("last", "median", "worst", "count"))]
        for key, name in names.items()
    ]
    rows += _table("Delays (ms)", ["Delay", "Last", "Median", "Worst", "Count"], delays)
    s = found["speech"]
    rows += _table(
        "Speech",
        ["Options used", "Pieces per minute", "Pieces waiting at the end"],
        [[", ".join(s["options"]) or "none", s["pieces"]["average"], s["waiting"]]],
    )
    rows += _table(
        "Models",
        ["Stage", "Provider", "Model", "Calls", "Errors", "Tokens"],
        [
            [m[k] for k in ("stage", "provider", "model", "calls", "errors", "tokens")]
            for m in found["models"]
        ],
    )
    rows += _table(
        "Per minute",
        ["Count", "Last minute", "Call average"],
        [
            [name, found[key]["last_minute"], found[key]["average"]]
            for key, name in (("embeddings", "Embeddings"), ("searches", "Searches"))
        ],
    )
    t = found["tiles"]
    rows += _table(
        "Tiles",
        ["Clicked", "Pinned", "Dismissed", "Diagrams", "Diagrams not drawn"],
        [[t[k] for k in ("clicked", "pinned", "dismissed", "diagrams", "diagrams_failed")]],
    )
    if full:
        lookups = [
            [
                lk["t"],
                _flat(lk["query"]),
                ", ".join(f"{r['path']}:{r['line']} {r['close']}" for r in lk["results"]),
                _flat(f"{lk['tile']} {lk['title']}" if lk["tile"] else ""),
            ]
            for lk in found["lookups"]
        ]
        rows += _table("Lookups", ["Time", "Query", "Results", "Tile"], lookups)
    else:
        lookups = [
            [lk["t"], ", ".join(str(c) for c in lk["results"]), lk["tile"]]
            for lk in found["lookups"]
        ]
        rows += _table("Lookups", ["Time", "Closeness", "Tile"], lookups)
    return "\n".join(rows[:-1]) + "\n"


def _flat(text: str) -> str:
    return " ".join(text.split()).replace("|", "/")


def private(events: list[Event]) -> bool:
    header = next((e for e in events if e["type"] == "meeting"), {})
    made_private = any(e["type"] == "action" and e.get("name") == "private" for e in events)
    return header.get("profile") == "private" or made_private


def write(log: Path, full: bool = False) -> Path:
    """Writes `report.md`, or with `full` `report-full.md`, beside the log at `log`."""
    found = numbers(read_log(log), full, lookups=None)
    out = log.parent / ("report-full.md" if full else "report.md")
    write_whole(out, markdown(found, full))
    return out


def load(said: list[str], embeds: list[dict[str, Any]], searches: int) -> dict[str, Any]:
    """How much embedding and searching the call took, per phrase and per minute of talk:
    `said` holds the phrases' times, `embeds` the embedding calls."""
    minutes = elapsed(said[0], said[-1]) / 60 if len(said) > 1 else 0.0
    done = [e for e in embeds if "error" not in e]
    why: dict[str, int] = {}
    for e in done:
        why[e.get("why", "")] = why.get(e.get("why", ""), 0) + 1

    def rate(n: int, per: float) -> float:
        return round(n / per, 2) if per else 0.0

    return {
        "phrases": len(said),
        "minutes": round(minutes, 2),
        "embeds": len(done),
        "embed_texts": sum(int(e.get("texts", 1)) for e in done),
        "embed_errors": len(embeds) - len(done),
        "embed_ms": sum(int(e.get("ms", 0)) for e in embeds),
        "embed_chars": sum(int(e["chars"]) for e in embeds),
        "embeds_by_why": why,
        "searches": searches,
        "per_phrase": {
            "embeds": rate(len(done), len(said)),
            "searches": rate(searches, len(said)),
        },
        "per_minute": {
            "embeds": rate(len(done), minutes),
            "searches": rate(searches, minutes),
        },
    }

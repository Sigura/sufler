"""The numbers of a call, from its event log: for the debug panel during the call and for the
report after it. The numbers-only form holds no text of the call: no phrase, title, name, query
or file path."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .events import Event, clock, elapsed, read_log
from .kb import write_whole
from .meeting import DISMISS_PENALTY

LAST_LOOKUPS = 10
HISTORY = 20  # signals and size changes shown for the tile under the pointer
MINUTE_S = 60


def _since(start: str, t: str) -> float:
    """Seconds from `start` to `t`; a little negative for a phrase timed just before it."""
    s = elapsed(start, t)
    return s - 86400 if s > 43200 else s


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
    length = max(_since(start, now), 1.0)

    def rate(found: list[Event], count: Callable[[Event], int] = lambda e: 1) -> dict[str, Any]:
        recent = [e for e in found if length - MINUTE_S < _since(start, e["t"]) <= length]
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
            "clicked": sum(1 for e in events if e["type"] == "focus" and e.get("tile")),
            "pinned": sum(1 for e in events if e["type"] == "pin" and e.get("on")),
            "dismissed": sum(1 for e in events if e["type"] == "dismiss"),
            "diagrams": sum(1 for e in events if e["type"] == "details" and e.get("diagram")),
            "diagrams_failed": sum(1 for e in events if e["type"] == "diagram_failed"),
        },
    }
    if tile is not None:
        found["tile"] = _tile(events, tile, full)
    return found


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
    penalty: dict[str, int] = {}
    matched: dict[int, list[str]] = {}
    dismisses: list[Event] = []
    pinned = False
    for e in events:
        kind = e["type"]
        if kind == "tile" and e["id"] == tile_id and e["op"] != "remove":
            sizes.append({"t": e["t"], "size": e.get("size"), "why": e.get("why", e["op"])})
        elif kind == "signal":
            if e.get("phrase") is not None:
                matched.setdefault(e["phrase"], []).append(e["tile"])
            if e.get("penalty"):
                penalty[e["tile"]] = penalty.get(e["tile"], 1) - 1
            if e["tile"] == tile_id:
                signal = {"t": e["t"], "why": e["why"]}
                signal |= {k: e[k] for k in ("close", "boost", "penalty") if k in e}
                signals.append(signal)
        elif kind == "dismiss":
            dismisses.append(e)
            for sibling in e.get("siblings", []):
                penalty[sibling] = DISMISS_PENALTY
        elif kind == "focus" and e.get("tile"):
            for i in [e["tile"], *e.get("related", [])]:
                penalty.pop(i, None)
        elif kind == "pin" and e["tile"] == tile_id:
            pinned = bool(e["on"])
            if pinned:
                penalty.pop(tile_id, None)
        elif kind == "mark" and e.get("mark") == "question_to_me":
            for i in matched.get(e["phrase"], []):
                penalty.pop(i, None)
        elif kind == "action" and e.get("name") == "undo_dismiss" and dismisses:
            for sibling in dismisses.pop().get("siblings", []):
                penalty.pop(sibling, None)
    found: dict[str, Any] = {
        "id": tile_id,
        "group": added.get("group", "") if added else "",
        "size": sizes[-1]["size"] if sizes else None,
        "signals": signals[-HISTORY:],
        "sizes": sizes[-HISTORY:],
        "penalty": max(penalty.get(tile_id, 0), 0),
        "muted": bool(sizes) and sizes[-1]["why"] == "muted",
        "pinned": pinned,
    }
    if full:
        found["title"] = added.get("title", "") if added else ""
    return found


def _cell(value: Any) -> str:
    return "" if value is None else str(value)


def markdown(found: dict[str, Any], full: bool) -> str:
    """The report as Markdown. It is kept out of the index: a later call never finds it."""
    rows = ["---", "index: false", "---", "", "# Report", ""]
    rows += [f"The call ran {found['minutes']} minutes.", ""]
    rows += [
        "## Delays (ms)",
        "",
        "| Delay | Last | Median | Worst | Count |",
        "|---|---|---|---|---|",
    ]
    names = {
        "speech": "Phrase end to text",
        "outline": "Text to outline update",
        "details": "Click to first words of details",
        "translation": "Text to translation",
    }
    for key, name in names.items():
        d = found["delays"][key]
        cells = [_cell(d[k]) for k in ("last", "median", "worst", "count")]
        rows.append(f"| {name} | {' | '.join(cells)} |")
    s = found["speech"]
    rows += [
        "",
        "## Speech",
        "",
        "| Options used | Pieces per minute | Pieces waiting at the end |",
    ]
    rows += ["|---|---|---|"]
    rows.append(
        f"| {', '.join(s['options']) or 'none'} | {s['pieces']['average']} | {s['waiting']} |"
    )
    rows += ["", "## Models", "", "| Stage | Provider | Model | Calls | Errors | Tokens |"]
    rows += ["|---|---|---|---|---|---|"]
    for m in found["models"]:
        cells = [m["stage"], m["provider"], m["model"], m["calls"], m["errors"], m["tokens"]]
        rows.append(f"| {' | '.join(str(c) for c in cells)} |")
    rows += ["", "## Per minute", "", "| Count | Last minute | Call average |", "|---|---|---|"]
    for key, name in (("embeddings", "Embeddings"), ("searches", "Searches")):
        rows.append(f"| {name} | {found[key]['last_minute']} | {found[key]['average']} |")
    t = found["tiles"]
    rows += ["", "## Tiles", ""]
    rows += [
        "| Clicked | Pinned | Dismissed | Diagrams | Diagrams not drawn |",
        "|---|---|---|---|---|",
    ]
    cells = [t["clicked"], t["pinned"], t["dismissed"], t["diagrams"], t["diagrams_failed"]]
    rows.append(f"| {' | '.join(str(c) for c in cells)} |")
    rows += ["", "## Lookups", ""]
    if full:
        rows += ["| Time | Query | Results | Tile |", "|---|---|---|---|"]
        for lk in found["lookups"]:
            results = ", ".join(f"{r['path']}:{r['line']} {r['close']}" for r in lk["results"])
            tile = f"{lk['tile']} {lk['title']}" if lk["tile"] else ""
            rows.append(f"| {lk['t']} | {_flat(lk['query'])} | {results} | {_flat(tile)} |")
    else:
        rows += ["| Time | Closeness | Tile |", "|---|---|---|"]
        for lk in found["lookups"]:
            closeness = ", ".join(str(c) for c in lk["results"])
            rows.append(f"| {lk['t']} | {closeness} | {_cell(lk['tile'])} |")
    return "\n".join(rows) + "\n"


def _flat(text: str) -> str:
    return " ".join(text.split()).replace("|", "/")


def private(events: list[Event]) -> bool:
    header = next((e for e in events if e["type"] == "meeting"), {})
    made_private = any(e["type"] == "action" and e.get("name") == "private" for e in events)
    return header.get("profile") == "private" or made_private


def write(path: Path, full: bool = False) -> Path:
    """Writes `report.md`, or with `full` `report-full.md`, beside the log. `path` is the
    meeting's folder or its log."""
    log = path / "events.jsonl" if path.is_dir() else path
    found = numbers(read_log(log), full, lookups=None)
    out = log.parent / ("report-full.md" if full else "report.md")
    write_whole(out, markdown(found, full))
    return out

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from sufler import cli, report
from sufler.config import Config
from sufler.events import EventLog, read_log
from sufler.replay import replay

PHRASES = ["Anna asks about the rollback.", "Boris has the plan.", "Then we ship on Friday."]
SECRETS = ["rollback plan", "notes/acme/rollback.md", "Rollback runbook", "Sync with Anna"]


def scripted(path: Path) -> Path:
    """A two-minute call: three phrases, two keeper calls, one details call, two embeddings,
    one search that made a tile, and a click, a pin and a dismiss."""
    log = EventLog(path)
    rows: list[tuple[str, str, dict[str, Any]]] = [
        ("00:00.0", "meeting", {"profile": "company", "title": "Sync with Anna", "date": "x"}),
        (
            "00:00.0",
            "tile",
            {
                "op": "add",
                "id": "prep-1",
                "group": "prep",
                "size": "sticker",
                "title": "Release checklist",
                "keys": [],
                "source": "",
            },
        ),
        ("00:00.5", "speech", {"option": "laptop GPU", "kept": 0}),
        (
            "00:10.0",
            "phrase",
            {"id": 1, "speaker": "others", "name": "Anna", "text": PHRASES[0], "lag_ms": 400},
        ),
        (
            "00:11.0",
            "call",
            {"stage": "keeper", "provider": "local", "model": "m", "tokens": 50, "ms": 900},
        ),
        (
            "00:40.0",
            "phrase",
            {"id": 2, "speaker": "others", "name": "Boris", "text": PHRASES[1], "lag_ms": 600},
        ),
        (
            "00:40.5",
            "call",
            {"stage": "embed", "provider": "local", "model": "e", "tokens": 5, "ms": 30},
        ),
        (
            "00:41.0",
            "lookup",
            {
                "id": "lookup-1",
                "phrase": 2,
                "query": "rollback plan",
                "results": [{"path": "notes/acme/rollback.md", "line": 3, "close": 0.82}],
                "tile": "store-1",
            },
        ),
        (
            "00:41.0",
            "tile",
            {
                "op": "add",
                "id": "store-1",
                "group": "store",
                "size": "sticker",
                "title": "Rollback runbook",
                "keys": [],
                "source": "notes/acme/rollback.md",
                "lookup": "lookup-1",
            },
        ),
        ("00:41.0", "signal", {"tile": "store-1", "phrase": 2, "why": "store", "close": 0.82}),
        ("01:00.0", "speech", {"option": "keep", "kept": 1}),
        (
            "01:30.0",
            "phrase",
            {"id": 3, "speaker": "me", "name": "You", "text": PHRASES[2], "lag_ms": 2000},
        ),
        (
            "01:31.0",
            "call",
            {"stage": "keeper", "provider": "local", "model": "m", "error": "local unreachable"},
        ),
        ("01:40.0", "focus", {"tile": "prep-1", "related": []}),
        ("01:40.0", "signal", {"tile": "prep-1", "phrase": None, "why": "click"}),
        ("01:40.0", "tile", {"op": "size", "id": "prep-1", "size": "card", "why": "signal"}),
        (
            "01:42.0",
            "call",
            {
                "stage": "details",
                "provider": "local",
                "model": "m",
                "tokens": 80,
                "ms": 1500,
                "first_ms": 300,
            },
        ),
        ("01:50.0", "pin", {"tile": "prep-1", "on": True}),
        (
            "01:55.0",
            "dismiss",
            {
                "tile": "store-1",
                "title": "Rollback runbook",
                "useful": False,
                "siblings": ["prep-1"],
                "lookup": "lookup-1",
            },
        ),
        ("01:55.0", "tile", {"op": "remove", "id": "store-1"}),
        (
            "01:58.0",
            "call",
            {
                "stage": "embed",
                "provider": "local",
                "model": "e",
                "tokens": 0,
                "ms": 20,
                "texts": 3,
            },
        ),
        ("02:00.0", "end", {}),
    ]
    for t, kind, fields in rows:
        log.append(kind, f"12:{t}", **fields)
    log.close()
    return path


def test_the_numbers_of_a_scripted_call(tmp_path: Path) -> None:
    found = report.numbers(read_log(scripted(tmp_path / "events.jsonl")), tile="prep-1")
    assert found["minutes"] == 2.0
    assert found["delays"] == {
        "speech": {"last": 2000, "median": 600, "worst": 2000, "count": 3},
        "outline": {"last": 900, "median": 900, "worst": 900, "count": 1},
        "details": {"last": 300, "median": 300, "worst": 300, "count": 1},
        "translation": {"last": None, "median": None, "worst": None, "count": 0},
    }
    assert found["speech"] == {
        "option": "keep",
        "options": ["laptop GPU", "keep"],
        "pieces": {"last_minute": 1, "average": 1.5},
        "waiting": 1,
    }
    assert found["models"] == [
        {
            "stage": "details",
            "provider": "local",
            "model": "m",
            "calls": 1,
            "errors": 0,
            "tokens": 80,
        },
        {"stage": "embed", "provider": "local", "model": "e", "calls": 2, "errors": 0, "tokens": 5},
        {
            "stage": "keeper",
            "provider": "local",
            "model": "m",
            "calls": 2,
            "errors": 1,
            "tokens": 50,
        },
    ]
    assert found["embeddings"] == {"last_minute": 3, "average": 2.0}
    assert found["searches"] == {"last_minute": 0, "average": 0.5}
    tiles = {"clicked": 1, "pinned": 1, "dismissed": 1, "diagrams": 0, "diagrams_failed": 0}
    assert found["tiles"] == tiles  # the scripted call's details carry no diagram
    assert found["lookups"] == [{"t": "12:00:41.0", "results": [0.82], "tile": "store-1"}]
    tile = found["tile"]
    assert [s["why"] for s in tile["signals"]] == ["click"]
    assert [(s["size"], s["why"]) for s in tile["sizes"]] == [
        ("sticker", "add"),
        ("card", "signal"),
    ]
    # Pinned, then a dismissed sibling gave it a penalty again.
    assert tile["pinned"] and tile["penalty"] == 1 and not tile["muted"]
    assert "title" not in tile


def test_the_numbers_only_report_holds_no_text_of_the_call(tmp_path: Path) -> None:
    log = scripted(tmp_path / "events.jsonl")
    short = report.markdown(report.numbers(read_log(log)), full=False)
    full = report.markdown(report.numbers(read_log(log), full=True), full=True)
    for secret in SECRETS[:3]:
        assert secret in full and secret not in short
    for text in [*PHRASES, "Anna", "Boris", "Sync with Anna", "Release checklist"]:
        assert text not in short
    assert "| 12:00:41.0 | 0.82 | store-1 |" in short


async def test_sufler_report_writes_into_the_meeting_folder_and_works_on_a_replay(
    tmp_path: Path, config: Config
) -> None:
    folder = tmp_path / "meeting"
    log = scripted(folder / "events.jsonl")
    assert cli._report(argparse.Namespace(path=folder, full=False), config) == 0
    assert "| Phrase end to text | 2000 | 600 | 2000 | 3 |" in (folder / "report.md").read_text()
    assert cli._report(argparse.Namespace(path=log, full=True), config) == 0
    assert "notes/acme/rollback.md:3 0.82" in (folder / "report-full.md").read_text()

    again = tmp_path / "again" / "events.jsonl"
    (await replay(read_log(log), again, config)).log.close()
    assert cli._report(argparse.Namespace(path=again, full=False), config) == 0
    assert (again.parent / "report.md").read_text() == (folder / "report.md").read_text()


def test_a_private_call_has_no_report(tmp_path: Path, config: Config) -> None:
    log = EventLog(tmp_path / "private.jsonl")
    log.append("meeting", "12:00:00.0", profile="private", title="x")
    log.close()
    assert cli._report(argparse.Namespace(path=log.path, full=False), config) == 1
    assert not (tmp_path / "report.md").exists()

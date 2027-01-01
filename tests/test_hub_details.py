"""Questions, details, diagrams and interview types."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from conftest import Script, say, until
from hub_rig import Rig, add_tile, sizes

from sufler import meeting as meeting_module
from sufler.config import (
    Config,
)
from sufler.events import read_log
from sufler.meeting import Meeting
from sufler.replay import replay
from sufler.report import numbers


async def test_a_question_no_tile_covers_becomes_a_large_tile_from_the_talk(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "p", ["p-value"])
    seen: list[dict[str, Any]] = []

    def second(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material)
        return {
            "op": "append",
            "tiles": [
                # Covered by the p-value tile, and by the tile from the first question.
                {"phrase": 2, "title": "P-values", "keys": ["p-value"]},
                {"phrase": 2, "title": "Sample size again", "keys": ["sample size"]},
                # A key word nobody said leaves the subject with none.
                {"phrase": 2, "title": "Budget", "keys": ["budget"]},
                {"phrase": 2, "title": "Seasonality of the traffic", "keys": ["seasonality"]},
            ],
        }

    first = {
        "op": "append",
        "marks": [{"phrase": 1, "mark": "question_to_me"}],
        "tiles": [
            {"phrase": 1, "title": "Choice of sample size", "keys": ["sample size", "power"]}
        ],
    }
    script.keeper = [first, second]
    await say(meeting, 1, "Artur, how do you pick the sample size?")
    await say(meeting, 5, "We looked at the p-value and the seasonality.")
    talk = {
        i: (t["title"], t["keys"], t["size"])
        for i, t in meeting.tiles.items()
        if t["group"] == "talk"
    }
    assert talk == {
        "talk-1": ("Choice of sample size", ["sample size"], "large"),
        "talk-2": ("Seasonality of the traffic", ["seasonality"], "sticker"),
    }
    assert seen[0]["tiles"] == ["p", "Choice of sample size"]
    # The title is the keeper's wording: no phrase of the talk on screen (win-17).
    assert not {t[0] for t in talk.values()} & {p["text"] for p in meeting.phrases.values()}
    # Later phrases give it signals like any other tile.
    await say(meeting, 9, "And the seasonality, what about it?")
    assert sizes(meeting)["talk-2"] == "large"
    await meeting.finish()
    # A replay of the phrases makes the tiles from the talk again from the keeper; it does not
    # copy them from the log. With no keeper in reach it makes none.
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == {"p": "sticker"}


async def test_win_02_03_details_are_written_once_from_your_note(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    note = config.kb / "notes" / "sync" / "ab-test.md"
    note.parent.mkdir(parents=True)
    note.write_text("---\nscope: company\n---\n# A/B tests\n\nPower 0.8 at alpha 0.05.\n")
    (tmp_path / "secret.md").write_text("not part of the knowledge base")
    add_tile(meeting, "ab", ["A/B test"], source="notes/sync/ab-test.md")
    add_tile(meeting, "p", ["A/B test", "p-value"], source="../secret.md")
    add_tile(meeting, "far", ["budget"])
    await say(meeting, 1, "Did the A/B test reach significance?")
    seen: list[dict[str, Any]] = []

    def written(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material)
        # A document that was not listed is no source.
        return {"explain": "Power 0.8 at alpha 0.05.", "example": "Two buttons.", "sources": [1, 9]}

    script.details = [written, lambda m: seen.append(m) or {"explain": "The p-value."}]
    meeting.focus("ab", "12:00:02.0")
    await asyncio.gather(*meeting.gathered.tasks)
    assert seen[0]["note"] == note.read_text()
    assert seen[0]["said"] == [{"name": "Anna", "text": "Did the A/B test reach significance?"}]
    assert [d["path"] for d in seen[0]["documents"]] == ["notes/sync/ab-test.md", "../secret.md"]
    assert meeting.tiles["ab"]["details"] == {
        "explain": "Power 0.8 at alpha 0.05.",
        "example": "Two buttons.",
        "sources": [{"path": "notes/sync/ab-test.md", "title": "ab"}],
    }
    # Let go and gather again: the details show at once and are not written again.
    meeting.focus(None, "12:00:03.0")
    meeting.focus("ab", "12:00:04.0")
    assert not meeting.gathered.tasks
    # Another tile gets its own; a source outside the knowledge base is never read.
    meeting.focus("p", "12:00:05.0")
    await meeting.finish()
    assert seen[1]["note"] == ""
    assert [stage for _, stage in script.calls].count("details") == 2
    again = await replay(read_log(meeting.log.path), tmp_path / "again.jsonl", config)
    assert again.tiles["ab"]["details"] == meeting.tiles["ab"]["details"]


FLOW = "flowchart LR\n  A[Request] --> B[Cache]\n  B --> C[Database]"


async def test_a_diagram_comes_with_the_details_and_replays(
    tmp_path: Path, config: Config, meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "cache", ["cache"])
    add_tile(meeting, "long", ["budget"])
    # A %% line may carry a directive that changes the renderer's settings: it is dropped.
    directive = '%%{init: {"securityLevel": "loose"}}%%\n'
    script.details = [
        lambda m: {"explain": "Reads go through the cache.", "diagram": directive + FLOW},
        lambda m: {"explain": "Too long to draw.", "diagram": "flowchart LR\n" + "A-->B\n" * 400},
    ]
    meeting.focus("cache", "12:00:01.0")
    await asyncio.gather(*meeting.gathered.tasks)
    meeting.focus("long", "12:00:02.0")
    await meeting.finish()
    details = {e["tile"]: e for e in read_log(meeting.log.path) if e["type"] == "details"}
    assert details["cache"]["diagram"] == FLOW
    assert "diagram" not in details["long"]
    assert numbers(read_log(meeting.log.path))["tiles"]["diagrams"] == 1
    again = await replay(read_log(meeting.log.path), tmp_path / "again.jsonl", config)
    assert again.tiles["cache"]["diagram"] == FLOW


async def test_a_diagram_that_does_not_parse_is_logged_once_and_counted(
    tmp_path: Path, config: Config, script: Script
) -> None:
    script.details = [
        lambda m: {"explain": "Reads go through the cache.", "diagram": "flowchart ->"}
    ]
    pack = config.kb / "packs" / "call"
    pack.mkdir(parents=True)
    (pack / "agenda.md").write_text("# Agenda\n- Cache\n- Budget\n")
    async with Rig(tmp_path, config, script) as rig:
        await rig.start()
        tile = next(m for m in rig.messages if m["type"] == "tile")["id"]
        await rig.send(rig.page, type="focus", tile=tile)
        sent = await rig.wait("details")
        assert sent["diagram"] == "flowchart ->" and sent["explain"]
        # The page could not draw it, and a page that opens later fails on it again.
        for _ in range(2):
            await rig.send(
                rig.page, type="diagram_failed", tile=tile, error="Parse error on line 1"
            )
        # A tile with no diagram logs nothing.
        other = [m for m in rig.messages if m["type"] == "tile"][1]["id"]
        await rig.send(rig.page, type="diagram_failed", tile=other, error="made up")
        await asyncio.sleep(0.2)
        m = rig.hub.meeting
        assert m is not None
        failed = [e for e in read_log(m.log.path) if e["type"] == "diagram_failed"]
        assert [(e["tile"], e["error"]) for e in failed] == [(tile, "Parse error on line 1")]
        await rig.send(rig.page, type="debug", on=True)
        debug = await rig.wait("debug")
        assert (debug["tiles"]["diagrams"], debug["tiles"]["diagrams_failed"]) == (1, 1)


async def test_a_removed_tile_cancels_its_details_call(meeting: Meeting, script: Script) -> None:
    add_tile(meeting, "gone", ["budget"])
    add_tile(meeting, "pack", ["hiring"], source="notes/sync/hiring.md")
    add_tile(meeting, "whole", ["release"])
    meeting.tiles["whole"]["points"] = ["date", "rollback"]
    removals = {
        "gone": lambda: meeting.dismiss("gone", "12:00:02.0"),
        "pack": lambda: meeting.swap_notes("sync", [], "12:00:02.0"),
        "whole": lambda: meeting.divide("whole", "12:00:02.0"),
    }
    for tile_id, remove in removals.items():
        meeting.focus(tile_id, "12:00:01.0")
        (task,) = meeting.gathered.tasks
        remove()
        assert tile_id not in meeting.tiles and not meeting.gathered.tasks
        await asyncio.sleep(0)
        assert task.cancelled()
    await meeting.finish()
    assert "details" not in [stage for _, stage in script.calls]


async def test_a_tile_removed_while_the_meeting_finishes_does_not_break_the_finish(
    meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "gone", ["budget"])
    started, release = threading.Event(), threading.Event()

    def slow(material: dict[str, Any]) -> dict[str, Any]:
        started.set()
        release.wait(5)
        return {"explain": "Late."}

    script.details = [slow]
    meeting.focus("gone", "12:00:01.0")
    finishing = asyncio.create_task(meeting.finish())
    await asyncio.to_thread(started.wait, 5)
    meeting.dismiss("gone", "12:00:02.0")
    try:
        await finishing
    finally:
        release.set()
    assert meeting.ended


async def test_pack_01_the_packs_terms_go_to_speech_to_text(
    tmp_path: Path, config: Config, script: Script
) -> None:
    backend = config.kb / "packs" / "backend"
    backend.mkdir(parents=True)
    (backend / "PACK.md").write_text("# Backend\n")
    (backend / "terms.txt").write_text("Kafka\n\n  Artur \nPostgreSQL\n")
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(kind="interview", pack="backend", title="Acme")
    assert rig.speech.texts[0]["words"] == ["Artur", "Артур", "Kafka", "PostgreSQL"]


async def test_win_07_14_an_interview_loads_its_type_and_can_change_it(
    tmp_path: Path, config: Config, script: Script, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(meeting_module, "KEEPER_EVERY_S", 0.2)
    backend = config.kb / "packs" / "backend"
    (backend / "skills" / "system-design").mkdir(parents=True)
    (backend / "PACK.md").write_text("# Backend\n")
    (backend / "skills" / "system-design" / "SKILL.md").write_text(
        "Design a service.\n\nParts, a diagram, 2 trade-offs.\n"
    )
    notes = config.kb / "notes" / "data-scientist"
    notes.mkdir(parents=True)
    (notes / "ab.md").write_text("---\nscope: interview\ntags: [A/B test]\n---\n# A/B tests\n")
    (config.kb / "notes" / "backend").mkdir()
    (config.kb / "notes" / "backend" / "queues.md").write_text(
        "---\nscope: interview\ntags: [Kafka]\n---\n# Queues\n"
    )
    seen: list[list[dict[str, str]]] = []

    def first(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material["skills"])
        return {
            "op": "append",
            # Not a skill of the Data Scientist pack: the mark stays, the skill goes.
            "marks": [{"phrase": 1, "mark": "question_to_me", "skill": "system-design"}],
            "tiles": [{"phrase": 1, "title": "Test length", "keys": ["how long"]}],
        }

    def second(material: dict[str, Any]) -> dict[str, Any]:
        seen.append(material["skills"])
        return {
            "op": "append",
            "marks": [{"phrase": 2, "mark": "question_to_me", "skill": "system-design"}],
        }

    script.keeper = [first, second]
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="Acme", profile="company", kind="interview")
        assert [t["title"] for t in (await rig.wait("brief"))["tiles"]] == ["A/B tests"]
        await rig.start(title="Acme", kind="interview")
        state = rig.last_state()
        assert (state["kind"], state["pack"]) == ("interview", "data-scientist")
        assert state["packs"] == {"backend": "Backend", "data-scientist": "Data Scientist"}
        await rig.say("Artur, how long should the A/B test run?")
        await until(lambda: "talk-1" in (rig.hub.meeting.tiles if rig.hub.meeting else {}))
        m = rig.hub.meeting
        assert m
        outline = [(s["id"], s["title"]) for s in m.outline.view()]

        await rig.send(rig.page, type="pack", pack="backend")
        assert rig.last_state()["pack"] == "backend"
        await rig.say("Artur, how would you design the event collector?", start=3)
        await until(lambda: len(seen) == 2)
        await until(lambda: len(m.marks) == 2)
        assert [s["name"] for s in seen[0]] == ["behaviour", "case", "coding", "estimate", "plain"]
        assert seen[1] == [{"name": "system-design", "when": "Design a service."}]
        assert [(k["phrase"], k.get("skill")) for k in m.marks] == [(1, None), (2, "system-design")]
        # The outline and the tiles from the talk stay; the notes are those of the new type.
        assert [(s["id"], s["title"]) for s in m.outline.view()] == outline
        assert {t["title"] for t in m.tiles.values()} == {"Queues", "Test length"}
        assert m.tiles["prep-backend-1"]["source"] == "notes/backend/queues.md"
        # Back to the first type and its notes; nothing changes for the type already in use.
        await rig.send(rig.page, type="pack", pack="data-scientist")
        await rig.send(rig.page, type="pack", pack="data-scientist")
        assert {t["title"] for t in m.tiles.values()} == {"A/B tests", "Test length"}
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")
    again = await replay(read_log(m.log.path), tmp_path / "again.jsonl", config, phrases_only=True)
    assert {t["title"] for t in again.tiles.values() if t["group"] == "prep"} == {"A/B tests"}


async def test_a_meeting_has_no_interview_type(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Mobile sync", pack="backend")
        await rig.send(rig.page, type="pack", pack="data-scientist")
        m = rig.hub.meeting
        assert m and (m.header["kind"], m.pack, m.skills) == ("meeting", "mobile-sync", [])
        await rig.send(rig.page, type="action", name="stop")
        await rig.wait("done")

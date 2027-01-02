"""What a call leaves in the knowledge base: brief, names, tags, voices and person files."""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

from conftest import Script, logged, say, until
from hub_rig import Rig, add_tile

from sufler import brief, writer
from sufler.config import (
    Config,
)
from sufler.meeting import Meeting


def stored(kb: Path, name: str, title: str, decisions: list[str], tasks: list[str]) -> None:
    folder = kb / "meetings" / name[:4] / name[5:7] / name
    folder.mkdir(parents=True)
    (folder / "meeting.md").write_text(f"# {title}\n\n- date: {name[:10]}\n- profile: company\n")
    lines = ["# Summary", "", "- Line one", "", "## Decisions", ""]
    lines += [f"- 12:00:01 **Anna**: {d}" for d in decisions] or ["None marked."]
    lines += ["", "## Tasks for me", ""] + [f"- 12:00:02 **Boris**: {t}" for t in tasks]
    (folder / "summary.md").write_text("\n".join(lines) + "\n")


async def test_brief_tiles_come_from_the_agenda_and_the_series(
    tmp_path: Path, config: Config, script: Script
) -> None:
    pack = config.kb / "packs" / "standup"
    pack.mkdir(parents=True)
    (pack / "agenda.md").write_text("# Agenda\n- Release\n  - date\n  - rollback\n- Budget\n")
    stored(config.kb, "2026-12-28-0900-standup", "Standup", ["Old decision"], ["Write the plan"])
    stored(config.kb, "2026-12-29-0900-standup", "Standup", ["Ship on Friday"], ["Write the plan"])
    stored(config.kb, "2026-12-29-1000-other", "Other", ["Not this series"], ["Not mine"])
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="Standup", profile="company")
        desk = await rig.wait("brief")
        tiles = [(t["group"], t["size"], t["title"], t["line"], t["points"]) for t in desk["tiles"]]
        assert tiles == [
            ("agenda", "card", "Release", "", ["date", "rollback"]),
            ("agenda", "card", "Budget", "", []),
            ("last", "sticker", "Ship on Friday", "Anna, 2026-12-29", []),
            ("tasks", "card", "Write the plan", "Boris, 2026-12-29", []),
        ]
        await rig.send(rig.page, type="brief", title="Standup", profile="private")
        assert [t["group"] for t in rig.messages[-1]["tiles"]] == ["agenda", "agenda"]

        # The tiles stay on screen during the call, for a page that opens late too.
        rig.messages.clear()
        await rig.start(title="Standup", agenda="Release\nBudget")
        await until(
            lambda: len([m for m in rig.messages if m["type"] == "tile"]) >= len(desk["tiles"])
        )
        added = [m for m in rig.messages if m["type"] == "tile"]
        assert [m["id"] for m in added] == [t["id"] for t in desk["tiles"]]
        late = await rig.client(f"http://127.0.0.1:{rig.port}", "page")
        seen: list[dict[str, Any]] = []
        async with asyncio.timeout(2):
            while len([m for m in seen if m["type"] == "tile"]) < len(added):
                seen.append(json.loads(await late.recv()))
        await late.close()


def test_a_tag_typed_in_the_title_goes_into_tags_of_meeting_md(meeting: Meeting) -> None:
    meeting.emit("meeting", date="2026-12-31", profile="company", title="Second round #Acme")
    text = writer.meeting_file(meeting)
    assert text.startswith("# Second round\n\n")
    assert "\n- tags: acme\n" in text


def test_a_second_round_finds_the_first_by_its_tag(tmp_path: Path) -> None:
    kb = tmp_path
    stored(kb, "2026-12-20-1000-first-interview", "First interview", ["Offer a test task"], [])
    stored(kb, "2026-12-21-1000-kickoff", "Kickoff", ["Start in January"], ["Send the CV"])
    stored(kb, "2026-12-22-1000-second-round", "Second round", ["Not this company"], [])
    stored(kb, "2026-12-23-1000-budget", "Budget", ["Only auto tags"], [])
    stored(kb, "2026-12-24-1000-round-table", "Round table", ["Only a shared word"], [])
    meetings = kb / "meetings" / "2026" / "12"
    tagged = {
        "2026-12-20-1000-first-interview": "- tags: acme\n",
        "2026-12-21-1000-kickoff": "- tags: Acme, beta\n",  # edited by hand later
        "2026-12-23-1000-budget": "- tags:\n- tags_auto: acme\n",
    }
    for name, line in tagged.items():
        path = meetings / name / "meeting.md"
        path.write_text(path.read_text() + line)
    tiles = brief.brief(kb, "Second round #acme", "company")
    # The newest call of the series gives "last time"; the same title without the tag does not
    # count, and neither does `tags_auto`.
    assert [(t["group"], t["title"]) for t in tiles] == [
        ("last", "Start in January"),
        ("tasks", "Send the CV"),
    ]
    assert brief.brief(kb, "Second round #acme", "private") == []
    # With no tag, only the same title counts, not a shared word.
    assert [t["title"] for t in brief.brief(kb, "Second round", "company")] == ["Not this company"]


async def test_a_call_you_did_not_name_is_named_from_its_talk(
    tmp_path: Path, config: Config, script: Script
) -> None:
    script.title = '"Release #plan for Friday."'
    async with Rig(tmp_path, config, script) as rig:
        await rig.send(rig.page, type="brief", title="", profile="company")
        assert (await rig.wait("brief"))["tiles"] == []  # no series before it has a name
        await rig.start(title="")
        assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d meeting", rig.last_state()["title"])
        await rig.say("We ship the release on Friday.", "v2", 1)
        done = await rig.stop()
        meeting_md = (Path(done["folder"]) / "meeting.md").read_text()
        # The model's quotes and a tag it made up are dropped: only you tag a call.
        assert meeting_md.startswith("# Release plan for Friday\n\n- date:")
        assert "\n- tags: \n" in meeting_md
    # A title you typed is never replaced.
    (tmp_path / "typed").mkdir()
    async with Rig(tmp_path / "typed", config, script) as rig:
        await rig.start(title="Standup")
        await rig.say("We ship the release on Friday.", "v2", 1)
        done = await rig.stop()
        assert (Path(done["folder"]) / "meeting.md").read_text().startswith("# Standup\n")
    assert [c for c in script.calls if c[1] == "title"] == [("local", "title")]
    # The first tile you clicked names it, and no model is asked.
    pack = config.kb / "packs" / "call"
    pack.mkdir(parents=True)
    (pack / "agenda.md").write_text("# Agenda\n- Hiring plan\n- Budget\n")
    (tmp_path / "picked").mkdir()
    async with Rig(tmp_path / "picked", config, script) as rig:
        await rig.start(title="")
        tiles = [m for m in rig.messages if m["type"] == "tile"]
        await rig.send(rig.page, type="focus", tile=tiles[0]["id"])
        await rig.send(rig.page, type="focus", tile=tiles[1]["id"])
        await rig.say("We ship the release on Friday.", "v2", 1)
        done = await rig.stop()
        assert (Path(done["folder"]) / "meeting.md").read_text().startswith("# Hiring plan\n")
    assert len([c for c in script.calls if c[1] == "title"]) == 1


def test_the_desk_holds_the_newest_notes_of_a_large_pack(tmp_path: Path) -> None:
    notes = tmp_path / "notes" / "standup"
    notes.mkdir(parents=True)
    for n in range(brief.DESK_NOTES + 2):
        path = notes / f"note-{n:02d}.md"
        path.write_text(f"---\nscope: company\n---\n# Note {n}\n\nText.\n")
        os.utime(path, (1_700_000_000 + n, 1_700_000_000 + n))
    tiles = brief.brief(tmp_path, "Standup", "company")
    titles = [t["title"] for t in tiles if t["group"] == "prep"]
    assert len(titles) == brief.DESK_NOTES
    assert "Note 0" not in titles and "Note 1" not in titles and "Note 31" in titles


async def test_voices_are_labelled_in_the_view_after_the_meeting(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Standup")
        await rig.say("We ship on Friday.", "v2", 1)
        await rig.say("Good.", "me", 3)
        done = await rig.stop()
        rows = [(p["name"], p["voice"], p["text"]) for s in done["sections"] for p in s["phrases"]]
        assert rows == [("Person 2", "v2", "We ship on Friday."), ("You", None, "Good.")]
        assert [s["title"] for s in done["sections"]] == ["Opening"]

        folder = Path(done["folder"])
        (folder / "meeting.md").write_text("# Standup\n\nedited by you\n")
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        await until(
            lambda: "**Boris**: We ship on Friday." in (folder / "transcript.md").read_text()
        )
        await until(lambda: {"type": "label", "voice": "v2", "name": "Boris"} in rig.speech.texts)
        assert "**Boris**: We ship on Friday." in (folder / "transcript.md").read_text()
        assert (folder / "meeting.md").read_text() == "# Standup\n\nedited by you\n"  # kb-02
        assert "Line one" in (folder / "summary.md").read_text()
        assert rig.messages[-1] == {"type": "voice", "voice": "v2", "name": "Boris"}
        voices = logged(folder / "events.jsonl", "voice")
        assert [(v["voice"], v["name"]) for v in voices] == [("v2", "Boris")]
        assert rig.hub.done and rig.hub.done["sections"][0]["phrases"][0]["name"] == "Boris"


async def test_sto_decisions_and_tasks_keep_who_when_and_their_transcript_line(
    config: Config, meeting: Meeting, script: Script
) -> None:
    script.keeper = [
        {"op": "append"},
        {"op": "append", "marks": [{"phrase": 2, "mark": "question_to_me"}]},
        {"op": "append", "marks": [{"phrase": 3, "mark": "decision"}]},
        {"op": "append", "marks": [{"phrase": 4, "mark": "task_for_me"}]},
    ]
    await say(meeting, 1, "Hello all")
    await say(meeting, 4, "Artur, is the rollback ready?", "Boris")
    await say(meeting, 8, "We ship on Friday.")
    await say(meeting, 12, "Artur, write the release note.", "Boris")
    await meeting.finish()
    folder = config.kb / "meetings" / "2026" / "12" / "2026-12-30-1200-sync"
    files = await writer.write(meeting, folder, meeting.gate)

    lines = files["transcript.md"].splitlines()
    assert lines[4] == "- 12:00:08 **Anna**: We ship on Friday."
    summary = files["summary.md"]
    assert "- 12:00:08 **Anna**: We ship on Friday. ([line 5](transcript.md#L5))" in summary
    assert (
        "- 12:00:12 **Boris**: Artur, write the release note. ([line 6](transcript.md#L6))"
        in summary
    )
    assert "## Questions to me" in summary and "([line 4](transcript.md#L4))" in summary
    # The brief reads the text without the link.
    tiles = brief.brief(config.kb, "Sync", "company")
    assert [(t["title"], t["line"]) for t in tiles] == [
        ("We ship on Friday.", "Anna, 2026-12-30"),
        ("Artur, write the release note.", "Boris, 2026-12-30"),
    ]


async def test_sto_a_person_file_lists_what_they_asked_and_decided_and_keeps_your_lines(
    tmp_path: Path, config: Config, script: Script
) -> None:
    people = config.kb / "people"
    people.mkdir(parents=True)
    (people / "anna.md").write_text("# Anna\n\nLeads the mobile team. Written by hand.\n")
    async with Rig(tmp_path, config, script) as rig:
        script.keeper = [
            lambda m: {
                "op": "append",
                "marks": [{"phrase": p["id"], "mark": "decision"} for p in m["phrases"]][:1],
            }
        ]
        await rig.start(title="Standup")
        await rig.say("We ship on Friday.", "v2", 1)
        done = await rig.stop()
        assert not (people / "boris.md").exists()
        await rig.send(rig.page, type="label_voice", voice="v2", name="Boris")
        await until(lambda: (people / "boris.md").exists())
        folder = Path(done["folder"]).relative_to(config.kb).as_posix()

    boris = (people / "boris.md").read_text()
    # Made after a company call, the file is in the company scope; with none it would be private.
    head = "---\nscope: company\n---\n# Boris\n\n"
    assert boris.startswith(head + writer.GENERATED + "\n## From meetings\n")
    assert f"### [Standup, {folder.split('/')[-1][:10]}](../{folder}/summary.md)" in boris
    assert "- decided: We ship on Friday. ([" in boris
    assert f"](../{folder}/transcript.md#L3))" in boris
    # A hand-written file with nothing from the meetings is left as it is.
    assert (people / "anna.md").read_text() == "# Anna\n\nLeads the mobile team. Written by hand.\n"

    # Your lines around the generated part stay; only the part between the markers is rewritten.
    (people / "boris.md").write_text("Met at the offsite.\n\n" + boris + "\nPrefers mail.\n")
    writer.people(config.kb, [], "company")
    again = (people / "boris.md").read_text()
    assert again == "Met at the offsite.\n\n" + boris + "\nPrefers mail.\n"
    stored(config.kb, "2026-12-31-0900-review", "Review", ["Ship on Monday"], ["Check the flag"])
    (people / "anna.md").write_text("# Anna\n\nWritten by hand.\n")
    writer.people(config.kb, [], "company")
    anna = (people / "anna.md").read_text()
    assert anna.startswith("# Anna\n\nWritten by hand.\n\n<!--")
    assert "- decided: Ship on Monday (12:00:01)" in anna
    boris_now = (people / "boris.md").read_text()
    assert boris_now.startswith("Met at the offsite.\n\n" + head)
    assert boris_now.endswith(f"{writer.GENERATED_END}\n\nPrefers mail.\n")
    assert "- asked: Check the flag (12:00:02)" in boris_now


def test_a_person_file_of_a_scope_takes_only_meetings_of_that_profile(tmp_path: Path) -> None:
    stored(tmp_path, "2026-12-30-1000-standup", "Standup", ["Ship on Friday"], [])
    stored(tmp_path, "2026-12-31-1000-round", "Round", ["Hire in March"], [])
    round_md = tmp_path / "meetings/2026/12/2026-12-31-1000-round/meeting.md"
    round_md.write_text(round_md.read_text().replace("profile: company", "profile: interview"))
    writer.people(tmp_path, ["Anna"], "company")
    anna = (tmp_path / "people/anna.md").read_text()
    assert anna.startswith("---\nscope: company\n---\n# Anna\n")
    assert "Ship on Friday" in anna and "Hire in March" not in anna
    # A file you wrote with no scope is private, which only local models see: it takes them all.
    (tmp_path / "people/anna.md").write_text("# Anna\n\nMine.\n")
    writer.people(tmp_path, [], "company")
    anna = (tmp_path / "people/anna.md").read_text()
    assert "Ship on Friday" in anna and "Hire in March" in anna


async def test_after_the_call_tiles_and_tabs_are_marked_used_or_not_useful(
    tmp_path: Path, config: Config, script: Script
) -> None:
    async with Rig(tmp_path, config, script) as rig:
        await rig.start(title="Sync")
        m = rig.hub.meeting
        assert m
        for tile_id in ("clicked", "dismissed", "open", "small", "grown"):
            small = tile_id in ("small", "grown")
            add_tile(m, tile_id, [tile_id], size="sticker" if small else "card")
        m.emit("coding", op="tab", tab="code-1", title="Two sum", source="extension", text="x")
        m.pin("clicked")
        m.dismiss("dismissed")
        # The click that makes a sticker a card is logged before the card size.
        m.focus("grown")
        done = await rig.stop()
        assert [(r["id"], r["kind"], r["mark"]) for r in done["ratings"]] == [
            ("clicked", "tile", "used"),
            ("dismissed", "tile", "not useful"),
            ("open", "tile", None),
            ("code-1", "tab", None),
            ("grown", "tile", "used"),
        ]
        await rig.send(rig.page, type="rate", id="open", mark="not useful")
        await rig.send(rig.page, type="rate", id="clicked", mark="nonsense")
        assert (await rig.wait("rated")) == {"type": "rated", "id": "open", "mark": "not useful"}
        assert [e["id"] for e in logged(Path(done["folder"], "events.jsonl"), "rate")] == ["open"]
        # A page that opens later sees your marks.
        late = await rig.client(f"http://127.0.0.1:{rig.port}", "page")
        async with asyncio.timeout(2):
            while (view := json.loads(await late.recv()))["type"] != "done":
                pass
        await late.close()
        assert {r["id"]: r["mark"] for r in view["ratings"]}["open"] == "not useful"

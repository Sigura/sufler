from __future__ import annotations

from dataclasses import replace

from conftest import LOCAL, OUTSIDE, Script, batched, say

from sufler import keeper
from sufler.config import Profile, ProviderConfig
from sufler.events import Event, read_log
from sufler.meeting import Meeting
from sufler.provider import Gate


def titles(m: Meeting) -> list[str]:
    return [s["title"] for s in m.outline.view()]


async def talk(m: Meeting, start: float, count: int, text: str = "More on this") -> None:
    for i in range(count):
        await say(m, start + i * 4, f"{text} {i}")


async def test_sec_03_one_topic_opens_no_section(meeting: Meeting, script: Script) -> None:
    await talk(meeting, 0, 20)
    assert titles(meeting) == ["Opening"]


async def test_a_phrase_that_arrives_out_of_order_is_no_silence_and_no_search_time(
    meeting: Meeting, script: Script
) -> None:
    await say(meeting, 10, "We ship on Friday")
    await say(meeting, 9, "Yes, Friday", name="You")
    flags = [e for e in read_log(meeting.log.path) if e["type"] == "flag"]
    assert flags == []
    meeting._last_search = "12:00:10.0"
    assert not meeting._search_due("12:00:09.0")
    assert meeting._search_due("01:00:00.0")  # resumed 13 hours later


async def test_new_section_starts_at_the_flagged_phrase(meeting: Meeting, script: Script) -> None:
    await talk(meeting, 0, 3)
    script.keeper = [{"op": "new", "title": "Rollback plan for the Friday release now"}]
    cue = await say(meeting, 12, "Let's move on to the rollback")
    assert titles(meeting) == ["Opening", "Rollback plan for the Friday release"]  # 6 words
    assert meeting.outline.current.phrases == [cue]


async def test_sec_02_back_returns_without_a_duplicate(meeting: Meeting, script: Script) -> None:
    await talk(meeting, 0, 3)
    script.keeper = [{"op": "new", "title": "Budget"}]
    await talk(meeting, 12, 3, "Budget talk")
    script.keeper = [{"op": "back", "id": 1}]
    back = await say(meeting, 24, "About the opening again")
    assert titles(meeting) == ["Opening", "Budget"]
    assert meeting.outline.open == 1
    assert back in meeting.outline.sections[1].phrases


async def test_closed_sections_are_frozen(meeting: Meeting, script: Script) -> None:
    await talk(meeting, 0, 3)
    script.keeper = [{"op": "new", "title": "Budget"}]
    await talk(meeting, 12, 3)
    before = list(meeting.outline.sections[1].phrases)
    # The model names a phrase of the closed section as the start: only new phrases may move.
    script.keeper = [{"op": "new", "title": "Hiring", "from": 1}]
    await say(meeting, 24, "Now hiring")
    assert meeting.outline.sections[1].phrases == before


async def test_short_section_is_merged_into_the_one_before(
    meeting: Meeting, script: Script
) -> None:
    await talk(meeting, 0, 3)
    script.keeper = [{"op": "new", "title": "Blip"}]
    blip = await say(meeting, 12, "One stray phrase")
    script.keeper = [{"op": "new", "title": "Budget"}]
    await say(meeting, 16, "Budget now")
    assert titles(meeting) == ["Opening", "Budget"]
    assert blip in meeting.outline.sections[1].phrases


async def test_at_most_three_levels(meeting: Meeting, script: Script) -> None:
    for depth in range(4):
        script.keeper = [{"op": "append"}] * 2
        await talk(meeting, depth * 20, 2)
        script.keeper = [{"op": "sub", "title": f"Deeper {depth}"}]
        await say(meeting, depth * 20 + 10, "Deeper still")
    assert max(s["level"] for s in meeting.outline.view()) == 3


async def test_sec_04_new_section_action_wins(meeting: Meeting, script: Script) -> None:
    await talk(meeting, 0, 3)
    meeting.action("new_section")
    forced = meeting.outline.open
    script.keeper = [{"op": "back", "id": 1}]
    first = await say(meeting, 12, "After the button")
    assert meeting.outline.open == forced
    assert meeting.outline.current.phrases == [first]
    # The model's next section reply names the forced section; it opens no other one.
    script.keeper = [{"op": "new", "title": "Deploy window"}, {"op": "back", "id": 1}]
    await say(meeting, 16, "The deploy window")
    await say(meeting, 20, "Still the window")
    assert titles(meeting) == ["Opening", "Deploy window"]
    assert meeting.outline.open == forced


async def test_sec_06_undo_merges_and_holds_the_boundary(meeting: Meeting, script: Script) -> None:
    await talk(meeting, 0, 3)
    script.keeper = [{"op": "new", "title": "Wrong"}]
    await talk(meeting, 12, 2, "Same topic really")
    assert titles(meeting) == ["Opening", "Wrong"]
    meeting.action("undo_section")
    assert titles(meeting) == ["Opening"]
    assert meeting.outline.sections[1].phrases == [1, 2, 3, 4, 5]
    script.keeper = [{"op": "new", "title": "Wrong"}] * 5
    await talk(meeting, 20, 5)
    assert titles(meeting) == ["Opening"]
    script.keeper = [{"op": "new", "title": "Later"}]
    await say(meeting, 44, "A real new topic")
    assert titles(meeting) == ["Opening", "Later"]


async def test_sec_05_agenda_titles_and_untouched_items(meeting: Meeting, script: Script) -> None:
    for index, title in enumerate(["Release", "Budget", "Hiring"], 1):
        meeting.emit("outline", op="agenda", id=index, title=title)
    script.keeper = [{"op": "back", "id": 1}]
    await talk(meeting, 0, 3, "Release talk")
    script.keeper = [{"op": "back", "id": 3}]
    await talk(meeting, 12, 3, "Hiring talk")
    view = {s["title"]: s for s in meeting.outline.view()}
    assert list(view) == ["Release", "Budget", "Hiring"]  # "Opening" held one phrase: merged
    assert view["Budget"]["grey"] and not view["Release"]["grey"] and not view["Hiring"]["grey"]


async def test_sec_07_compact_form_is_exact_and_written_once(
    meeting: Meeting, script: Script
) -> None:
    await say(meeting, 0, "The budget is 41,500 euro")
    await say(meeting, 4, "We need 3 engineers by 12 March")
    script.keeper = [{"op": "new", "title": "Hiring"}]
    await talk(meeting, 8, 2, "Hiring talk")
    await meeting.finish()
    compacts = [e for e in read_log(meeting.log.path) if e["type"] == "compact"]
    first = [c for c in compacts if c["section"] == 1]
    assert len(first) == 1
    assert len(first[0]["lines"]) == 2
    assert [f["text"] for f in first[0]["facts"]] == [
        "The budget is 41,500 euro",
        "We need 3 engineers by 12 March",
    ]


def test_sec_07_part_of_a_number_or_a_rounded_one_is_dropped() -> None:
    phrases: dict[int, Event] = {1: {"id": 1, "text": "The budget is 41,500 euro"}}
    reply = {
        "lines": ["Budget of about 40,000 euro", "Budget is 41,500 euro"],
        "facts": [
            {"phrase": 1, "text": "41"},
            {"phrase": 1, "text": "500 euro"},
            {"phrase": 1, "text": "41,500 euro"},
        ],
    }
    lines, facts = keeper.compact(reply, phrases)
    assert lines == ["Budget is 41,500 euro"]
    assert facts == [{"phrase": 1, "text": "41,500 euro"}]


async def test_marks_to_me_never_sit_on_my_own_phrases(meeting: Meeting, script: Script) -> None:
    script.keeper = [
        lambda m: {
            "op": "append",
            "marks": [{"phrase": m["phrases"][-1]["id"], "mark": "question_to_me"}],
        }
    ] * 2 + [{"op": "append", "marks": [{"phrase": 2, "mark": "nonsense"}]}]
    asked = await say(meeting, 0, "Artur, what is the plan?")
    await say(meeting, 4, "What do you think, Anna?", name="You")
    await say(meeting, 8, "Fine")
    assert [(m["phrase"], m["mark"]) for m in meeting.marks] == [(asked, "question_to_me")]


async def test_sec_01_a_change_of_topic_raises_a_shift_flag(
    meeting: Meeting, script: Script
) -> None:
    embedder = replace(LOCAL, embed_model="e")
    profile = Profile("company", (OUTSIDE, embedder), True)
    asked: list[str] = []

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        asked.append(provider.name)
        return ([1.0, 0.1] if "budget" in text else [0.1, 1.0]), 1

    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), script, embed)
    for i in range(6):
        await say(meeting, i * 4, f"The budget, part {i}")
    await say(meeting, 24, "Now hiring: two engineers")
    flags = [e for e in read_log(meeting.log.path) if e["type"] == "flag"]
    assert [(f["phrase"], f["reason"]) for f in flags] == [(7, "shift")]
    assert set(asked) == {"local"}  # only a provider with an embedding model is asked
    embeds = [e for e in read_log(meeting.log.path) if e.get("stage") == "embed"]
    assert len(embeds) == 7


def test_shift_needs_a_full_window_of_the_same_model() -> None:
    same = [[1.0, 0.0]] * 5
    assert keeper.shift(same, [0.0, 1.0])
    assert not keeper.shift(same, [1.0, 0.2])
    assert not keeper.shift(same[:4], [0.0, 1.0])
    assert not keeper.shift(same, [0.0, 1.0, 0.0])

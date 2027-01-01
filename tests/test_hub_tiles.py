"""Tile sizes, gathering, dismissing, words beside tiles and matching by meaning."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from conftest import LOCAL, Script, batched, say, stamp
from hub_rig import add_tile, sizes

from sufler import board, brief, gathered
from sufler import config as config_module
from sufler.config import (
    Config,
    ConfigError,
    Profile,
    ProviderConfig,
)
from sufler.events import read_log
from sufler.kb import index
from sufler.meeting import Meeting
from sufler.provider import Gate
from sufler.replay import replay


async def test_pack_08_your_own_key_word_gives_a_sticker_at_most(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"])
    for i in range(3):
        await say(meeting, i * 3, "So the p-value is small here?", name="You")
    assert sizes(meeting) == {"p": "sticker"}


async def test_a_number_key_word_is_not_a_part_of_a_longer_number(meeting: Meeting) -> None:
    add_tile(meeting, "n", ["41"])
    await say(meeting, 1, "The budget is 41,500 this year.")
    people = await say(meeting, 3, "And 41 people signed up.")
    signals = [e["phrase"] for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [people]


async def test_pack_09_the_last_question_makes_its_tile_large_until_the_next_one(
    meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "p", ["p-value", "п-значение"])
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "We ran an A/B test last week.")
    assert sizes(meeting) == {"p": "word", "ab": "sticker"}
    await say(meeting, 3, "And what does the П-значение tell us?")
    assert sizes(meeting) == {"p": "large", "ab": "sticker"}
    signals = [(e["tile"], e["why"]) for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [("ab", "others"), ("p", "question")]
    # A question with no key word leaves it; the next one with a key word takes its place.
    await say(meeting, 5, "Anything else?")
    assert sizes(meeting) == {"p": "large", "ab": "sticker"}
    await say(meeting, 7, "How long did the A/B test run?")
    assert sizes(meeting) == {"p": "card", "ab": "large"}
    # A section that closes takes the subject of its last question with it.
    script.keeper = [{"op": "new", "title": "Hiring", "from": 5}]
    await say(meeting, 20, "Let's move on to hiring.")
    assert sizes(meeting) == {"p": "card", "ab": "card"}


async def test_a_question_to_you_makes_its_tile_large(meeting: Meeting, script: Script) -> None:
    add_tile(meeting, "p", ["p-value"])
    script.keeper = [{"op": "append", "marks": [{"phrase": 1, "mark": "question_to_me"}]}]
    await say(meeting, 1, "Artur, what is a p-value?")
    assert sizes(meeting) == {"p": "large"}


async def test_win_10_limits_shrink_the_oldest_card_and_large_tile(meeting: Meeting) -> None:
    for n in range(7):
        add_tile(meeting, f"t{n}", [f"topic{n}"])
    for n in range(7):
        await say(meeting, n, f"What about topic{n}?")
    # Each question's tile is large until the next question makes it a card.
    expected = {"t0": "sticker"} | {f"t{n}": "card" for n in range(1, 6)} | {"t6": "large"}
    assert sizes(meeting) == expected
    for n in range(3):
        add_tile(meeting, f"L{n}", [f"big{n}"], size="card")
        meeting._grow(None, f"L{n}", 3)
    large = [i for i, size in sizes(meeting).items() if size == "large"]
    assert large == ["L1", "L2"]
    assert list(sizes(meeting).values()).count("card") == 5


async def test_a_tile_with_no_signal_for_2_minutes_shrinks_one_size(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"], size="card")
    await say(meeting, 119, "Something else.")
    assert sizes(meeting) == {"p": "card"}
    await say(meeting, 121, "Still something else.")
    assert sizes(meeting) == {"p": "sticker"}
    await say(meeting, 125, "Back to the p-value.")
    await say(meeting, 124, "Earlier words, said late by the other stream.")
    assert sizes(meeting) == {"p": "sticker"}


def test_notes_of_the_pack_are_tiles_with_their_key_words(tmp_path: Path) -> None:
    notes = tmp_path / "notes" / "interview"
    notes.mkdir(parents=True)
    (notes / "ab-test.md").write_text(
        "---\nscope: company\ntags: [ab-test, p-value]\naliases: [A/B test, сплит-тест]\n---\n"
        "# A/B tests\n\nSplit the users at random.\n"
    )
    tile = brief.brief(tmp_path, "Interview", "company")[0]
    assert tile["title"] == "A/B tests" and tile["line"] == "Split the users at random."
    assert tile["keys"] == ["ab-test", "p-value", "A/B test", "сплит-тест"]
    assert (tile["group"], tile["size"], tile["source"]) == (
        "prep",
        "sticker",
        "notes/interview/ab-test.md",
    )


async def test_a_replay_of_the_phrases_gives_the_same_tile_sizes(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"])
    await say(meeting, 1, "What is a p-value?")
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting) == {"p": "large"}


async def test_win_02_a_click_gathers_the_tile_with_its_related_ones(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"])
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "n", ["sample size"])
    add_tile(meeting, "far", ["budget"])
    await say(meeting, 1, "The sample size and the p-value go together.")
    meeting.focus("p", "12:00:02.0")
    focus = [e for e in read_log(meeting.log.path) if e["type"] == "focus"][-1]
    assert (focus["tile"], focus["related"]) == ("p", ["ab", "n"])
    assert sizes(meeting) == {"p": "card", "ab": "card", "n": "card", "far": "word"}

    # The gathered tile neither fades nor gives way to newer cards.
    for n in range(6):
        add_tile(meeting, f"t{n}", [f"topic{n}"])
        await say(meeting, 3 + n, f"What about topic{n}?")
    await say(meeting, 200, "Much later.")
    assert meeting.focused == "p" and sizes(meeting)["p"] == "card"
    meeting.focus(None, "12:03:30.0")
    assert meeting.focused is None


async def test_a_stronger_model_orders_the_gathered_tiles_and_sizes_never_wait(
    meeting: Meeting, script: Script
) -> None:
    add_tile(meeting, "p", ["p-value"])
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "n", ["sample size", "p-value"])
    script.order, script.order_s = ["n", "made-up", "ab"], 0.0
    meeting.focus("p", stamp(1))
    assert sizes(meeting) == {"p": "card", "ab": "card", "n": "card"}
    assert meeting.gathered.ordering
    await meeting.gathered.ordering
    orders = [e for e in read_log(meeting.log.path) if e["type"] == "order"]
    assert [(e["tile"], e["related"]) for e in orders] == [("p", ["n", "ab"])]
    # Past the wait the frame keeps the first order: the late reply is logged and not used.
    script.order_s = gathered.ORDER_WAIT_S + 0.3
    meeting.focus("ab", stamp(2))
    await meeting.gathered.ordering
    late = [e for e in read_log(meeting.log.path) if e["type"] == "order"][-1]
    assert (late["tile"], late["related"], late["late"]) == ("ab", None, True)


async def test_win_16_a_double_click_divides_a_tile_into_its_points(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    meeting.emit(
        "tile",
        t="12:00:00.0",
        op="add",
        id="release",
        group="agenda",
        title="Release",
        line="",
        points=["date", "rollback", "flag"],
        keys=["Release"],
        size="card",
        source="packs/standup/agenda.md",
    )
    meeting.focus("release", "12:00:01.0")
    meeting.divide("release", "12:00:02.0")
    parts = {i: (t["group"], t["title"], t["keys"], t["size"]) for i, t in meeting.tiles.items()}
    assert parts == {
        "release.1": ("agenda", "date", ["date"], "card"),
        "release.2": ("agenda", "rollback", ["rollback"], "card"),
        "release.3": ("agenda", "flag", ["flag"], "card"),
    }
    assert meeting.focused is None
    meeting.focus("release.2", "12:00:03.0")  # a part can be gathered
    await say(meeting, 4, "Is the rollback ready?")
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting) and again.focused == "release.2"


async def test_win_10_a_pinned_card_keeps_its_size_and_the_oldest_unpinned_shrinks(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    for n in range(7):
        add_tile(meeting, f"t{n}", [f"topic{n}"])
    for n in range(6):
        await say(meeting, n, f"What about topic{n}?")
    meeting.pin("t0", "12:00:06.0")
    await say(meeting, 7, "What about topic6?")
    expected = {"t1": "sticker", "t6": "large"} | {f"t{n}": "card" for n in (0, 2, 3, 4, 5)}
    assert sizes(meeting) == expected
    # A pinned tile neither fades nor grows.
    await say(meeting, 200, "Much later.")
    assert sizes(meeting)["t0"] == "card"
    meeting.pin("t0", "12:03:21.0")
    await say(meeting, 330, "Even later.")
    assert sizes(meeting)["t0"] == "sticker"
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


async def test_dismiss_removes_the_tile_and_counts_it_as_not_useful(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"])
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "What is a p-value?")
    meeting.focus("p", "12:00:02.0")
    meeting.dismiss("p", "12:00:03.0")
    assert sizes(meeting) == {"ab": "word"} and meeting.focused is None
    dismissed = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"]
    assert [(e["tile"], e["useful"]) for e in dismissed] == [("p", False)]
    await say(meeting, 4, "The p-value again?")
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


async def test_a_dismissed_subject_does_not_come_back_from_the_keeper(
    meeting: Meeting, script: Script
) -> None:
    script.keeper = [
        {"op": "append", "tiles": [{"phrase": 1, "title": "Sample size", "keys": ["sample size"]}]},
        {
            "op": "append",
            "tiles": [
                {"phrase": 2, "title": "Picking the sample size", "keys": ["sample size"]},
                {"phrase": 2, "title": "Seasonality", "keys": ["seasonality"]},
            ],
        },
    ]
    await say(meeting, 1, "What sample size do we need?")
    meeting.dismiss("talk-1", stamp(2))
    await say(meeting, 5, "The sample size depends on seasonality.")
    assert [t["title"] for t in meeting.tiles.values()] == ["Seasonality"]


def penalties(meeting: Meeting) -> list[tuple[str, bool]]:
    return [
        (e["tile"], bool(e.get("penalty")))
        for e in read_log(meeting.log.path)
        if e["type"] == "signal" and e["phrase"] is not None
    ]


async def test_a_dismiss_makes_its_siblings_need_one_more_signal(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"], source="notes/stats.md")
    add_tile(meeting, "ab", ["A/B test", "p-value"])  # a shared key word
    add_tile(meeting, "var", ["variance"], source="notes/stats.md")  # the same document
    add_tile(meeting, "far", ["holiday"])
    meeting.dismiss("p", stamp(1))
    dismiss = next(e for e in read_log(meeting.log.path) if e["type"] == "dismiss")
    assert dismiss["siblings"] == ["ab", "var"] and "mute" not in dismiss
    await say(meeting, 2, "We ran an A/B test on the variance and the holiday.")
    assert sizes(meeting) == {"ab": "word", "var": "word", "far": "sticker"}
    await say(meeting, 4, "The A/B test and the variance again.")
    assert sizes(meeting) == {"ab": "sticker", "var": "sticker", "far": "sticker"}
    assert penalties(meeting) == [
        ("ab", True),
        ("var", True),
        ("far", False),
        ("ab", False),
        ("var", False),
    ]
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


def close_by_meaning(meeting: Meeting) -> None:
    """A stand-in embedding model: rollout and canary texts are close, and not the same."""

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        lower = text.lower()
        if "rollout" in lower:
            return [1.0, 0.1], 1
        return ([1.0, 0.6] if "canary" in lower else [0.0, 1.0]), 1

    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    assert meeting.gate
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)


async def test_a_dismiss_spreads_to_tiles_close_in_meaning(meeting: Meeting) -> None:
    close_by_meaning(meeting)
    add_tile(meeting, "rollout", ["rollout"])
    add_tile(meeting, "canary", ["canary"])
    add_tile(meeting, "budget", ["budget"])
    await say(meeting, 1, "Something to start with.")
    meeting.dismiss("rollout", stamp(2))
    dismiss = next(e for e in read_log(meeting.log.path) if e["type"] == "dismiss")
    assert dismiss["siblings"] == ["canary"]


async def test_the_second_dismiss_in_a_group_mutes_it(meeting: Meeting, script: Script) -> None:
    add_tile(meeting, "a", ["release"], size="sticker")
    add_tile(meeting, "b", ["release", "date"], size="sticker")
    add_tile(meeting, "c", ["release", "rollback"], size="sticker")
    add_tile(meeting, "d", ["date"], size="sticker")
    add_tile(meeting, "far", ["budget"], size="sticker")
    meeting.dismiss("a", stamp(1))
    assert sizes(meeting) == {"b": "sticker", "c": "sticker", "d": "sticker", "far": "sticker"}
    meeting.dismiss("b", stamp(2))
    mute = [e.get("mute") for e in read_log(meeting.log.path) if e["type"] == "dismiss"]
    assert mute == [None, ["a", "b"]]
    # The group of both dismissed tiles shrinks to words and no longer grows from the talk.
    assert sizes(meeting) == {"c": "word", "d": "word", "far": "sticker"}
    await say(meeting, 10, "The release date and the rollback.")
    await say(meeting, 20, "Again the release date and the rollback.")
    assert sizes(meeting) == {"c": "word", "d": "word", "far": "sticker"}
    # A click on a word brings its tile back; a muted sibling does not gather with it.
    meeting.focus("d", stamp(21))
    focus = [e for e in read_log(meeting.log.path) if e["type"] == "focus"][-1]
    assert (focus["tile"], focus["related"]) == ("d", [])
    assert sizes(meeting)["d"] == "card" and sizes(meeting)["c"] == "word"
    meeting.focus(None, stamp(22))
    # A question to you that names a muted subject brings that tile back.
    script.keeper = [{"op": "append", "marks": [{"phrase": 3, "mark": "question_to_me"}]}]
    await say(meeting, 30, "Artur, is the rollback ready?")
    assert sizes(meeting)["c"] == "large"


PYTHON_DESK = {
    "decorators": ["python", "decorators"],
    "generators": ["python", "generators"],
    "gil": ["python", "threads"],
    "asyncio": ["python", "asyncio"],
    "pandas": ["python", "pandas"],
    "numpy": ["python", "numpy"],
    "typing": ["python", "typing"],
    "packaging": ["python", "pip"],
    "sql": ["sql", "postgres"],
    "docker": ["docker", "deploy"],
    "threads": ["threads", "concurrency"],
    "ab": ["statistics", "a/b test"],
}


async def test_a_broad_key_word_makes_no_siblings_and_two_dismisses_mute_nothing(
    meeting: Meeting,
) -> None:
    # Before this rule, `python` on 8 tiles made 7 siblings and the second dismiss muted 6 of
    # the 10 tiles left.
    for tile_id, keys in PYTHON_DESK.items():
        add_tile(meeting, tile_id, keys, size="sticker")
    meeting.dismiss("decorators", stamp(1))
    meeting.dismiss("generators", stamp(2))
    first, second = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"]
    assert first["siblings"] == [] and "mute" not in second
    assert set(sizes(meeting).values()) == {"sticker"}
    # A key word on two tiles still names a subject: the dismiss spreads through it.
    meeting.dismiss("gil", stamp(3))
    third = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"][-1]
    assert third["siblings"] == ["threads"]


async def test_broad_key_in_settings_json_says_when_a_key_word_is_broad(
    meeting: Meeting,
) -> None:
    meeting.config.kb.mkdir(parents=True, exist_ok=True)
    (meeting.config.kb / "settings.json").write_text('{"broad_key": 1}')
    settings = config_module.load_settings(meeting.config.kb)
    meeting.config = replace(meeting.config, settings=settings)
    for tile_id, keys in PYTHON_DESK.items():
        add_tile(meeting, tile_id, keys, size="sticker")
    # `threads` on two tiles is broad now: the dismiss of one does not spread to the other.
    meeting.dismiss("gil", stamp(1))
    dismissed = [e for e in read_log(meeting.log.path) if e["type"] == "dismiss"][-1]
    assert dismissed["siblings"] == []
    (meeting.config.kb / "settings.json").write_text('{"broad_key": 1.5}')
    with pytest.raises(ConfigError, match="'broad_key' must be a int"):
        config_module.load_settings(meeting.config.kb)


async def test_pin_or_gather_clears_the_penalty_of_a_sibling(meeting: Meeting) -> None:
    add_tile(meeting, "p", ["p-value"], source="notes/stats.md")
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "n", ["sample size"], source="notes/stats.md")
    add_tile(meeting, "var", ["variance"], source="notes/stats.md")
    meeting.dismiss("p", stamp(1))
    meeting.pin("ab", stamp(2))
    meeting.pin("ab", stamp(3))
    meeting.focus("n", stamp(4))
    meeting.focus(None, stamp(5))
    await say(meeting, 6, "The p-value, the sample size and the variance.")
    # `var`, a sibling neither pinned nor gathered, still pays its penalty.
    assert penalties(meeting) == [("ab", False), ("n", False), ("var", True)]
    assert sizes(meeting) == {"ab": "sticker", "n": "card", "var": "word"}


async def test_one_undo_brings_back_the_last_dismissed_tile(
    tmp_path: Path, config: Config, meeting: Meeting
) -> None:
    add_tile(meeting, "p", ["p-value"], size="card")
    add_tile(meeting, "ab", ["A/B test", "p-value"])
    add_tile(meeting, "far", ["budget"])
    meeting.dismiss("far", stamp(1))
    meeting.dismiss("p", stamp(2))
    meeting.action("undo_dismiss", stamp(3))
    meeting.action("undo_dismiss", stamp(4))  # one undo only: `far` stays away
    assert sizes(meeting) == {"ab": "word", "p": "card"}
    await say(meeting, 5, "We ran an A/B test.")
    assert penalties(meeting) == [("ab", False)]
    assert sizes(meeting)["ab"] == "sticker"
    await meeting.finish()
    again = await replay(
        read_log(meeting.log.path), tmp_path / "again.jsonl", config, phrases_only=True
    )
    assert sizes(again) == sizes(meeting)


async def test_a_tile_from_the_talk_that_says_the_same_as_a_note_merges_into_it(
    meeting: Meeting, script: Script
) -> None:
    close_by_meaning(meeting)
    add_tile(meeting, "rollout", ["rollout"])
    talk = {"phrase": 1, "title": "Rollout plan", "keys": ["plan"], "size": "card"}
    script.keeper = [{"op": "append", "tiles": [talk]}, {"op": "append", "tiles": [talk]}]
    await say(meeting, 1, "What is the plan?")
    assert set(sizes(meeting)) == {"rollout", "talk-1"}
    await say(meeting, 5, "And the plan after that?")
    removed = [e for e in read_log(meeting.log.path) if e["type"] == "tile" and e["op"] == "remove"]
    assert [(e["id"], e["why"], e["into"]) for e in removed] == [("talk-1", "duplicate", "rollout")]
    # The note stays, at the size of the tile merged into it, and the subject does not come back.
    assert set(sizes(meeting)) == {"rollout"}
    assert sizes(meeting)["rollout"] in ("card", "large")


async def test_win_15_words_sit_beside_the_tile_closest_to_them(meeting: Meeting) -> None:
    add_tile(meeting, "host", ["release"], size="sticker")
    add_tile(meeting, "card", ["budget"], size="card")
    for n in range(4):
        add_tile(meeting, f"w{n}", ["release"])
    add_tile(meeting, "alone", ["holiday"])
    # A sticker takes 2 words, the closest next to it on either side; a word with no close
    # tile, and words over the count, are not placed.
    assert board.near_words(meeting.tiles, meeting.matched) == {
        "host": {"above": ["w0"], "below": ["w1"]}
    }
    meeting._resize(None, "host", 2, "signal")
    assert board.near_words(meeting.tiles, meeting.matched) == {
        "host": {"above": ["w2", "w0"], "below": ["w1", "w3"]}
    }


async def test_win_15_a_word_that_faded_sits_by_the_tile_it_was_said_with(
    meeting: Meeting,
) -> None:
    add_tile(meeting, "budget", ["budget"])
    add_tile(meeting, "rollback", ["rollback"])
    await say(meeting, 1, "The budget for the rollback.")
    await say(meeting, 100, "What about the budget?")
    await say(meeting, 125, "Something else.")
    assert sizes(meeting) == {"budget": "large", "rollback": "word"}
    assert board.near_words(meeting.tiles, meeting.matched) == {
        "budget": {"above": ["rollback"], "below": []}
    }


async def test_win_15_a_click_on_a_word_gathers_its_subject(meeting: Meeting) -> None:
    add_tile(meeting, "host", ["release"], size="card")
    add_tile(meeting, "w", ["release", "date"])
    add_tile(meeting, "d", ["date"])
    meeting.focus("w", "12:00:01.0")
    assert meeting.focused == "w"
    assert sizes(meeting) == {"host": "card", "w": "card", "d": "card"}


def by_meaning(meeting: Meeting) -> list[str]:
    """A stand-in embedding model: text about splitting users is close to the A/B test note."""
    embedded: list[str] = []

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        embedded.append(text)
        about = any(w in text.lower() for w in ("split", "сплит", "a/b"))
        return ([1.0, 0.1] if about else [0.1, 1.0]), 1

    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    assert meeting.gate
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)
    return embedded


async def test_pack_05_a_key_word_and_a_close_embedding_make_a_card(meeting: Meeting) -> None:
    embedded = by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test", "сплит-тест"])
    add_tile(meeting, "far", ["budget"])
    await say(meeting, 1, "Мы запускали сплит-тест на прошлой неделе.")
    assert sizes(meeting) == {"ab": "card", "far": "word"}
    signals = [(e["tile"], e["why"]) for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [("ab", "others"), ("ab", "embedding")]
    # Each tile is embedded once, then only the phrases, bare and with their section in front.
    await say(meeting, 3, "Something else entirely.")
    assert len(embedded) == 6


async def test_pack_06_only_a_close_embedding_gives_a_sticker(meeting: Meeting) -> None:
    by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "We split the users at random into two groups?")
    assert sizes(meeting) == {"ab": "sticker"}
    meeting.focus("ab", "12:00:02.0")
    assert meeting.focused == "ab"


async def test_a_note_is_matched_by_its_full_text_not_only_its_title(meeting: Meeting) -> None:
    embedded = by_meaning(meeting)
    meeting.emit("pack", pack="growth", skills=[])
    note = meeting.config.kb / "notes" / "growth" / "experiments.md"
    note.parent.mkdir(parents=True)
    note.write_text(
        "---\nscope: company\n---\n# Experiments\n\nHow we learn.\n\n"
        "## Method\n\nSplit the users at random.\n"
    )

    def vectors(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.1] if "split" in t.lower() else [0.1, 1.0] for t in texts]

    index.update(meeting.config.kb, vectors, "e")
    add_tile(meeting, "experiments", ["experiments"], source="notes/growth/experiments.md")
    await say(meeting, 1, "Do we split the users into two groups?")
    assert sizes(meeting) == {"experiments": "sticker"}
    # The note's vector comes from the index; only the phrases are embedded in the call.
    assert not [t for t in embedded if "experiments" in t.lower()]


async def test_pack_08_your_own_phrase_gives_one_weak_signal_by_meaning_too(
    meeting: Meeting,
) -> None:
    by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test"])
    add_tile(meeting, "split", ["holdout"])
    await say(meeting, 1, "I ran an A/B test with a holdout split.", name="You")
    assert sizes(meeting) == {"ab": "sticker", "split": "sticker"}
    signals = [(e["tile"], e["why"]) for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals == [("ab", "own"), ("split", "own")]


async def test_a_phrase_is_matched_with_its_root_and_open_section_in_front(
    meeting: Meeting,
) -> None:
    embedded = by_meaning(meeting)
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "Hello all.")
    meeting.emit("outline", t=stamp(2), op="new", id=2, title="Split testing", **{"from": 2})
    meeting.emit("outline", t=stamp(2), op="sub", id=3, parent=2, title="Results", **{"from": 2})
    await say(meeting, 3, "The second group converted better.")
    # The bare phrase says nothing about the tile; under its section titles it is close.
    assert sizes(meeting) == {"ab": "sticker"}
    # The bare phrase is embedded too: the topic-shift flag compares bare phrases.
    assert embedded[-2:] == [
        "The second group converted better.",
        "Split testing Results The second group converted better.",
    ]


async def test_a_tile_tied_to_the_open_section_gets_a_stronger_signal(meeting: Meeting) -> None:
    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        if "half" in text:
            return [0.55, 0.835], 1  # 0.55 from the tile: below CLOSE_ABOVE on its own
        return ([1.0, 0.0] if "a/b" in text.lower() else [0.0, 1.0]), 1

    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    assert meeting.gate
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)
    add_tile(meeting, "ab", ["A/B test"])
    await say(meeting, 1, "We ran the A/B test.")
    await say(meeting, 3, "A half related answer.")
    meeting.action("new_section", stamp(4))
    # In a new section no phrase has given the tile a signal yet.
    await say(meeting, 5, "Another half related answer.")
    signals = [
        (e["phrase"], e["why"], e.get("boost"))
        for e in read_log(meeting.log.path)
        if e["type"] == "signal"
    ]
    assert signals == [(1, "others", None), (1, "embedding", None), (2, "embedding", 1.2)]

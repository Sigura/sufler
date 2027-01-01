from __future__ import annotations

import argparse
import ast
import hashlib
import itertools
import json
import shutil
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import call_5
import pytest
from conftest import LOCAL, OUTSIDE, Script, batched, make_config, say

from sufler import brief as brief_module
from sufler import cli
from sufler import config as config_module
from sufler import kb as kb_module
from sufler.config import Config, Profile, ProviderConfig
from sufler.events import EventLog, elapsed, read_log
from sufler.kb import KB, OutOfScope, Scope, folder, index, write_whole
from sufler.meeting import Meeting
from sufler.provider import Gate
from sufler.wire import ProviderError

CONCEPTS = (("rollback", "откат", "revert"), ("release", "релиз", "ship"), ("budget", "money"))


def embed_counting(calls: list[list[str]]) -> index.Embed:
    """A stand-in embedding model: one dimension per concept, from its words in either language."""

    def embed(texts: list[str]) -> list[list[float]]:
        calls.append(texts)
        return [
            [float(sum(w in t.lower() for w in words)) + 0.01 for words in CONCEPTS] for t in texts
        ]

    return embed


def write(kb: Path, rel: str, text: str) -> None:
    path = kb / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def found(kb: Path, query: str, vector: list[float] | None = None, **scope: str) -> list[str]:
    ix = index.Index(kb)
    try:
        return [f"{h.path}:{h.line}" for h in ix.search(query, vector, **scope)]
    finally:
        ix.close()


def store(kb: Path) -> None:
    write(
        kb,
        "notes/backend/deploys.md",
        "---\ntags: [deploy]\nscope: company\n---\n# Deploys\n\nIntro.\n\n"
        "## Rollback\n\nKeep the previous build for a fast revert.\n\n"
        "### Database\n\nMigrations go forward only.\n",
    )
    write(
        kb,
        "notes/backend/budget.md",
        "---\nscope: company\n---\n# Budget\n\nThe money for servers.\n",
    )
    write(kb, "notes/acme/letter.md", "---\nscope: personal\n---\n# Letter\n\nРелиз в пятницу.\n")
    meeting = "meetings/2026/12/2026-12-30-mobile-sync"
    write(kb, f"{meeting}/meeting.md", "# Mobile sync\n\n- profile: company\n- index: true\n")
    write(kb, f"{meeting}/summary.md", "# Summary\n\n- Обсудили откат релиза.\n")


def test_a_file_is_split_by_heading_with_its_title_and_heading_path(tmp_path: Path) -> None:
    store(tmp_path)
    index.update(tmp_path)
    ix = index.Index(tmp_path)
    rows = ix.db.execute(
        "select line, title, heading, text from parts where path = 'notes/backend/deploys.md' "
        "order by line"
    ).fetchall()
    ix.close()
    assert rows == [
        (5, "Deploys", "Deploys", "Intro."),
        (9, "Deploys", "Deploys > Rollback", "Keep the previous build for a fast revert."),
        (13, "Deploys", "Deploys > Rollback > Database", "Migrations go forward only."),
    ]


def test_a_long_section_is_split_into_parts_of_a_few_hundred_words() -> None:
    paragraph = " ".join(["word"] * 200)
    lines = ["# Long", "", paragraph, "", paragraph, "", paragraph]
    assert [(p.line, p.heading) for p in index.parts(lines, 0)] == [(1, "Long"), (7, "Long")]


def test_russian_word_forms_match_in_full_text(tmp_path: Path) -> None:
    store(tmp_path)
    index.update(tmp_path)
    assert sorted(found(tmp_path, "релиза")) == [
        "meetings/2026/12/2026-12-30-mobile-sync/summary.md:1",
        "notes/acme/letter.md:4",
    ]
    # The heading path in front of each part: the section under "Rollback" is found too.
    assert set(found(tmp_path, "rollbacks")) == {
        "notes/backend/deploys.md:9",
        "notes/backend/deploys.md:13",
    }


def test_kb_05_scope_and_index_false_are_applied_before_ranking(tmp_path: Path) -> None:
    store(tmp_path)
    index.update(tmp_path)
    assert found(tmp_path, "релиз", scope="company") == [
        "meetings/2026/12/2026-12-30-mobile-sync/summary.md:1"
    ]
    assert found(tmp_path, "релиз", pack="backend") == [
        "meetings/2026/12/2026-12-30-mobile-sync/summary.md:1"
    ]
    # sto-02: `index: false` in meeting.md hides the meeting's other files; they stay on disk.
    meeting = "meetings/2026/12/2026-12-30-mobile-sync"
    write(
        tmp_path, f"{meeting}/meeting.md", "# Mobile sync\n\n- profile: company\n- index: false\n"
    )
    write(tmp_path, "notes/backend/budget.md", "---\nindex: false\n---\n# Budget\n\nThe money.\n")
    index.update(tmp_path)
    assert found(tmp_path, "релиз", scope="company") == []
    assert found(tmp_path, "budget money") == []
    assert (tmp_path / meeting / "summary.md").is_file()


def test_only_changed_files_are_embedded_again(tmp_path: Path) -> None:
    store(tmp_path)
    calls: list[list[str]] = []
    first = index.update(tmp_path, embed_counting(calls), "m1")
    assert (first.indexed, first.unchanged) == (5, 0)
    assert len(calls) == 1 and len(calls[0]) == 7
    calls.clear()
    write(tmp_path, "notes/backend/budget.md", "# Budget\n\nMore money for servers.\n")
    (tmp_path / "notes/acme/letter.md").unlink()
    second = index.update(tmp_path, embed_counting(calls), "m1")
    assert (second.indexed, second.removed, second.unchanged) == (1, 1, 3)
    assert calls == [["Budget\nBudget\nMore money for servers."]]
    # A new model embeds everything again.
    calls.clear()
    assert index.update(tmp_path, embed_counting(calls), "m2").indexed == 4


def test_vector_and_full_text_ranks_are_merged(tmp_path: Path) -> None:
    store(tmp_path)
    index.update(tmp_path, embed_counting([]), "m")
    query = "revert"
    [vector] = embed_counting([])([query])
    summary = "meetings/2026/12/2026-12-30-mobile-sync/summary.md:1"
    words = found(tmp_path, query, scope="company")
    both = found(tmp_path, query, vector, scope="company")
    # The part found by words and by meaning stays first; the summary shares no word with the
    # query, and its vector brings it in.
    assert words == ["notes/backend/deploys.md:9"]
    assert both[0] == words[0] and summary in both


def test_kb_03_a_rebuild_gives_the_same_results(tmp_path: Path) -> None:
    store(tmp_path)
    embed = embed_counting([])
    index.update(tmp_path, embed, "m")
    write(tmp_path, "notes/backend/budget.md", "# Budget\n\nRelease money after the rollback.\n")
    index.update(tmp_path, embed, "m")
    queries = ["rollback", "релиз", "money", "revert release"]
    before = [found(tmp_path, q, embed([q])[0]) for q in queries]
    shutil.rmtree(tmp_path / ".index")
    index.update(tmp_path, embed, "m")
    assert [found(tmp_path, q, embed([q])[0]) for q in queries] == before


def embedded_in_call(meeting: Meeting) -> list[str]:
    """The meeting embeds with the model the index was built with, the private profile's, and
    records each text."""
    texts: list[str] = []
    one = embed_counting([])

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        texts.append(text)
        return one([text])[0], 1

    assert meeting.gate
    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
    private = Profile("private", profile.providers, False)
    meeting.config = replace(meeting.config, profiles={"company": profile, "private": private})
    meeting.gate = Gate(profile, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)
    return texts


async def test_a_search_hit_close_to_the_talk_becomes_a_sticker(meeting: Meeting) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    texts = embedded_in_call(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    meeting.emit(
        "tile",
        t="12:00:00.0",
        op="add",
        id="prep-1",
        group="prep",
        title="Budget",
        line="",
        points=[],
        keys=["budget"],
        size="sticker",
        source="notes/backend/budget.md",
    )
    await say(meeting, 1, "How fast can we revert a bad build?")
    found = [(t["group"], t["source"], t.get("at"), t["title"]) for t in meeting.tiles.values()]
    assert ("store", "notes/backend/deploys.md", 9, "Rollback") in found
    # The note on the desk took its vector from the index: only the phrase was embedded, bare
    # and with its section in front.
    assert texts == [
        "How fast can we revert a bad build?",
        "Opening How fast can we revert a bad build?",
    ]
    await say(meeting, 3, "Релиз в пятницу, а потом откат?")
    sources = {t["source"] for t in meeting.tiles.values()}
    assert "notes/acme/letter.md" not in sources
    signals = [e["tile"] for e in read_log(meeting.log.path) if e["type"] == "signal"]
    assert signals.count("store-1") >= 1


async def test_a_dismissed_search_hit_does_not_come_back(meeting: Meeting) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    embedded_in_call(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    await say(meeting, 1, "How fast can we revert a bad build?")
    [rollback] = [i for i, t in meeting.tiles.items() if t["source"] == "notes/backend/deploys.md"]
    meeting.dismiss(rollback, "12:00:02.0")
    await say(meeting, 3, "How fast can we revert a bad build?")
    assert "notes/backend/deploys.md" not in {t["source"] for t in meeting.tiles.values()}


def every_phrase(meeting: Meeting) -> None:
    """A search for every phrase, for the scenarios about what a search holds."""
    settings = replace(meeting.config.settings, search_every_s=0)
    meeting.config = replace(meeting.config, settings=settings)


def lookups(meeting: Meeting) -> list[dict[str, Any]]:
    return [e for e in read_log(meeting.log.path) if e["type"] == "lookup"]


async def test_a_search_takes_the_section_titles_and_the_last_three_phrases(
    meeting: Meeting,
) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    texts = embedded_in_call(meeting)
    every_phrase(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    said = [
        "We met on Monday.",
        "The servers are fine.",
        "Then the release went out.",
        "How fast can we revert a bad build?",
    ]
    for second, text in enumerate(said, 1):
        await say(meeting, second, text)
    queries = [e["query"] for e in lookups(meeting)]
    assert queries[0] == "Opening We met on Monday."
    assert queries[-1] == f"Opening {' '.join(said[1:])}"
    assert not set(queries) & set(said)
    # The search vector is the query's own, not the phrase's.
    assert queries[-1] in texts


async def test_a_question_the_keeper_marked_is_searched_by_its_title(
    meeting: Meeting, script: Script
) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    embedded_in_call(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    script.keeper = [
        {"op": "append"},
        {
            "op": "append",
            "marks": [{"phrase": 2, "mark": "question_to_me"}],
            "tiles": [{"phrase": 2, "title": "Revert plan", "keys": ["revert"]}],
        },
    ]
    await say(meeting, 1, "Hello there.")
    await say(meeting, 4, "Artur, how would you revert a bad build?")
    asked = [e for e in lookups(meeting) if e["phrase"] == 2]
    assert [e["query"] for e in asked][-1] == "Revert plan"


async def test_every_lookup_is_logged_with_what_you_did_to_its_tile(meeting: Meeting) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    embedded_in_call(meeting)
    every_phrase(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    await say(meeting, 1, "How fast can we revert a bad build?")
    await say(meeting, 3, "How fast can we revert a bad build?")
    first, second = lookups(meeting)
    assert first["phrase"] == 1
    assert {"path": "notes/backend/deploys.md", "line": 9} in [
        {"path": r["path"], "line": r["line"]} for r in first["results"]
    ]
    tile = meeting.tiles[first["tile"]]
    assert (tile["source"], tile["lookup"]) == ("notes/backend/deploys.md", first["id"])
    # The file is on the desk already: the second lookup is logged and makes no tile.
    assert second["tile"] is None and second["results"]
    meeting.focus(first["tile"], "12:00:04.0")
    meeting.pin(first["tile"], "12:00:05.0")
    meeting.dismiss(first["tile"], "12:00:06.0")
    done = [
        (e["type"], e.get("why"))
        for e in read_log(meeting.log.path)
        if e.get("lookup") == first["id"] and e["type"] != "tile"
    ]
    assert done == [("signal", "click"), ("pin", None), ("dismiss", None)]


def two_models(meeting: Meeting, private_model: str, reach: bool = True) -> list[tuple[str, str]]:
    """The company profile embeds phrases with an outside model the index was not built with;
    the private profile's local provider has `private_model`. Records who embedded what."""
    calls: list[tuple[str, str]] = []
    one = embed_counting([])

    @batched
    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        calls.append((provider.name, text))
        if provider.local and not reach:
            raise ProviderError(f"{provider.name} unreachable at {provider.url}: refused")
        if provider.embed_model == "e":
            return one([text])[0], 1
        return [1.0, 0.0, 0.0, 0.0, 0.0], 1

    assert meeting.gate
    company = Profile("company", (replace(OUTSIDE, embed_model="outside-e"),), True)
    local = replace(LOCAL, embed_model=private_model)
    private = Profile("private", (local,), False)
    meeting.config = replace(meeting.config, profiles={"company": company, "private": private})
    meeting.gate = Gate(company, lambda **f: meeting.emit("call", **f), meeting.gate._chat, embed)
    return calls


def store_off(meeting: Meeting) -> list[str]:
    return [e["reason"] for e in read_log(meeting.log.path) if e["type"] == "store_off"]


async def test_a_search_embeds_its_query_with_the_index_model_whatever_the_profile(
    meeting: Meeting,
) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    calls = two_models(meeting, "e")
    meeting.emit("pack", pack="backend", skills=[])
    await say(meeting, 1, "How fast can we revert a bad build?")
    assert "notes/backend/deploys.md" in {t["source"] for t in meeting.tiles.values()}
    # The query went to the index's local model; the phrase to the profile's own.
    assert ("local", "Opening How fast can we revert a bad build?") in calls
    assert ("outside", "How fast can we revert a bad build?") in calls
    assert store_off(meeting) == []


@pytest.mark.parametrize(
    ("private_model", "built_with", "reason"),
    [
        ("", "e", "the index was embedded with e, and no provider of the private profile has"),
        ("e2", "e", "the index was embedded with e, the private profile embeds with e2"),
        ("e", "", "the index was built without embeddings: run `sufler index` to embed it with e"),
    ],
)
async def test_no_index_model_in_reach_is_said_once(
    meeting: Meeting, private_model: str, built_with: str, reason: str
) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]) if built_with else None, built_with)
    calls = two_models(meeting, private_model)
    meeting.emit("pack", pack="backend", skills=[])
    await say(meeting, 1, "How fast can we revert a bad build?")
    await say(meeting, 3, "How fast can we revert a bad build?")
    [said] = store_off(meeting)
    assert said.startswith(reason)
    assert lookups(meeting) == []
    assert {name for name, _ in calls} == {"outside"}


async def test_an_index_model_that_does_not_answer_is_said_once_with_the_reason(
    meeting: Meeting,
) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    calls = two_models(meeting, "e", reach=False)
    meeting.emit("pack", pack="backend", skills=[])
    await say(meeting, 1, "How fast can we revert a bad build?")
    await say(meeting, 3, "How fast can we revert a bad build?")
    assert store_off(meeting) == ["local unreachable at http://127.0.0.1:8080/v1: refused"]
    assert [name for name, _ in calls].count("local") == 2
    errors = [e for e in read_log(meeting.log.path) if e["type"] == "call" and e.get("error")]
    assert [e["provider"] for e in errors] == ["local", "local"]


STORE_50 = Path(__file__).parent / "fixtures" / "store-50"


def store_50_ranks(kb: Path) -> list[tuple[str, int | None, float, list[str]]]:
    """Each lookup of `store-50` with the rank of its right section, its time and what it found."""
    lookups = json.loads((STORE_50 / "lookups.json").read_text(encoding="utf-8"))
    ix = index.Index(kb)
    scopes = dict(ix.db.execute("select path, scope from files").fetchall())
    out = []
    try:
        for lookup in lookups:
            start = time.perf_counter()
            hits = ix.search(lookup["query"], scope=lookup["scope"], pack=lookup["pack"])
            ms = (time.perf_counter() - start) * 1000
            found = [f"{h.path}:{h.line}" for h in hits]
            assert all(index.in_scope(scopes[h.path], lookup["scope"]) for h in hits), lookup
            assert all(scopes[h.path] for h in hits) or lookup["scope"] in ("", "private")
            rank = found.index(lookup["answer"]) + 1 if lookup["answer"] in found else None
            out.append((lookup["query"], rank, ms, found))
    finally:
        ix.close()
    return out


def test_sto_01_store_50_lookups_find_the_right_section_in_the_top_5(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    shutil.copytree(STORE_50 / "kb", kb)
    index.update(kb)
    ranks = store_50_ranks(kb)
    for query, rank, ms, found in ranks:
        print(f"{rank or '-':>2}  {ms:6.1f} ms  {query}  ->  {found[:5]}")
    assert sum(1 for _, rank, _, _ in ranks if rank and rank <= 5) >= 16
    assert all(ms < 200 for _, _, ms, _ in ranks)
    # kb-03: the same results after `.index/` is deleted and built again.
    shutil.rmtree(kb / ".index")
    index.update(kb)
    assert [(q, r, f) for q, r, _, f in store_50_ranks(kb)] == [(q, r, f) for q, r, _, f in ranks]


def test_the_kb_module_imports_nothing_from_the_hub_or_the_meeting_code() -> None:
    allowed = {"sufler.config", "sufler.wire"}
    for path in (Path(kb_module.__file__).parent).glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 2:
                assert f"sufler.{node.module}" in allowed, (path.name, node.module)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                assert not node.module.startswith("sufler") or node.module in allowed


def test_read_and_search_keep_to_the_scope_whoever_calls(tmp_path: Path) -> None:
    store(tmp_path)
    write(tmp_path, "notes/backend/old.md", "---\nindex: false\n---\n# Old\n\nRollback.\n")
    write(tmp_path, "notes/backend/mine.md", "# Mine\n\nA rollback I wrote by hand.\n")
    index.update(tmp_path)
    company = KB(tmp_path, Scope("company", "backend"))
    assert {d.path for d in company.read("notes")} == {
        "notes/backend/budget.md",
        "notes/backend/deploys.md",
    }
    assert company.read("notes/acme/letter.md") == []
    assert company.read("notes/backend/old.md") == []
    assert company.read("notes/backend/mine.md") == []
    assert company.read("../outside.md") == [] and company.read(".index/index.sqlite") == []
    assert {h.path for h in company.search("rollback")} == {"notes/backend/deploys.md"}
    personal = KB(tmp_path, Scope("personal"))
    assert [h.path for h in personal.search("релиз")] == ["notes/acme/letter.md"]
    company.close()
    personal.close()


def test_a_note_that_lists_two_scopes_is_seen_in_both_while_its_providers_allow(
    tmp_path: Path,
) -> None:
    # The self review is company text: interview calls only a provider company may call too.
    # The cover letter's own scope is interview, and company may call a provider interview may
    # not, so it is private.
    review = "---\nscope: [company, interview]\n---\n# Self review\n\nThe rollback I led.\n"
    letter = "---\nscope: [interview, company]\n---\n# Cover letter\n\nA rollback job.\n"
    write(tmp_path, "notes/acme/review.md", review)
    write(tmp_path, "notes/acme/letter.md", letter)
    providers = {"company": frozenset({"local", "claude"}), "interview": frozenset({"local"})}
    report = index.update(tmp_path, embed_counting([]), "m1", providers)
    assert report.unshared == ["notes/acme/letter.md"] and report.unscoped == []
    for profile in ("company", "interview"):
        kb = KB(tmp_path, Scope(profile, "acme", providers))
        assert [h.path for h in kb.search("rollback")] == ["notes/acme/review.md"]
        assert [d.path for d in kb.read("notes/acme")] == ["notes/acme/review.md"]
        kb.close()
        meaning = found(tmp_path, "nothing", [1.0, 0.0, 0.0], scope=profile)
        assert meaning == ["notes/acme/review.md:4"]
    assert found(tmp_path, "rollback", scope="private") == ["notes/acme/letter.md:4"]
    interview = KB(tmp_path, Scope("interview", "acme", providers))
    interview.add("notes/acme/plan.md", "---\nscope: [company, interview]\n---\n# Plan\n")
    with pytest.raises(OutOfScope):
        interview.add("notes/acme/again.md", letter)

    # Interview gets a provider company may not call: with no file changed, the next update
    # makes the self review private.
    providers["interview"] = frozenset({"local", "openai"})
    report = index.update(tmp_path, embed_counting([]), "m1", providers)
    assert report.unchanged == 2 and "notes/acme/review.md" in report.unshared
    assert found(tmp_path, "rollback", scope="company") == []

    # With no providers known, a list counts as its first scope only.
    assert index.file_scope("[company, interview]", {}) == "company"
    assert index.file_scope("[company, private]", providers) == ""


def test_add_refuses_a_note_outside_its_scope(tmp_path: Path) -> None:
    store(tmp_path)
    acme = KB(tmp_path, Scope("company", "acme"))
    note = "---\nscope: company\n---\n# Plan\n"
    acme.add("notes/acme/plan.md", note)
    assert (tmp_path / "notes/acme/plan.md").read_text(encoding="utf-8") == note
    refused = [
        ("notes/backend/plan.md", note),  # another pack
        ("notes/acme/x.md", "# No scope\n"),
        ("notes/acme/y.md", "---\nscope: personal\n---\n"),
        ("meetings/2026/12/x/summary.md", note),
        ("../plan.md", note),
        ("", note),  # the root of the knowledge base
        ("notes/acme/letter.md", note),  # a personal note is there
    ]
    for path, text in refused:
        with pytest.raises(OutOfScope):
            acme.add(path, text)
    assert "Релиз" in (tmp_path / "notes/acme/letter.md").read_text(encoding="utf-8")


def test_two_writers_never_leave_half_a_file(tmp_path: Path) -> None:
    path = tmp_path / "notes" / "summary.md"
    texts = ["a" * 200_000, "b" * 300_000]
    write_whole(path, texts[0])
    stop = threading.Event()

    def writer(text: str) -> None:
        while not stop.is_set():
            write_whole(path, text)

    threads = [threading.Thread(target=writer, args=(t,)) for t in texts]
    for t in threads:
        t.start()
    try:
        for _ in range(300):
            assert path.read_text(encoding="utf-8") in texts
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert [p.name for p in path.parent.iterdir()] == ["summary.md"]
    path.chmod(0o600)
    write_whole(path, "c")
    assert path.stat().st_mode & 0o777 == 0o600


def test_the_desk_holds_only_notes_of_the_scope(tmp_path: Path) -> None:
    write(tmp_path, "notes/standup/mine.md", "---\nscope: company\n---\n# Mine\n")
    write(tmp_path, "notes/standup/plain.md", "# Plain\n")
    write(tmp_path, "notes/standup/personal.md", "---\nscope: personal\n---\n# Personal\n")
    write(tmp_path, "notes/standup/hidden.md", "---\nindex: false\n---\n# Hidden\n")
    tiles = brief_module.brief(tmp_path, "Standup", "company")
    assert sorted(t["title"] for t in tiles if t["group"] == "prep") == ["Mine"]
    # A note that names no scope is private: only a private call has it on the desk.
    tiles = brief_module.brief(tmp_path, "Standup", "private")
    assert sorted(t["title"] for t in tiles if t["group"] == "prep") == ["Plain"]


async def test_the_keepers_prompt_does_not_grow_with_the_notes(
    tmp_path: Path, script: Script
) -> None:
    sizes = []
    for count in (brief_module.DESK_NOTES + 5, 10 * brief_module.DESK_NOTES):
        config = make_config(tmp_path / str(count))
        for n in range(count):
            write(
                config.kb,
                f"notes/sync/note-{n:03d}.md",
                f"---\nscope: company\n---\n# Note {n}\n\nText {n}.\n",
            )
        m = Meeting(EventLog(tmp_path / f"{count}.jsonl"), config, None, realtime=False)
        m.gate = Gate(config.profile("company"), lambda **f: None, script)
        m.emit("meeting", date="2026-12-30", profile="company", title="Sync", app="sound")
        for tile in brief_module.brief(config.kb, "Sync", "company"):
            m.emit("tile", op="add", **tile)
        seen: list[dict[str, Any]] = []
        script.keeper = [lambda material, seen=seen: seen.append(material) or {"op": "append"}]
        await say(m, 1, "We ship on Friday.")
        sizes.append(len(seen[0]["tiles"]))
        m.log.close()
    assert sizes == [brief_module.DESK_NOTES, brief_module.DESK_NOTES]


def run_add(
    monkeypatch: pytest.MonkeyPatch,
    config: Config,
    path: Path,
    answers: list[str],
    scope: str = "personal",
    yes: bool = False,
) -> int:
    def answer(prompt: str = "") -> str:
        if not answers:
            raise EOFError
        return answers.pop(0)

    monkeypatch.setattr("builtins.input", answer)
    args = argparse.Namespace(path=path, scope=scope, pack="acme", yes=yes)
    return cli._add(args, config)


def test_search_takes_its_scopes_from_the_config(
    config: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    args = argparse.Namespace(text="rollback", scope="nope", pack="", limit=10)
    assert cli._search(args, with_personal(config)) == 1
    assert "--scope is one of company, interview, personal, private" in capsys.readouterr().err


def with_personal(config: Config) -> Config:
    return replace(
        config, profiles=config.profiles | {"personal": Profile("personal", (LOCAL,), True)}
    )


def folder_of_five(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    for n in range(5):
        write(src, f"doc-{n}.md", f"# Doc {n}\n\nThe rollback plan number {n}.\n")
    return src


def test_kb_07_add_copies_a_folder_after_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_personal(make_config(tmp_path))
    src = folder_of_five(tmp_path)
    before = {p.name: p.read_bytes() for p in src.iterdir()}
    asked: list[str] = []
    monkeypatch.setattr(
        cli,
        "chat_once",
        lambda provider, system, material: (asked.append(provider.name), ('{"tags": ["plan"]}', 1))[
            1
        ],
    )
    review: list[bool] = []

    def accept(prompt: str = "") -> str:
        review.append((config.kb / "notes").exists())
        return "y"

    monkeypatch.setattr("builtins.input", accept)
    assert (
        cli._add(argparse.Namespace(path=src, scope="personal", pack="acme", yes=False), config)
        == 0
    )
    assert review == [False]  # nothing was written before the review
    copies = sorted((config.kb / "notes" / "acme").glob("*.md"))
    assert [p.name for p in copies] == [f"doc-{n}.md" for n in range(5)]
    text = copies[0].read_text(encoding="utf-8")
    assert text.endswith("---\n# Doc 0\n\nThe rollback plan number 0.\n")
    assert "scope: personal" in text and "tags_auto: [plan]" in text
    assert {p.name: p.read_bytes() for p in src.iterdir()} == before
    assert asked == ["local"] * 5
    found = KB(config.kb, Scope("personal", "acme"))
    assert {h.path for h in found.search("rollback")} == {
        f"notes/acme/doc-{n}.md" for n in range(5)
    }
    found.close()
    assert "5 added, 0 changed, 0 skipped, 0 left without tags" in capsys.readouterr().out


def test_kb_08_a_second_add_writes_only_new_and_changed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_personal(make_config(tmp_path))
    monkeypatch.setattr(cli, "chat_once", lambda *a: ("{}", 1))
    src = folder_of_five(tmp_path)
    assert run_add(monkeypatch, config, src, ["tags 1 mine, plan", "y"]) == 0
    copy = config.kb / "notes" / "acme" / "doc-0.md"
    assert "tags: [mine, plan]" in copy.read_text(encoding="utf-8")
    write(src, "doc-0.md", "# Doc 0\n\nThe plan changed.\n")
    write(src, "doc-5.md", "# Doc 5\n\nA new one.\n")
    capsys.readouterr()
    assert run_add(monkeypatch, config, src, ["y"]) == 0
    assert "1 added, 1 changed, 4 skipped" in capsys.readouterr().out
    text = copy.read_text(encoding="utf-8")
    assert "tags: [mine, plan]" in text and text.endswith("The plan changed.\n")
    assert len(list((config.kb / "notes" / "acme").glob("*.md"))) == 6


def test_kb_09_no_file_is_added_without_a_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_personal(make_config(tmp_path))
    monkeypatch.setattr(cli, "chat_once", lambda *a: ("{}", 1))
    src = folder_of_five(tmp_path)
    assert run_add(monkeypatch, config, src, ["y", ""], scope="") == 1
    out = capsys.readouterr().out
    assert "A scope is needed first" in out and "a scope is needed" in out
    assert not (config.kb / "notes").exists()
    # The scope set in the review is used.
    assert run_add(monkeypatch, config, src, ["scope personal", "y"], scope="") == 0
    assert "scope: personal" in (config.kb / "notes/acme/doc-0.md").read_text(encoding="utf-8")


PDFS = Path(__file__).parent / "fixtures" / "pdf"


def pdf_folder(tmp_path: Path) -> Path:
    src = tmp_path / "pdfs"
    src.mkdir()
    for name in ("headings", "table", "russian", "plain"):
        shutil.copy(PDFS / f"{name}.pdf", src / f"{name}.pdf")
    # Cut short after its header: no reader can open it.
    (src / "broken.pdf").write_bytes((PDFS / "headings.pdf").read_bytes()[:400])
    return src


def test_a_pdf_is_added_as_markdown_with_its_headings_and_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_personal(make_config(tmp_path))
    monkeypatch.setattr(cli, "chat_once", lambda *a: ('{"tags": ["plan"]}', 1))
    src = pdf_folder(tmp_path)
    assert run_add(monkeypatch, config, src, ["y"]) == 0
    out = capsys.readouterr().out
    notes = config.kb / "notes" / "acme"
    assert sorted(p.name for p in notes.glob("*.md")) == [
        "headings.md", "plain.md", "russian.md", "table.md",
    ]  # fmt: skip
    # The review table says which PDF gave no headings; the unreadable one is not added half.
    assert "plain.pdf  new" in out and folder.NO_HEADINGS in out
    assert "skipped" in out and "broken.pdf: not readable" in out
    headings = (notes / "headings.md").read_text(encoding="utf-8")
    heads = [ln.lstrip("# ") for ln in headings.splitlines() if ln.startswith("#")]
    # docling writes every heading as ##: the first one names the copy.
    assert "title: Release plan" in headings
    assert "title: План релиза" in (notes / "russian.md").read_text(encoding="utf-8")
    assert heads == ["Release plan", "Rollback", "Budget"]
    digest = hashlib.sha256((src / "headings.pdf").read_bytes()).hexdigest()
    assert f"source: {src / 'headings.pdf'}" in headings and f"source_hash: {digest}" in headings
    table = (notes / "table.md").read_text(encoding="utf-8")
    assert any(
        ln.startswith("|") and "Database" in ln and "1200 EUR" in ln and "Anna" in ln
        for ln in table.splitlines()
    )
    russian = (notes / "russian.md").read_text(encoding="utf-8")
    assert [ln.lstrip("# ") for ln in russian.splitlines() if ln.startswith("#")] == [
        "План релиза", "Откат",
    ]  # fmt: skip
    assert "Старая сборка остаётся готовой неделю" in russian
    found = KB(config.kb, Scope("personal", "acme"))
    assert "notes/acme/russian.md" in {h.path for h in found.search("откат")}
    found.close()
    # The same PDFs again: skipped by their hash; a changed one is offered as changed.
    shutil.copy(PDFS / "table.pdf", src / "headings.pdf")
    capsys.readouterr()
    assert run_add(monkeypatch, config, src, ["y"]) == 0
    assert "0 added, 1 changed, 4 skipped" in capsys.readouterr().out


def test_without_the_pdf_extra_a_pdf_is_listed_with_what_it_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_personal(make_config(tmp_path))
    monkeypatch.setattr(cli, "chat_once", lambda *a: ("{}", 1))
    monkeypatch.setattr(folder, "_converter", None)
    monkeypatch.setattr(folder, "_converted", {})
    monkeypatch.setitem(sys.modules, "docling.document_converter", None)
    src = tmp_path / "src"
    write(src, "note.md", "# Note\n\nText.\n")
    shutil.copy(PDFS / "headings.pdf", src / "plan.pdf")
    assert run_add(monkeypatch, config, src, ["y"]) == 0
    out = capsys.readouterr().out
    assert "1 added, 0 changed, 1 skipped" in out
    assert f"plan.pdf: {folder.PDF_EXTRA}" in out


def test_kb_10_proposals_come_from_a_local_model_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path, company=(OUTSIDE,))
    asked: list[ProviderConfig] = []

    def chat(provider: ProviderConfig, system: str, material: str) -> tuple[str, int]:
        asked.append(provider)
        return '{"title": "Proposed", "tags": ["a"], "aliases": ["б"]}', 1

    monkeypatch.setattr(cli, "chat_once", chat)
    src = folder_of_five(tmp_path)
    assert run_add(monkeypatch, config, src, [], scope="company", yes=True) == 0
    assert asked and all(p.local for p in asked)
    text = (config.kb / "notes/acme/doc-0.md").read_text(encoding="utf-8")
    assert "title: Proposed" in text and "aliases: [б]" in text


def test_on_battery_with_no_gpu_the_laptop_does_not_embed_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    here = replace(LOCAL, embed_model="bge-m3")
    config = replace(
        make_config(tmp_path), profiles={"private": Profile("private", (here,), False)}
    )
    monkeypatch.setattr(
        config_module, "this_machine", lambda: config_module.Machine(gpu=False, mains=False)
    )
    assert cli._index(argparse.Namespace(rebuild=False), config) == 1
    assert "Run `sufler index` again on mains power" in capsys.readouterr().err
    assert not index.path_of(config.kb).exists()


async def test_a_replay_embeds_and_searches_a_phrase_the_flags_marked(meeting: Meeting) -> None:
    kb = meeting.config.kb
    store(kb)
    index.update(kb, embed_counting([]), "e")
    texts = embedded_in_call(meeting)
    await say(meeting, 1, "Hello everyone.")
    # A cue marks a boundary before this phrase; the replay must still embed it.
    flagged = await say(meeting, 2, "Next topic: how fast can we revert a bad build?")
    assert "Next topic: how fast can we revert a bad build?" in texts
    assert flagged in {e["phrase"] for e in lookups(meeting)}


async def test_a_note_without_a_scope_stays_out_of_company_calls_and_is_listed(
    meeting: Meeting, capsys: pytest.CaptureFixture[str]
) -> None:
    kb = meeting.config.kb
    store(kb)
    # Dropped in by hand, with no `scope:` line: a personal note in a company pack.
    write(kb, "notes/backend/diary.md", "# Diary\n\nHow fast can I revert a bad build habit?\n")
    index.update(kb, embed_counting([]), "e")
    embedded_in_call(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    await say(meeting, 1, "How fast can we revert a bad build?")
    found = {r["path"] for e in lookups(meeting) for r in e["results"]}
    assert "notes/backend/deploys.md" in found and "notes/backend/diary.md" not in found
    assert "notes/backend/diary.md" not in {t["source"] for t in meeting.tiles.values()}
    private = KB(kb, Scope("private", "backend"))
    assert "notes/backend/diary.md" in {h.path for h in private.search("revert habit")}
    private.close()
    assert cli._index(argparse.Namespace(rebuild=False), meeting.config) == 0
    out = capsys.readouterr().out
    assert "1 files name no scope, so only private calls see them" in out
    assert "  notes/backend/diary.md\n" in out


DESK_NOTES = [
    ("Crash rate", "crash alert dashboard"),
    ("Replicas", "database replicas downtime"),
    ("Interviews", "system design interview"),
    ("Offers", "offer start date"),
    ("Travel", "travel budget money"),
    ("Release notes", "release notes marketing"),
]


async def test_a_five_minute_call_embeds_once_a_phrase_and_searches_every_15_seconds(
    meeting: Meeting, script: Script
) -> None:
    kb = meeting.config.kb
    store(kb)
    for n, (title, words) in enumerate(DESK_NOTES):
        write(kb, f"notes/backend/n{n}.md", f"---\nscope: company\n---\n# {title}\n\n{words}.\n")
    index.update(kb, embed_counting([]), "e")
    embedded_in_call(meeting)
    meeting.emit("pack", pack="backend", skills=[])
    for tile in brief_module.brief(kb, "Sync", "company", "backend"):
        meeting.emit("tile", op="add", **tile)
    call_5.keeper(script)
    await call_5.run(meeting)
    events = read_log(meeting.log.path)
    [load] = [e for e in events if e["type"] == "load"]
    # Before: 179 requests (phrase, context and query each on its own) and 60 searches.
    assert (load["phrases"], load["embeds"], load["searches"]) == (60, 63, 22)
    assert load["embeds_by_why"] == {"phrase+context": 42, "phrase+context+query": 18, "query": 3}
    said = [meeting.phrases[e["phrase"]]["t"] for e in events if e["type"] == "lookup"]
    # A change of topic and a question to you are searched at once.
    marked = {e["phrase"] for e in events if e["type"] in ("flag", "mark")}
    early = {meeting.phrases[i]["t"] for i in marked}
    assert all(elapsed(a, b) >= 15 or b in early for a, b in itertools.pairwise(said))
    # The same sizes as with a search on every phrase.
    assert {i: t["size"] for i, t in meeting.tiles.items()} == {
        "prep-1": "card",
        "prep-2": "card",
        "prep-3": "card",
        "prep-4": "card",
        "prep-5": "card",
        "prep-6": "large",
        "prep-7": "large",
        "prep-8": "sticker",
    }

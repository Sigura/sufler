from __future__ import annotations

import json
import shutil
import time
from dataclasses import replace
from pathlib import Path

from conftest import LOCAL, say

from sufler import index
from sufler.config import Profile, ProviderConfig
from sufler.events import read_log
from sufler.meeting import Meeting
from sufler.provider import Gate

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
    write(kb, "notes/backend/budget.md", "# Budget\n\nThe money for servers.\n")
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
    """The meeting embeds with the model the index was built with, and records each text."""
    texts: list[str] = []
    one = embed_counting([])

    def embed(provider: ProviderConfig, text: str) -> tuple[list[float], int]:
        texts.append(text)
        return one([text])[0], 1

    assert meeting.gate
    profile = Profile("company", (replace(LOCAL, embed_model="e"),), True)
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
            assert all(scopes[h.path] in (lookup["scope"], "") for h in hits), lookup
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

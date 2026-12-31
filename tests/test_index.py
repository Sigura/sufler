from __future__ import annotations

import shutil
from pathlib import Path

from sufler import index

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

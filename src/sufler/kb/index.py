"""The search index of the knowledge base: one SQLite file in `.index/`, beside the Markdown
files, which stay the source of truth. It is built outside a call; a lookup only reads it."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np
import snowballstemmer

from ..config import Config, Machine, ProviderConfig, on_battery_cpu
from ..wire import embed_batch

INDEX_DIR = ".index"
DB_NAME = "index.sqlite"
PART_WORDS = 300
FILES_PER_BATCH = 64
CANDIDATES = 50
RRF_K = 60
SNIPPET = 160
WORD = re.compile(r"\w+")
CYRILLIC = re.compile(r"[а-я]")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
KEYS = ("tags", "aliases", "tags_auto")
SKIPPED = ("packs",)
# A file that names no scope is private: only a private call, run on local models, sees it, so a
# note dropped in by hand never reaches an outside provider.
UNSCOPED = "private"

Embed = Callable[[list[str]], list[list[float]]]
EmbedBatch = Callable[[ProviderConfig, list[str]], tuple[list[list[float]], int]]

SCHEMA = """
create table if not exists meta(key text primary key, value text not null);
create table if not exists files(
    path text primary key, hash text not null, scope text not null, pack text not null,
    hidden integer not null);
create table if not exists parts(
    id integer primary key, path text not null, line integer not null, title text not null,
    heading text not null, text text not null, vector blob);
create index if not exists parts_path on parts(path);
create virtual table if not exists words using fts5(stems, tokenize='unicode61');
create virtual table if not exists vocab using fts5vocab(words, 'row');
"""

_russian = snowballstemmer.stemmer("russian")
_english = snowballstemmer.stemmer("english")


@cache
def _stem(word: str) -> str:
    return str((_russian if CYRILLIC.search(word) else _english).stemWord(word))


def stems(text: str) -> list[str]:
    """Words reduced to their stems, so "релиза" and "релиз" are one word for full text search."""
    return [_stem(w) for w in WORD.findall(text.lower().replace("ё", "е"))]


@dataclass(frozen=True)
class Part:
    line: int
    heading: str
    text: str


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    title: str
    heading: str
    snippet: str
    score: float
    close: float = 0.0  # cosine of the part and the query vector; 0 without a vector


@dataclass(frozen=True)
class Report:
    indexed: int
    removed: int
    unchanged: int
    model: str
    unscoped: list[str]  # files that name no scope, so only private calls see them
    # Files whose scope list names a profile that may call a provider their first scope may not:
    # they are private until the list or the providers change.
    unshared: list[str]


Providers = dict[str, frozenset[str]]


def providers_of(config: Config) -> Providers:
    """The providers each profile that stores calls may call, for notes that list more than one
    scope."""
    return {
        name: frozenset(p.name for p in profile.providers)
        for name, profile in config.profiles.items()
        if profile.store
    }


def listed(value: str) -> list[str]:
    return [k.strip(" \t'\"") for k in value.strip().strip("[]").split(",") if k.strip(" \t'\"")]


def file_scope(value: str, providers: Providers) -> str:
    """The scopes a file is seen in, from its `scope:` line, comma separated. A note may list
    several, `scope: [company, interview]`: the first is its own, and every other listed profile
    must call only providers the first may call, so company text never reaches a provider the
    company profile does not allow. A list that breaks this, or one naming a profile that stores
    no calls, makes the file private. With no providers known only the first scope counts."""
    names = list(dict.fromkeys(listed(value)))
    if len(names) <= 1 or not providers:
        return names[0] if names else ""
    home = providers.get(names[0])
    if home is None or any(n not in providers or not providers[n] <= home for n in names[1:]):
        return ""
    return ",".join(names)


def in_scope(scope: str, profile: str) -> bool:
    """Whether a file of `scope` is seen in a call of `profile`; with no profile, all are."""
    return not profile or profile in scope.split(",") or (not scope and profile == UNSCOPED)


def _stored_model(db: sqlite3.Connection) -> str | None:
    """The model the index was built with, or None before the first build."""
    row = db.execute("select value from meta where key = 'model'").fetchone()
    return str(row[0]) if row else None


def front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    """The `key: value` lines of a front matter, and the index of the first line after it."""
    if lines[:1] != ["---"] or "---" not in lines[1:]:
        return {}, 0
    end = lines.index("---", 1)
    found = {}
    for line in lines[1:end]:
        name, _, value = line.partition(":")
        found[name.strip()] = value.strip()
    return found, end + 1


def _keys(front: dict[str, str]) -> list[str]:
    return [k for name in KEYS for k in listed(front.get(name, ""))]


def parts(lines: list[str], start: int) -> list[Part]:
    """The text from line `start` (0-based) split by its headings, and a long section split
    further at blank lines into parts of about `PART_WORDS` words. Lines are counted from 1."""
    out: list[Part] = []
    levels: dict[int, str] = {}
    body: list[str] = []
    words = 0
    first: int | None = None  # a part points to its heading, or to its first line of text

    def flush() -> None:
        nonlocal words
        text = "\n".join(body).strip()
        if text and first is not None:
            out.append(Part(first + 1, " > ".join(levels[k] for k in sorted(levels)), text))
        body.clear()
        words = 0

    for n in range(start, len(lines)):
        line = lines[n]
        heading = HEADING.match(line)
        if heading:
            flush()
            level = len(heading[1])
            levels = {k: v for k, v in levels.items() if k < level} | {level: heading[2]}
            first = n
        elif not line.strip():
            if words >= PART_WORDS:
                flush()
                first = None
            elif body:
                body.append(line)
        else:
            first = n if first is None else first
            body.append(line)
            words += len(line.split())
    flush()
    return out


def meeting_fields(folder: Path) -> dict[str, str]:
    """The `- key: value` lines of a stored meeting's `meeting.md`, and its title."""
    path = folder / "meeting.md"
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    found = {"title": lines[0].removeprefix("# ").strip()} if lines else {}
    for line in lines[1:]:
        name, sep, value = line.removeprefix("- ").partition(":")
        if line.startswith("- ") and sep:
            found[name.strip()] = value.strip()
    return found


@dataclass(frozen=True)
class _File:
    path: str
    hash: str
    scope: str
    pack: str
    hidden: bool
    title: str
    keys: list[str]
    parts: list[Part]
    unshared: bool = False  # it lists scopes it may not share, so it is private


def read_file(
    kb: Path, path: Path, meetings: dict[Path, dict[str, str]], providers: Providers | None = None
) -> _File:
    """A file with its scope: a note takes `scope`, `index` and its title from its front matter
    and its pack from the folder under `notes/`; a meeting's files take the profile, the pack and
    `index` of its `meeting.md`."""
    data = path.read_bytes()
    lines = data.decode("utf-8", errors="replace").splitlines()
    front, start = front_matter(lines)
    rel = path.relative_to(kb)
    h1 = next((ln[2:].strip() for ln in lines[start:] if ln.startswith("# ")), "")
    title = front.get("title") or h1 or path.stem.replace("-", " ")
    named = front.get("scope", "")
    scope, pack, hidden = file_scope(named, providers or {}), "", front.get("index") == "false"
    unshared = not scope and bool(named.strip("[] \t"))
    if rel.parts[0] == "notes" and len(rel.parts) > 2:
        pack = rel.parts[1]
    elif rel.parts[0] == "meetings":
        if path.parent not in meetings:
            meetings[path.parent] = meeting_fields(path.parent)
        meeting = meetings[path.parent]
        scope, unshared = meeting.get("profile", scope), False
        pack = meeting.get("pack", "")
        hidden = hidden or meeting.get("index") == "false"
        if meeting.get("title") and rel.name != "meeting.md":
            title = f"{meeting['title']}: {h1 or path.stem}"
    found = parts(lines, start) or [Part(start + 1, "", title)]
    return _File(
        str(rel),
        hashlib.sha256(data).hexdigest(),
        scope,
        pack,
        hidden,
        title,
        _keys(front),
        found,
        unshared,
    )


def _head(f: _File, part: Part) -> str:
    """What every part carries in front: the title, the heading path and the file's key words."""
    return "\n".join(x for x in (f.title, part.heading, ", ".join(f.keys)) if x)


def dotted(path: Path, root: Path) -> bool:
    """Whether a folder or file on the way from `root` to `path` is hidden, like `.git`."""
    return any(p.startswith(".") for p in path.relative_to(root).parts)


def _files(kb: Path) -> Iterator[Path]:
    for path in sorted(kb.rglob("*.md")):
        rel = path.relative_to(kb).parts
        if rel[0] not in SKIPPED and not dotted(path, kb):
            yield path


def _unit(vectors: list[list[float]]) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return np.asarray(matrix / np.where(norms == 0, 1, norms), dtype=np.float32)


def path_of(kb: Path) -> Path:
    return kb / INDEX_DIR / DB_NAME


def _connect(kb: Path) -> sqlite3.Connection:
    path = path_of(kb)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def _drop(db: sqlite3.Connection, path: str) -> None:
    ids = [row[0] for row in db.execute("select id from parts where path = ?", (path,))]
    db.executemany("delete from words where rowid = ?", [(i,) for i in ids])
    db.execute("delete from parts where path = ?", (path,))
    db.execute("delete from files where path = ?", (path,))


def update(
    kb: Path, embed: Embed | None = None, model: str = "", providers: Providers | None = None
) -> Report:
    """Index the files whose content changed since the last run, and drop the deleted ones. The
    parts are embedded in batches here, never in a call. Vectors carry the name of their model:
    another model, or none, means every file is indexed again. `providers` decides which scope
    lists hold (`file_scope`); a change of them reaches unchanged files too."""
    db = _connect(kb)
    with db:
        if _stored_model(db) != model:
            db.executescript("delete from words; delete from parts; delete from files;")
            db.execute("insert or replace into meta values ('model', ?)", (model,))
    known = {
        row[0]: row[1:] for row in db.execute("select path, hash, scope, pack, hidden from files")
    }
    meetings: dict[Path, dict[str, str]] = {}
    seen: set[str] = set()
    changed: list[_File] = []
    unchanged = 0
    unshared: list[str] = []
    for path in _files(kb):
        f = read_file(kb, path, meetings, providers)
        seen.add(f.path)
        if f.unshared:
            unshared.append(f.path)
        old = known.get(f.path)
        if old and old[0] == f.hash:
            unchanged += 1
            # `index: false` set in `meeting.md` hides the other files of the meeting too.
            if tuple(old[1:]) != (f.scope, f.pack, int(f.hidden)):
                with db:
                    db.execute(
                        "update files set scope = ?, pack = ?, hidden = ? where path = ?",
                        (f.scope, f.pack, int(f.hidden), f.path),
                    )
            continue
        changed.append(f)
    for n in range(0, len(changed), FILES_PER_BATCH):
        _write(db, changed[n : n + FILES_PER_BATCH], embed)
    removed = [p for p in known if p not in seen]
    with db:
        for p in removed:
            _drop(db, p)
    unscoped = [
        r[0]
        for r in db.execute("select path from files where scope = '' order by path")
        if r[0] not in unshared
    ]
    db.close()
    return Report(len(changed), len(removed), unchanged, model, unscoped, unshared)


def _write(db: sqlite3.Connection, batch: list[_File], embed: Embed | None) -> None:
    rows = [(f, part, f"{_head(f, part)}\n{part.text}") for f in batch for part in f.parts]
    vectors: list[bytes | None] = [None] * len(rows)
    if embed and rows:
        vectors = [v.tobytes() for v in _unit(embed([text for *_, text in rows]))]
    # A batch is written whole only after its embeddings came, so a failed run leaves its files
    # to the next one.
    with db:
        for f in batch:
            _drop(db, f.path)
            db.execute(
                "insert into files values (?, ?, ?, ?, ?)",
                (f.path, f.hash, f.scope, f.pack, int(f.hidden)),
            )
        for (f, part, text), vector in zip(rows, vectors, strict=True):
            cursor = db.execute(
                "insert into parts(path, line, title, heading, text, vector) values (?,?,?,?,?,?)",
                (f.path, part.line, f.title, part.heading, part.text, vector),
            )
            db.execute(
                "insert into words(rowid, stems) values (?, ?)",
                (cursor.lastrowid, " ".join(stems(text))),
            )


def embedding_provider(config: Config) -> ProviderConfig | None:
    """The provider the index is embedded with: the first of the private profile with an
    embedding model. That profile lists local providers only, so no note of any scope leaves
    your own network to be indexed."""
    return next((p for p in config.profile("private").providers if p.embed_model), None)


def no_model_reason(config: Config, model: str) -> str:
    """Why the index's model has no provider."""
    configured = embedding_provider(config)
    now = configured.embed_model if configured else ""
    if not model:
        return "the index was built without embeddings" + (
            f": run `sufler index` to embed it with {now}"
            if now
            else "; give a provider of the private profile an embed_model and run `sufler index`"
        )
    if not now:
        return (
            f"the index was embedded with {model}, and no provider of the private profile has "
            "an embedding model"
        )
    return (
        f"the index was embedded with {model}, the private profile embeds with {now}: "
        "run `sufler index`"
    )


def embeds_on_battery(provider: ProviderConfig | None, machine: Machine) -> bool:
    """Whether the index would be embedded on the laptop's CPU on battery: `sufler index` and the
    hub never do that."""
    return bool(provider and on_battery_cpu(provider.url, machine))


def query_provider(config: Config, model: str) -> ProviderConfig | None:
    """The provider a query to an index of `model` is embedded with, whatever the meeting's
    profile: one of the private profile with that model, so it is local too."""
    if not model:
        return None
    return next((p for p in config.profile("private").providers if p.embed_model == model), None)


def embedder(config: Config, batch: EmbedBatch = embed_batch) -> tuple[str, Embed | None]:
    """The model the index is embedded with, and how; `batch` makes the request."""
    provider = embedding_provider(config)
    if not provider:
        return "", None

    def embed(texts: list[str]) -> list[list[float]]:
        return batch(provider, texts)[0]

    return provider.embed_model, embed


class Index:
    """The index opened for lookups: all vectors sit in one matrix in memory."""

    def __init__(self, kb: Path) -> None:
        self.db = _connect(kb)
        self.model = _stored_model(self.db) or ""
        # Ordered by file and line, so equal scores rank the same after a rebuild.
        rows = self.db.execute(
            "select id, vector, scope, pack, hidden from parts join files using (path) "
            "where vector is not null order by path, line"
        ).fetchall()
        self.ids = np.array([r[0] for r in rows], dtype=np.int64)
        self.matrix = (
            np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
            if rows
            else np.zeros((0, 0), dtype=np.float32)
        )
        self.scopes = np.array([r[2] for r in rows], dtype=str)
        self.packs = np.array([r[3] for r in rows], dtype=str)
        self.shown = np.array([not r[4] for r in rows], dtype=bool)
        self.size = self.db.execute("select count(*) from parts").fetchone()[0]

    def close(self) -> None:
        self.db.close()

    def _scope(self, scope: str, pack: str) -> tuple[str, list[str]]:
        """Scope first: hidden files, other scopes and other packs' notes are left out before
        ranking. A file with no scope is private; a file with no pack is in every pack."""
        where, args = ["files.hidden = 0"], []
        if scope:
            # A file may list several scopes, `company,interview`.
            where.append("(instr(',' || files.scope || ',', ?) > 0 or files.scope = ?)")
            args += [f",{scope},", "" if scope == UNSCOPED else scope]
        if pack:
            where.append("files.pack in (?, '')")
            args.append(pack)
        return " and ".join(where), args

    def _words(self, query: str, where: str, args: list[str]) -> list[int]:
        terms = list(dict.fromkeys(stems(query)))
        if not terms:
            return []
        # A word in more than half of the parts weighs next to nothing in bm25, yet ranking
        # every part it is in takes most of a lookup; it is left out when rarer words remain.
        marks = ",".join("?" * len(terms))
        counts = dict(
            self.db.execute(f"select term, doc from vocab where term in ({marks})", terms)
        )
        rare = [t for t in terms if counts.get(t, 0) * 2 <= self.size]
        match = " OR ".join(f'"{t}"' for t in rare or terms)
        rows = self.db.execute(
            "select parts.id from words join parts on parts.id = words.rowid "
            f"join files on files.path = parts.path where words match ? and {where} "
            "order by words.rank, parts.path, parts.line limit ?",
            [match, *args, CANDIDATES],
        )
        return [r[0] for r in rows]

    def _meaning(self, vector: list[float], scope: str, pack: str) -> list[int]:
        if not len(self.ids) or len(vector) != self.matrix.shape[1]:
            return []
        mask = self.shown.copy()
        if scope:
            seen = [s for s in np.unique(self.scopes) if in_scope(str(s), scope)]
            mask &= np.isin(self.scopes, seen)
        if pack:
            mask &= (self.packs == pack) | (self.packs == "")
        scores = (self.matrix @ _unit([vector])[0])[mask]
        order = np.argsort(-scores, kind="stable")[:CANDIDATES]
        return [int(i) for i in self.ids[mask][order]]

    def search(
        self,
        query: str,
        vector: list[float] | None = None,
        scope: str = "",
        pack: str = "",
        limit: int = 10,
    ) -> list[Hit]:
        """Full text rank and vector rank merged by reciprocal rank fusion. `vector` is the query
        embedded with `self.model`; without it only full text ranks."""
        where, args = self._scope(scope, pack)
        fused: dict[int, float] = {}
        ranked = [self._words(query, where, args)]
        if vector is not None:
            ranked.append(self._meaning(vector, scope, pack))
        for ids in ranked:
            for rank, i in enumerate(ids, 1):
                fused[i] = fused.get(i, 0.0) + 1 / (RRF_K + rank)
        if not fused:
            return []
        marks = ",".join("?" * len(fused))
        rows = self.db.execute(
            f"select id, path, line, title, heading, text, vector from parts where id in ({marks})",
            list(fused),
        ).fetchall()
        query_unit = _unit([vector])[0] if vector is not None else None
        hits = [
            Hit(
                path,
                line,
                title,
                heading,
                " ".join(text.split())[:SNIPPET],
                fused[i],
                _close(query_unit, blob),
            )
            for i, path, line, title, heading, text, blob in rows
        ]
        return sorted(hits, key=lambda h: (-h.score, h.path, h.line))[:limit]

    def vector_of(self, path: str) -> list[float] | None:
        """A file's vector from the index, so a tile made of it is not embedded in a call: the
        mean of its parts, normalised."""
        rows = self.db.execute(
            "select vector from parts where path = ? and vector is not null", (path,)
        ).fetchall()
        if not rows:
            return None
        mean = np.vstack([np.frombuffer(r[0], dtype=np.float32) for r in rows]).mean(axis=0)
        return [float(x) for x in _unit([mean.tolist()])[0]]


def _close(query: np.ndarray | None, blob: bytes | None) -> float:
    if query is None or blob is None:
        return 0.0
    part = np.frombuffer(blob, dtype=np.float32)
    return float(part @ query) if part.shape == query.shape else 0.0

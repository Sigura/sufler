"""`sufler add <path>`: the files under a path, copied into `notes/<pack>/` with front matter.
Scan and propose here, the review is the caller's, and `write` adds the reviewed rows through
`KB.add`, so the scope is checked there."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import KB, index

SUFFIXES = (".md", ".markdown", ".txt")
PROPOSE_CHARS = 4000

# (file name, its text) -> a title, tags and aliases, or None when no proposal came.
Propose = Callable[[str, str], "dict[str, object] | None"]


@dataclass
class Row:
    source: Path
    target: str  # where the copy goes, relative to the knowledge base
    hash: str  # of the original file
    state: str  # new, changed or skipped
    why: str = ""
    text: str = ""
    title: str = ""
    tags: list[str] = field(default_factory=list)
    tags_auto: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    hidden: bool = False
    front: dict[str, str] = field(default_factory=dict)  # of the copy written before


def _listed(value: str) -> list[str]:
    return [k.strip(" \t'\"") for k in value.strip().strip("[]").split(",") if k.strip(" \t'\"")]


def _list(items: list[str]) -> str:
    return f"[{', '.join(items)}]" if items else ""


def _body(text: str) -> str:
    """The text after the front matter, as written."""
    lines = text.splitlines(keepends=True)
    start = index._front([ln.rstrip("\r\n") for ln in lines])[1]
    return "".join(lines[start:])


def _title(name: str, text: str) -> str:
    lines = text.splitlines()
    front, start = index._front(lines)
    h1 = next((ln[2:].strip() for ln in lines[start:] if ln.startswith("# ")), "")
    return front.get("title") or h1 or Path(name).stem.replace("-", " ").replace("_", " ")


def scan(kb: KB, path: Path, pack: str) -> list[Row]:
    """One row per file under `path`. A file copied before is matched by its `source`: unchanged
    it is skipped, changed it replaces its copy. A new file whose content is already in the
    knowledge base is skipped too."""
    path = path.resolve()
    found = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    found = [p for p in found if not any(x.startswith(".") for x in p.relative_to(path).parts)]
    notes = kb._docs("notes")
    mine = [d for d in notes if d.path.startswith(f"notes/{pack}/")]
    copies = {d.front["source"]: d for d in mine if d.front.get("source")}
    held = {d.front["source_hash"] for d in notes if d.front.get("source_hash")}
    held |= {hashlib.sha256(_body(d.text).encode()).hexdigest() for d in notes}
    taken = {d.path for d in mine}
    rows: list[Row] = []
    for file in found:
        data = file.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        copy = copies.get(str(file))
        if file.suffix.lower() == ".pdf":
            rows.append(Row(file, "", digest, "skipped", "PDF: reading PDF text is not built yet"))
        elif file.suffix.lower() not in SUFFIXES:
            continue
        elif copy and copy.front.get("source_hash") == digest:
            rows.append(Row(file, copy.path, digest, "skipped", "unchanged since the last add"))
        elif copy:
            text = data.decode("utf-8", errors="replace")
            rows.append(Row(file, copy.path, digest, "changed", text=text, front=copy.front))
        elif digest in held:
            rows.append(Row(file, "", digest, "skipped", "already in the knowledge base"))
        else:
            rel = Path(file.name) if file == path else file.relative_to(path)
            target = (Path("notes") / pack / rel).with_suffix(".md")
            n = 2
            while target.as_posix() in taken or (kb.root / target).exists():
                target = target.with_stem(f"{rel.stem}-{n}")
                n += 1
            taken.add(target.as_posix())
            held.add(digest)
            text = data.decode("utf-8", errors="replace")
            rows.append(
                Row(
                    file, target.as_posix(), digest, "new", text=text, title=_title(file.name, text)
                )
            )
    return rows


def propose(rows: list[Row], ask: Propose | None) -> None:
    """A title, `tags_auto` and aliases for each new file. `ask` is a local model; the caller
    makes sure of that, since the scope of the text is not known yet."""
    for row in rows:
        if row.state != "new" or ask is None:
            continue
        found = ask(row.source.name, row.text[:PROPOSE_CHARS]) or {}
        title = found.get("title")
        if isinstance(title, str) and title.strip():
            row.title = title.strip()
        for name in ("tags_auto", "aliases"):
            value = found.get("tags" if name == "tags_auto" else name)
            if isinstance(value, list):
                setattr(row, name, [str(v).strip() for v in value if str(v).strip()])


def note(row: Row, scope: str, pack: str) -> str:
    """The copy: front matter, then the original text unchanged. A changed file keeps the front
    matter of its copy, with your tags and aliases; only its hash is new."""
    if row.state == "changed":
        front = row.front | {"scope": scope, "source_hash": row.hash}
    else:
        front = {
            "title": row.title,
            "scope": scope,
            "pack": pack,
            "tags": _list(row.tags),
            "tags_auto": _list(row.tags_auto),
            "aliases": _list(row.aliases),
            "source": str(row.source),
            "source_hash": row.hash,
        }
    own = index._front(row.text.splitlines())[0]
    merged = own | {k: v for k, v in front.items() if v}
    if row.hidden:
        merged["index"] = "false"
    head = "\n".join(f"{k}: {v}" for k, v in merged.items())
    return f"---\n{head}\n---\n{_body(row.text) if own else row.text}"


def tagged(row: Row) -> bool:
    keys = (row.front.get(k, "") for k in ("tags", "tags_auto", "aliases"))
    return bool(row.tags or row.tags_auto or row.aliases or any(_listed(k) for k in keys))


def write(kb: KB, rows: list[Row]) -> None:
    for row in rows:
        if row.state in ("new", "changed"):
            kb.add(row.target, note(row, kb.scope.profile, kb.scope.pack))

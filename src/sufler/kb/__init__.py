"""The knowledge base: a folder of Markdown files with the search index beside them. Everything
else reaches it through three operations, `search`, `read` and `add`, on a `KB` opened with a
scope; the scope is checked inside each of them, whoever calls. Nothing here imports the hub or
the meeting code, so a tool server can serve the same operations later."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from . import index
from .index import (
    Embed,
    Hit,
    Providers,
    Report,
    embedder,
    embedding_provider,
    embeds_on_battery,
    providers_of,
    query_provider,
    update,
)

__all__ = [
    "KB",
    "PACK_NAME",
    "Doc",
    "Embed",
    "Hit",
    "OutOfScope",
    "Providers",
    "Report",
    "Scope",
    "embedder",
    "embedding_provider",
    "embeds_on_battery",
    "providers_of",
    "query_provider",
    "scope_for",
    "update",
    "write_whole",
]

PACK_NAME = re.compile(r"^[\w-]+$")

# The mode a plain `write_text` would give a new file; a temporary file starts as 0600. A file
# written again keeps its own mode.
_UMASK = os.umask(0)
os.umask(_UMASK)


class OutOfScope(ValueError):
    pass


@dataclass(frozen=True)
class Scope:
    """The profile and the pack a caller works in; empty means any. A file with no scope of its
    own is private; one with no pack is in every pack."""

    profile: str = ""
    pack: str = ""
    # The providers of each profile, for a note that lists more than one scope (`file_scope`).
    providers: Providers = field(default_factory=dict, compare=False, repr=False)

    def holds(self, scope: str, pack: str) -> bool:
        return index.in_scope(scope, self.profile) and (not self.pack or pack in ("", self.pack))


def scope_for(config: Config, profile: str, pack: str = "") -> Scope:
    return Scope(profile, pack, providers_of(config))


@dataclass(frozen=True)
class Doc:
    path: str  # relative to the knowledge base
    title: str
    keys: list[str]  # tags, aliases and tags_auto of the front matter
    front: dict[str, str]
    text: str  # the file as it is written
    body: int  # the first line after the front matter, counted from 0
    mtime: float
    hidden: bool  # `index: false`; only `add` sees such files, to keep one copy of a file
    vector: list[float] | None  # the mean of the file's parts, once a lookup opened the index


def write_whole(path: Path, text: str) -> None:
    """Written to a temporary file beside it, then renamed over it, so another writer or a
    reader never sees half a file. The temporary name starts with a dot, which the index skips."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        mode = path.stat().st_mode & 0o7777 if path.exists() else 0o666 & ~_UMASK
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class KB:
    """The knowledge base at `root`, seen through `scope`. The index is opened at the first
    lookup, if it was built; nothing here builds it."""

    def __init__(self, root: Path, scope: Scope | None = None) -> None:
        self.root = root
        self.scope = scope or Scope()
        self._index: index.Index | None = None
        self._opened = False

    @property
    def indexed(self) -> bool:
        return index.path_of(self.root).is_file()

    def _open(self) -> index.Index | None:
        if not self._opened:
            self._opened = True
            if index.path_of(self.root).is_file():
                self._index = index.Index(self.root)
        return self._index

    @property
    def model(self) -> str:
        """The model the index's vectors were made with; a query vector must come from it."""
        found = self._open()
        return found.model if found else ""

    def close(self) -> None:
        if self._index:
            self._index.close()
        self._index, self._opened = None, False

    def search(self, query: str, vector: list[float] | None = None, limit: int = 10) -> list[Hit]:
        """Parts ranked by full text and by `vector`, scope first; each hit has file and line."""
        found = self._open()
        if not found:
            return []
        return found.search(query, vector, self.scope.profile, self.scope.pack, limit)

    def read(self, path: str, limit: int = 0) -> list[Doc]:
        """The file at `path`, or the Markdown files under the folder at `path`, newest first, at
        most `limit` of them when it is set. Files outside the scope and files marked
        `index: false` are left out."""
        return self._docs(path, hidden=False, limit=limit)

    def add(self, path: str, text: str) -> None:
        """Writes one note whole. Refused out of scope: a path outside `notes/`, a note of another
        pack, a note whose front matter names another scope (or none, outside a private one), or
        a file there that belongs to another scope."""
        target = self._inside(path)
        rel = target.relative_to(self.root.resolve()).parts if target else ()
        if not target or len(rel) < 3 or rel[0] != "notes" or target.suffix != ".md":
            raise OutOfScope(f"{path}: notes are added as notes/<pack>/<name>.md")
        named = index._front(text.splitlines())[0].get("scope", "")
        scope = index.file_scope(named, self.scope.providers)
        if (self.scope.pack and rel[1] != self.scope.pack) or (
            not index.in_scope(scope, self.scope.profile)
        ):
            raise OutOfScope(f"{path}: outside {self.scope}")
        if target.exists() and not self._docs(path):
            raise OutOfScope(f"{path}: the file there belongs to another scope")
        write_whole(target, text)

    def _inside(self, path: str) -> Path | None:
        root = self.root.resolve()
        found = (root / path).resolve()
        if not found.is_relative_to(root):
            return None
        if any(p.startswith(".") for p in found.relative_to(root).parts):
            return None
        return found

    def _docs(self, path: str, hidden: bool = True, limit: int = 0) -> list[Doc]:
        found = self._inside(path)
        if found is None:
            return []
        root = self.root.resolve()
        if found.is_dir():
            files = sorted(found.rglob("*.md"), key=lambda p: (-p.stat().st_mtime, p))
            files = [
                p for p in files if not any(x.startswith(".") for x in p.relative_to(root).parts)
            ]
        else:
            files = [found] if found.is_file() else []
        meetings: dict[Path, dict[str, str]] = {}
        out = []
        for file in files:
            f = index._read(root, file, meetings, self.scope.providers)
            if not self.scope.holds(f.scope, f.pack) or (f.hidden and not hidden):
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
            front, start = index._front(text.splitlines())
            # The vectors come from an index a lookup opened; reading alone never loads them all.
            store = self._index
            out.append(
                Doc(
                    f.path,
                    f.title,
                    f.keys,
                    front,
                    text,
                    start,
                    file.stat().st_mtime,
                    f.hidden,
                    store.vector_of(f.path) if store else None,
                )
            )
            if len(out) == limit:
                break
        return out

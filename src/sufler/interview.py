"""Interview packs: the types of interview, and the skills and terms each pack holds."""

from __future__ import annotations

from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from .kb import PACK_NAME

DEFAULT_PACK = "data-scientist"


def _pack_folders(kb: Path) -> list[Traversable]:
    """Packs that come with Sufler, then yours; one of yours replaces a built-in one of its name."""
    return [resources.files("sufler") / "packs", kb / "packs"]


def _pack(kb: Path, name: str) -> Traversable | None:
    if not PACK_NAME.match(name):
        return None
    found = None
    for root in _pack_folders(kb):
        if (root / name / "PACK.md").is_file():
            found = root / name
    return found


def packs(kb: Path) -> dict[str, str]:
    """The interview types: pack folder name -> the heading of its `PACK.md`."""
    found: dict[str, str] = {}
    for root in _pack_folders(kb):
        if not root.is_dir():
            continue
        for folder in sorted(root.iterdir(), key=lambda f: f.name):
            pack = folder / "PACK.md"
            if PACK_NAME.match(folder.name) and pack.is_file():
                first = pack.read_text(encoding="utf-8").splitlines()[:1]
                found[folder.name] = first[0].removeprefix("# ").strip() if first else folder.name
    return found


def skills(kb: Path, pack: str) -> list[dict[str, str]]:
    """The skill list for the outline keeper: each skill's name and the first line of its
    `SKILL.md`, which says when it applies. The rest of the file is never sent to the keeper."""
    folder = _pack(kb, pack)
    if folder is None or not (folder / "skills").is_dir():
        return []
    out = []
    for skill in sorted((folder / "skills").iterdir(), key=lambda f: f.name):
        path = skill / "SKILL.md"
        if path.is_file():
            out.append({"name": skill.name, "when": next(iter(_lines(path)), "")})
    return out


def terms(kb: Path, pack: str) -> list[str]:
    """The names and product words of the pack's `terms.txt`, one per line, for speech to text."""
    folder = _pack(kb, pack)
    if folder is None or not (folder / "terms.txt").is_file():
        return []
    return _lines(folder / "terms.txt")


def _lines(path: Traversable) -> list[str]:
    """The lines of a file that hold text, stripped."""
    lines = (ln.strip() for ln in path.read_text(encoding="utf-8").splitlines())
    return [ln for ln in lines if ln]

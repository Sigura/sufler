"""`sufler add <path>`: the files under a path, copied into `notes/<pack>/` with front matter.
Scan and propose here, the review is the caller's, and `write` adds the reviewed rows through
`KB.add`, so the scope is checked there."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import KB, index

SUFFIXES = (".md", ".markdown", ".txt")
PROPOSE_CHARS = 4000
PDF_EXTRA = "needs the PDF extra: uv sync --extra pdf"
NO_HEADINGS = "no headings in the PDF: added as one file"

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


def _list(items: list[str]) -> str:
    return f"[{', '.join(items)}]" if items else ""


def _body(text: str) -> str:
    """The text after the front matter, as written."""
    lines = text.splitlines(keepends=True)
    start = index._front([ln.rstrip("\r\n") for ln in lines])[1]
    return "".join(lines[start:])


def _title(name: str, text: str, any_heading: bool = False) -> str:
    """The front matter's title, the first `# ` heading, or the file's name. docling writes every
    heading of a PDF as `##`, so for a PDF the first heading of any level is its title."""
    lines = text.splitlines()
    front, start = index._front(lines)
    mark = "#" if any_heading else "# "
    h1 = next((ln.lstrip("#").strip() for ln in lines[start:] if ln.startswith(mark)), "")
    return front.get("title") or h1 or Path(name).stem.replace("-", " ").replace("_", " ")


_converter: Any = None
_converted: dict[str, tuple[str | None, str]] = {}


def pdf_markdown(file: Path, digest: str) -> tuple[str | None, str]:
    """A PDF as Markdown, or None and why not. docling is an optional extra and fetches its
    layout and table models on the first PDF. A PDF is converted once per run, since a review
    that changes the scope scans again. A page it could not read fails the whole file, so a
    PDF is never added half."""
    if digest in _converted:
        return _converted[digest]
    global _converter
    if _converter is None:
        try:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption
        except ImportError:
            return None, PDF_EXTRA
        # No OCR: a scanned PDF is out of scope, and OCR would fetch more models.
        options = PdfPipelineOptions(do_ocr=False)
        _converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
        )
    from docling.datamodel.base_models import ConversionStatus

    try:
        result = _converter.convert(file, raises_on_error=False)
    except (OSError, RuntimeError) as exc:
        # docling fetches its models from Hugging Face on first use; a failed fetch is one of
        # these two.
        return None, f"docling could not load its models: {exc}"
    if result.status != ConversionStatus.SUCCESS:
        errors = "; ".join(e.error_message for e in result.errors) or str(result.status.value)
        found: tuple[str | None, str] = (None, f"not readable: {errors}"[:300])
    else:
        text = result.document.export_to_markdown()
        if not text.strip():
            found = (None, "no text layer (a scanned PDF?): not read")
        else:
            has_heading = any(ln.startswith("#") for ln in text.splitlines())
            found = (
                text if text.endswith("\n") else text + "\n",
                "" if has_heading else NO_HEADINGS,
            )
    _converted[digest] = found
    return found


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
        pdf = file.suffix.lower() == ".pdf"
        if not pdf and file.suffix.lower() not in SUFFIXES:
            continue
        if copy and copy.front.get("source_hash") == digest:
            rows.append(Row(file, copy.path, digest, "skipped", "unchanged since the last add"))
            continue
        if digest in held and not copy:
            rows.append(Row(file, "", digest, "skipped", "already in the knowledge base"))
            continue
        read = pdf_markdown(file, digest) if pdf else (data.decode("utf-8", errors="replace"), "")
        text, why = read
        if text is None:
            rows.append(Row(file, copy.path if copy else "", digest, "skipped", why))
        elif copy:
            rows.append(
                Row(file, copy.path, digest, "changed", why=why, text=text, front=copy.front)
            )
        else:
            rel = Path(file.name) if file == path else file.relative_to(path)
            target = (Path("notes") / pack / rel).with_suffix(".md")
            n = 2
            while target.as_posix() in taken or (kb.root / target).exists():
                target = target.with_stem(f"{rel.stem}-{n}")
                n += 1
            taken.add(target.as_posix())
            held.add(digest)
            rows.append(
                Row(
                    file,
                    target.as_posix(),
                    digest,
                    "new",
                    why=why,
                    text=text,
                    title=_title(file.name, text, any_heading=pdf),
                )
            )
    return rows


DROPPED = "dropped in the review"


def carry(reviewed: list[Row], rows: list[Row]) -> list[Row]:
    """`rows`, scanned again for the scope the review chose, with what you set in the review.
    Which files are new, changed or skipped comes from the copies that scope holds."""
    by_source = {r.source: r for r in reviewed}
    for row in rows:
        old = by_source.get(row.source)
        if not old:
            continue
        row.hidden = old.hidden
        if row.state == "new":
            row.title, row.tags, row.tags_auto, row.aliases = (
                old.title,
                old.tags,
                old.tags_auto,
                old.aliases,
            )
        if old.why == DROPPED:
            row.state, row.why = "skipped", DROPPED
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
    return bool(row.tags or row.tags_auto or row.aliases or any(index.listed(k) for k in keys))


def write(kb: KB, rows: list[Row]) -> None:
    for row in rows:
        if row.state in ("new", "changed"):
            kb.add(row.target, note(row, kb.scope.profile, kb.scope.pack))

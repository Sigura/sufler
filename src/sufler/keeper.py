"""Boundary flags, the outline keeper, the compactor and the details sub agent: what the models
are asked, and the rules that turn their replies into `outline`, `mark`, `compact` and `details`
events."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from .events import Event, since
from .outline import MAX_LEVEL, Outline, Section

MARKS = {"question_to_me", "task_for_me", "decision", "coding", "design"}
TO_ME = {"question_to_me", "task_for_me"}
# Marks that open a card; a question to you opens a large one.
OPENS = {"question_to_me": "large", "task_for_me": "card", "design": "card"}
TILE_WORDS = 8
SILENCE_S = 8
TITLE_WORDS = 6
MIN_PHRASES = 2
SHIFT_WINDOW = 5
# A starting value: to be tuned on the marked boundaries of `meet-30` (sec-01).
SHIFT_BELOW = 0.5
# A phrase this close to a tile is about its subject. A starting value: to be tuned on the
# touched subjects of `subjects-30` (pack-04).
CLOSE_ABOVE = 0.6
# The closeness of a tile tied to the open section is multiplied by this before it is compared
# with CLOSE_ABOVE. A starting value: to be tuned with CLOSE_ABOVE on `subjects-30`.
OPEN_SECTION_BOOST = 1.2
CUES = re.compile(
    r"\b(next topic|another question|let'?s move on|moving on|next (item|point|question)"
    r"|следующ(ий|ая|ее|ему|ей) (вопрос|тем|пункт)\w*|идём дальше|идем дальше|двигаемся дальше"
    r"|перейд[её]м к|друг(ой|ая) (вопрос|тема))",
    re.I,
)

KEEPER_PROMPT = f"""You keep the outline of a live meeting. You get the outline (titles only), \
the last phrases, and a flag when a boundary is possible. Return one JSON object and nothing else:
{{"op": "append" | "new" | "sub" | "back", "title": "...", "id": 0, "from": 0, "marks": []}}
- append: the new phrases belong to the open section.
- new: open a section. sub: open a subsection under the open section. Both need "title", at \
most {TITLE_WORDS} words, in the language of the talk.
- back: return to an earlier section, or open an agenda item, named by "id". Use it instead of \
a new section whenever the outline already has the topic.
- "from" is the id of the first phrase of the section you open; only phrases marked "new".
- When "untitled" is true the open section has no title yet: answer "new" with a title to name it.
- Open a section only on a real change of topic. One topic for a long time means "append".
- "marks" lists phrases marked "new": {{"phrase": id, "mark": name}} with name one of \
question_to_me, task_for_me, decision, coding, design. question_to_me and task_for_me \
are only for what others ask of "me". A \
question_to_me may carry "skill": the "name" of one of the listed "skills", picked by its "when".
- "tiles" lists subjects in phrases marked "new" that none of the listed "tiles" covers: \
{{"phrase": id, "title": "...", "keys": ["..."]}}. Always one for each phrase you mark \
question_to_me, task_for_me or design; otherwise only a subject the talk is likely to come \
back to. "title" names the subject in your own words, at most {TILE_WORDS} words, in the \
language of the talk. "keys" are 1 to 3 words or short terms for the subject, copied from that \
phrase exactly as said."""

COMPACT_PROMPT = """You get the phrases of one closed section of a meeting. Return one JSON \
object and nothing else: {"lines": ["...", "..."], "facts": [{"phrase": id, "text": "..."}]}
- "lines": at most 2 short lines that say what the section was about.
- "facts": the exact numbers, names, dates and decisions said. "text" is copied from that \
phrase word for word, as short as it can be and still be understood. Never reword or round."""

DETAILS_PROMPT = """You explain one subject of a live meeting to a person in it who may have to \
talk about it in a minute. You get the subject, the text of their own note on it when there is \
one, the phrases where it came up, and a numbered list of documents. Return one JSON object and \
nothing else: {{"explain": "...", "example": "...", "diagram": "", "sources": [1]}}
- explain: the subject in plain words, at most 3 short sentences. When there is a note, write \
from the note first and keep its numbers, names and formulas exactly as written.
- example: one short concrete example, at most 2 sentences; "" when none fits.
- diagram: Mermaid source (flowchart, sequenceDiagram or a small table-like graph) only when a \
flow, a sequence or a comparison of parts reads faster as a picture than as words; at most 12 \
nodes, short labels, no links, no click lines, no styles; "" in every other case, which is most.
- sources: the numbers of the listed documents you used, and nothing else.
- Write in the language with the code "{read}"."""
DIAGRAM_CHARS = 1500
TITLE_PROMPT = """You get the compact forms of the sections of a meeting: title, lines and \
exact facts. Name the meeting in at most {words} words, in the language of the talk, by what it \
was about. Output the title only."""
TITLE_FROM_TALK_WORDS = 6
NOTE_CHARS = 6000
SAID_PHRASES = 5

ORDER_PROMPT = """You order the tiles gathered around one subject of a live meeting. You get \
the subject, the titles of the open section, the last phrases, and the related tiles with their \
ids. Return one JSON object and nothing else: {"order": ["id", "..."]}
- "order" lists the ids of the related tiles, the one most useful next to the subject first.
- Use only the ids you got."""


def cosine(a: list[float], b: list[float]) -> float:
    """Closeness of two vectors of one model; 0 for vectors of another length or no length."""
    if len(a) != len(b):
        return 0.0
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


def shift(recent: list[list[float]], vector: list[float]) -> bool:
    """Whether a phrase is far from the mean of the phrases before it. Vectors of another
    length came from another model and are left out."""
    same = [v for v in recent[-SHIFT_WINDOW:] if len(v) == len(vector)]
    if len(same) < SHIFT_WINDOW:
        return False
    mean = [sum(xs) / len(same) for xs in zip(*same, strict=True)]
    return any(mean) and any(vector) and cosine(mean, vector) < SHIFT_BELOW


def flag(previous: Event | None, phrase: Event) -> str | None:
    """A possible boundary before this phrase. It never changes the outline by itself."""
    if CUES.search(phrase["text"]):
        return "cue"
    # The two streams' phrases can arrive a little out of order: a step back is not a silence.
    if previous and since(previous["t"], phrase["t"]) > SILENCE_S:
        return "silence"
    return None


def parse_json(reply: str) -> dict[str, Any] | None:
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        value = json.loads(reply[start : end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def keeper_material(
    outline: Outline,
    phrases: list[Event],
    new: set[int],
    flagged: str | None,
    tiles: list[str] | None = None,
    skills: list[dict[str, str]] | None = None,
) -> str:
    current = outline.current
    return json.dumps(
        {
            "skills": skills or [],
            "outline": [
                {k: s[k] for k in ("id", "title", "level", "open")} | {"talked": not s["grey"]}
                for s in outline.view()
            ],
            "untitled": bool(current and current.untitled),
            "tiles": tiles or [],
            "flag": flagged,
            "phrases": [
                {
                    "id": p["id"],
                    "speaker": p["speaker"],
                    "name": p["name"],
                    "text": p["text"],
                    "new": p["id"] in new,
                }
                for p in phrases
            ],
        },
        ensure_ascii=False,
    )


def _title(reply: dict[str, Any]) -> str:
    return " ".join(str(reply.get("title") or "").split()[:TITLE_WORDS])


def _leave(outline: Outline, start: int, target: int) -> tuple[list[Any], list[Any]]:
    """A section left with fewer than MIN_PHRASES phrases is merged into the one before it,
    or, when it was the first, into the one that follows. The events go before and after
    the event that opens the target."""
    current, previous = outline.current, outline.previous()
    if not current or current.forced:
        return [], []
    if len([p for p in current.phrases if p < start]) >= MIN_PHRASES:
        return [], []
    if previous and previous.id != target:
        return [{"op": "merge", "id": current.id, "into": previous.id}], []
    return [], [{"op": "merge", "id": current.id, "into": target}]


def decide(
    outline: Outline, reply: dict[str, Any], batch: list[int], default_from: int, held: bool
) -> list[dict[str, Any]]:
    """The `outline` events for one keeper reply. `held` is set for a few phrases after
    `New section` and `Undo section`, when the model may only name the open section."""
    current = outline.current
    if not current:
        return []
    op, title = reply.get("op"), _title(reply)
    if current.untitled:
        if op in ("new", "sub") and title:
            return [{"op": "title", "id": current.id, "title": title}]
        return []
    if held or op not in ("new", "sub", "back"):
        return []
    asked = reply.get("from")
    start = asked if isinstance(asked, int) and asked in batch else default_from
    if op == "back":
        wanted = reply.get("id")
        target = outline.sections.get(wanted) if isinstance(wanted, int) else None
        if not target or target is current:
            return []
        before, after = _leave(outline, start, target.id)
        return [*before, {"op": "back", "id": target.id, "from": start}, *after]
    if not title:
        return []
    new_id = outline.next_id()
    if op == "new":
        before, after = _leave(outline, start, new_id)
        return [*before, {"op": "new", "id": new_id, "title": title, "from": start}, *after]
    parent: Section = current
    if parent.level >= MAX_LEVEL and parent.parent is not None:
        parent = outline.sections[parent.parent]
    return [{"op": "sub", "id": new_id, "title": title, "parent": parent.id, "from": start}]


def _by_id(phrases: dict[int, Event], phrase_id: object) -> Event | None:
    return phrases.get(phrase_id) if isinstance(phrase_id, int) else None


def marks(reply: dict[str, Any], batch: dict[int, Event], skills: set[str]) -> list[dict[str, Any]]:
    """A skill that is not in the pack's list is dropped; the mark stays."""
    out: list[dict[str, Any]] = []
    listed = reply.get("marks")
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict):
            continue
        phrase, mark = _by_id(batch, item.get("phrase")), item.get("mark")
        if not phrase or mark not in MARKS:
            continue
        # What you asked yourself is never a question to you.
        if mark in TO_ME and phrase["speaker"] == "me":
            continue
        event = {"phrase": phrase["id"], "mark": mark}
        if mark == "question_to_me" and item.get("skill") in skills:
            event["skill"] = item["skill"]
        out.append(event)
    return out


def talk_tiles(
    reply: dict[str, Any], batch: dict[int, Event], marks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Subjects the keeper found in the new phrases, as tiles. A key word that was not said in
    its phrase is dropped, and a subject left with none is no tile: later phrases could never
    give it a signal. The size comes from the marks of the phrase."""
    out: list[dict[str, Any]] = []
    listed = reply.get("tiles")
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict):
            continue
        phrase, title = _by_id(batch, item.get("phrase")), item.get("title")
        if not phrase or not isinstance(title, str) or not title.strip():
            continue
        raw = item.get("keys")
        keys = [
            k.strip()
            for k in (raw if isinstance(raw, list) else [])
            if isinstance(k, str)
            and k.strip()
            and said_in(k.strip().lower(), phrase["text"].lower())
        ]
        if not keys:
            continue
        mine = [m["mark"] for m in marks if m["phrase"] == phrase["id"]]
        sizes = [OPENS[m] for m in mine if m in OPENS]
        size = "large" if "large" in sizes else "card" if sizes else "sticker"
        title = " ".join(title.split()[:TILE_WORDS])
        out.append({"phrase": phrase["id"], "title": title, "keys": keys[:3], "size": size})
    return out


def details_material(
    tile: Event, note: str, said: list[Event], documents: list[dict[str, str]]
) -> str:
    subject = {k: tile.get(k) for k in ("title", "line", "points", "keys")}
    return json.dumps(
        {
            "subject": subject,
            "note": note[:NOTE_CHARS],
            "said": [{"name": p["name"], "text": p["text"]} for p in said[-SAID_PHRASES:]],
            "documents": [{"id": n, **d} for n, d in enumerate(documents, 1)],
        },
        ensure_ascii=False,
    )


def details(reply: dict[str, Any], documents: list[dict[str, str]]) -> dict[str, Any] | None:
    """Level 2 of a tile. A source is only a listed document: a link the model made up is
    worse than none."""
    explain, example = reply.get("explain"), reply.get("example")
    if not isinstance(explain, str) or not explain.strip():
        return None
    raw = reply.get("sources")
    picked = [n for n in (raw if isinstance(raw, list) else []) if isinstance(n, int)]
    sources = [documents[n - 1] for n in dict.fromkeys(picked) if 0 < n <= len(documents)]
    found = {
        "explain": explain.strip(),
        "example": example.strip() if isinstance(example, str) else "",
        "sources": sources,
    }
    diagram = reply.get("diagram")
    if isinstance(diagram, str) and diagram.strip() and len(diagram) <= DIAGRAM_CHARS:
        # A %% line can carry a directive that changes the renderer's settings.
        lines = [
            line for line in diagram.strip().splitlines() if not line.lstrip().startswith("%%")
        ]
        found["diagram"] = "\n".join(lines)
    return found


def order_material(tile: Event, context: str, said: list[Event], related: list[Event]) -> str:
    return json.dumps(
        {
            "subject": {k: tile.get(k) for k in ("title", "line", "keys")},
            "section": context,
            "said": [{"name": p["name"], "text": p["text"]} for p in said[-SAID_PHRASES:]],
            "related": [{k: t.get(k) for k in ("id", "title", "line")} for t in related],
        },
        ensure_ascii=False,
    )


def order(reply: dict[str, Any], related: list[str]) -> list[str]:
    """The related tiles in the model's order; an id it made up is dropped, and one it left out
    keeps its place after the ones it ordered."""
    raw = reply.get("order")
    picked = [i for i in (raw if isinstance(raw, list) else []) if i in related]
    ordered = list(dict.fromkeys(picked))
    return ordered + [i for i in related if i not in ordered]


EXPLAIN_START = re.compile(r'"explain"\s*:\s*"')
HEX = re.compile(r"[0-9a-fA-F]{4}")
ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def explain_so_far(raw: str) -> str:
    """The `explain` text of a details reply still arriving, as far as it can be read: an escape
    cut off at the end waits for the next piece."""
    start = EXPLAIN_START.search(raw)
    if not start:
        return ""
    out: list[str] = []
    i = start.end()
    while i < len(raw) and raw[i] != '"':
        if raw[i] != "\\":
            out.append(raw[i])
            i += 1
        elif raw[i + 1 : i + 2] == "u":
            code = raw[i + 2 : i + 6]
            if len(code) < 4 or not HEX.fullmatch(code):
                break
            n, i = int(code, 16), i + 6
            # A character outside the basic plane comes as two escapes.
            if 0xD800 <= n < 0xDC00:
                low = raw[i : i + 6]
                if not HEX.fullmatch(low[2:]) or len(low) < 6:
                    break
                n, i = 0x10000 + ((n - 0xD800) << 10) + (int(low[2:], 16) - 0xDC00), i + 6
            out.append(chr(n))
        elif i + 1 < len(raw):
            out.append(ESCAPES.get(raw[i + 1], raw[i + 1]))
            i += 2
        else:
            break
    return "".join(out)


def compact_material(phrases: list[Event]) -> str:
    return json.dumps(
        [{"id": p["id"], "name": p["name"], "text": p["text"]} for p in phrases],
        ensure_ascii=False,
    )


NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def said_in(part: str, text: str) -> bool:
    """Whether `part` is in `text` as whole words: "41" is not in "41,500", nor "500"."""
    return re.search(rf"(?<!\w)(?<!\d[.,]){re.escape(part)}(?!\w)(?![.,]\d)", text) is not None


def compact(reply: dict[str, Any], phrases: dict[int, Event]) -> tuple[list[str], list[Any]]:
    """Lines and facts of a compact form. A fact that is not in its phrase word for word,
    or a line with a number nobody said, is dropped: a changed number is worse than a
    missing one."""
    raw_lines = reply.get("lines")
    said = "\n".join(p["text"] for p in phrases.values())
    lines = [str(x).strip() for x in (raw_lines if isinstance(raw_lines, list) else [])][:2]
    lines = [x for x in lines if all(said_in(n, said) for n in NUMBER.findall(x))]
    facts: list[Any] = []
    raw_facts = reply.get("facts")
    for item in raw_facts if isinstance(raw_facts, list) else []:
        if not isinstance(item, dict):
            continue
        phrase, text = _by_id(phrases, item.get("phrase")), item.get("text")
        if (
            phrase
            and isinstance(text, str)
            and text.strip()
            and said_in(text.strip(), phrase["text"])
        ):
            facts.append({"phrase": phrase["id"], "text": text.strip()})
    return [line for line in lines if line], facts

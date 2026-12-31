# Sections on the fly

Three layers. Each one is slower and smarter than the one before.

## Agenda first

When the pack has an agenda, its items are opened as sections before the meeting. The keeper then matches talk to them and adds new sections only for topics the agenda lacks. An agenda item nobody talks about stays grey.

## Layer 1: phrases

The voice detector on the two streams gives phrases with a speaker and a time. No model is used.

## Layer 2: possible boundaries

Each phrase gets an embedding. A boundary is possible when one of these holds:

- similarity to the last 5 phrases drops below a threshold
- a cue phrase appears, such as "next topic", "another question", "let's move on"
- a silence longer than 8 seconds
- the active window changes

This layer only raises a flag. It never changes the outline.

## Layer 3: outline keeper

A small fast model gets the current outline (titles only), the titles of the tiles, the last 10 phrases, the flag, and the pack's skill list: each skill's name with one line on when it applies. It returns one operation.

| Operation | Meaning |
|---|---|
| `append` | the phrases belong to the open section |
| `new` | open a section, with a title of at most 6 words |
| `sub` | open a subsection under the open section |
| `back` | return to an earlier section, named by its id |

It also returns marks for the phrases: `question_to_me`, `task_for_me`, `decision`, `coding`, `design`, `no_help`.

A `question_to_me` mark can carry a `skill`, a name from the pack's skill list, as in `{"phrase":431,"mark":"question_to_me","skill":"estimate"}`. With no `skill`, the pack's default skill answers.

It also returns the subjects of the new phrases that no tile covers, each with a title of at most 8 words in its own wording and 1 to 3 key words copied from the phrase: one for every `question_to_me`, `task_for_me` or `design` phrase, and others only when the talk is likely to come back to them. Each becomes a tile from the talk. A key word that was not said in its phrase is dropped, and a subject left with none, or one whose title or key word an existing tile already has, makes no tile.

```json
{"op":"sub","title":"Rollback plan","marks":[{"phrase":412,"mark":"question_to_me"}],
 "tiles":[{"phrase":412,"title":"Rollback of the payment release","keys":["rollback"]}]}
```

## The outline is the memory

No agent keeps the call in a growing conversation. Every model call starts fresh and reads what it needs from the event log: the keeper gets the titles of the root sections, the open section and the last 10 phrases. So the cost of a step does not grow with the length of the call.

Tile matching uses the same context: the open section and its root theme go in front of a phrase before it is embedded, and tiles tied to the open section get a signal multiplier. A tile is tied to the open section when an earlier phrase of it gave the tile a signal; its closeness is multiplied by `OPEN_SECTION_BOOST` (1.2 to start) before the threshold. The topic-shift flag still compares the bare phrases.

## Rules that keep the screen calm

- Only the open section can change. Closed sections are frozen.
- The keeper runs at most once per 3 seconds, or at once on a flag.
- At most 3 levels deep.
- A section shorter than 2 phrases is merged into the one before it.
- The `New section` action always wins over the model.
- `Undo section` merges the open section back into the one before it. You never have to confirm a section: with no key pressed it stays. Each undo is logged and used to tune the boundary threshold.
- Merging, splitting and renaming by hand happen in the summary view after the meeting.

## Compacting closed sections

When a section closes, a small model writes its compact form: 2 lines of summary, and the exact facts said in it (numbers, names, dates, decisions), copied word for word with the id of the phrase. It is written once, because closed sections are frozen.

| Use | Detail |
|---|---|
| Outline | the 2 lines show under the title of the closed section |
| Answer writer | gets the compact forms of the closed sections; their full text is not sent |
| Cost and delay | the compact forms never change, so they are the fixed start of every prompt, which a provider can cache |
| Summary | the summary after the meeting is written from the compact forms |

## Target times

A phrase is one piece of sound, 6 seconds at most. The 6 seconds is a first value to measure.

| Step | Target |
|---|---|
| Phrase end to text | 2 seconds |
| Text to outline update | 1 second |
| Question mark to first words of the answer | 2 seconds |
| Phrase end to first words of the answer, the three steps together | 5 seconds |

When text falls more than 5 seconds behind, the screen skips to live. The skipped text is still stored.

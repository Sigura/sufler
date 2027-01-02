# Meeting packs, skills and agents

A pack is a folder of plain text files that tunes Sufler for one kind of meeting. The format follows the skills and instruction files that devbox and OpenCode already use.

```
sufler-kb/packs/interview-backend/
  PACK.md          who you are, the role, tone, answer length, languages
  terms.txt        names and product words for speech to text
  agenda.md        sections to open in advance
  stories.md       your own cases for behaviour questions
  questions.md     likely questions with cues and facts
  skills/
    coding/SKILL.md
    system-design/SKILL.md
    behaviour/SKILL.md
```

| File | Read by | When |
|---|---|---|
| `PACK.md` | outline keeper and answer writer | every call, so keep it under 300 words |
| `terms.txt` | speech to text | at start |
| `agenda.md` | outline keeper | at start |
| `stories.md` | the `behaviour` skill | on its mark |
| `questions.md` | the brief and rehearsal, described on the Preparation page | before the call |
| first line of each `SKILL.md` | outline keeper | at start, as the skill list |
| `skills/*/SKILL.md` | answer writer | only when a mark calls for that skill |

## Interview types

An interview type is a pack. `Data Scientist` is the default and comes with Sufler.

| In the `Data Scientist` pack | Content |
|---|---|
| Subjects | statistics, experiments, machine learning, metrics, SQL, Python and pandas, case questions |
| Skills | `plain`, `coding` (Python and SQL), `estimate`, `behaviour`, `case` |
| Checker | a model checks Python and SQL against the examples from the task; no code runs |

## Subject documents

You can prepare many documents for a preset: notes, cheat sheets, your project write-ups. They go in `notes/` of the knowledge base, under the folder of the pack. Each document is a tile. When the talk touches its subject, the tile grows to a card with a link to your document, and the details are written from it first.

A document can start with tags:

```
---
tags: [ab-test, p-value]
aliases: [A/B test, А/Б тест, сплит-тест]
tags_auto: [experiment, significance]
---
```

`tags` and `aliases` are yours. `tags_auto` is written by the local model when the file is indexed. It is the only line of your notes that Sufler ever changes. Aliases in both languages let Russian speech find a document tagged in English.

| Signal | How | Strength |
|---|---|---|
| Key word from you | a tag or alias appears in your own phrase; an exact match, no model | weak |
| Key word from others | a tag or alias appears in a phrase of someone else that is not a question | weak |
| Key word in a question | a tag or alias appears in a question that someone else asks | strong |
| Embedding | a phrase is close to the document | weak |
| Active window | its title holds a tag; matched on the notebook, and the title is not sent to a provider | weak |
| Your click | you click a tile or a word, as on the Window page | strong, for the subject and for those related to it |
| Your dismiss | you remove a tile, as on the Window page | negative: the tile goes, and its siblings need one more signal to grow |
| Next section | the open section's tags and embedding, matched to the sections of `questions.md` and of stored meetings | the "next" mark on a tile |

The signals on a subject set the size of its tile. Sizes are described on the Window page.

| Signals on a subject | Tile |
|---|---|
| none | word |
| one weak | sticker |
| a key word and a close embedding in one phrase of someone else | card |
| one strong | card |
| a question to you, or a strong signal in the last question of the open section | large |

Your own phrase gives one weak signal at most, whatever matched in it. What you say shows where you are; what the others ask shows where the talk is going.

## Choosing a pack

You pick a preset at the start: Meeting or Interview, the language, for a meeting the profile, and for an interview the type. The preset loads the pack. Later the assistant can pick one from the calendar event title.

## Making a pack

You paste a job description and your CV, or the agenda of a company meeting. The local model drafts `PACK.md`, `agenda.md` and `terms.txt`. You edit them. After each meeting the prep list offers additions.

## Rehearsal

Sufler runs on a recorded meeting in replay mode, or a model plays the interviewer from the pack. You practise with the window before the real call. The same replay mode feeds the scoring.

## Skills to start with

| Skill | Called by | Answer shape |
|---|---|---|
| `plain` | `question_to_me` with no `skill`; the default in interview packs | answer in plain words, then up to 3 points |
| `coding` | the `coding` mark | approach in one line, code, complexity |
| `system-design` | the `design` mark | parts, a diagram, 2 trade-offs |
| `behaviour` | `question_to_me` with `skill: behaviour`, for "tell me about a time" | situation, action, result, from `stories.md` |
| `estimate` | `question_to_me` with `skill: estimate`, for "how long", "how much" | a range and what it depends on |
| `context` | `question_to_me` with no `skill`; the default in meeting packs | what was decided before, with links to stored meetings |

Each `SKILL.md` starts with one line that says when it applies. The outline keeper gets these lines as the skill list and names the skill in the mark. `PACK.md` names the default skill.

Each new skill starts from a scenario, as each piece does.

## Agents

| Agent | Model | Tools |
|---|---|---|
| Outline keeper | small, fast | none |
| Answer writer | strong | knowledge base lookup |
| Searcher | small | internet search, interview and personal profiles only |
| Code checker | strong | none: it reads the code and the examples, and runs nothing |
| Summariser | local | none |
| Pack drafter | local | none |

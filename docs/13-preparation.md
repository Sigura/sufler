# Preparation

Preparation is optional. With none, Sufler works from the default pack.

## The day before

| Step | You do | Sufler does |
|---|---|---|
| Pack | paste a job description and your CV, or the agenda of a meeting | drafts `PACK.md`, `agenda.md` and `terms.txt`, as on the Packs page |
| Articles | add Markdown articles and notes under the pack's folder in `notes/`, with tags where you want them | fills `tags_auto` and indexes the files |
| Likely questions | read and edit `questions.md` | drafts it from the job description or agenda and from the prep lists of earlier meetings |
| Rehearsal | answer aloud | a model plays the interviewer from the pack and `questions.md`; the window works as in a live call |
| Score | read it | lists what went weakly and what to study |

## Likely questions

`questions.md` sits in the pack. Each question has a cue and the exact facts, so you practise the same cards you will see in the call.

| Part | Content |
|---|---|
| Question | one line |
| Cue | a few words that remind you of your answer |
| Facts | numbers, names, dates and formulas, each with a link to your note |
| No note | a question that none of your notes covers is marked "no note", so you know what to write or read |

## The score after rehearsal

| Per question | Shown |
|---|---|
| Asked | the question and when |
| Answered | whether you spoke an answer |
| Card | seconds from the question to its card |
| Used | whether you focused or copied from the card |

Questions you did not answer, or answered without a card, go to a study list with links to your notes. The "no note" questions are on top.

## The brief, 10 minutes before

It opens when you pick the preset, before you confirm the start, as the tiles described on the Window page: each part below becomes a group of tiles.

| Part | Content | From |
|---|---|---|
| Last time | decisions and open points of the last meeting in this series | `summary.md` |
| Your tasks | tasks for you that are still open, with dates | summaries of the series |
| People | for each person labelled in earlier meetings of the series: what they asked or decided before | `people/` |
| Agenda | the sections that will be opened | `agenda.md` |
| Cues | the 5 questions you answered worst in rehearsal, with cue and facts | `questions.md` and the score |

A series is the calls that share one of your own tags, not the calls with the same title. You type a tag inside the title (`Second round #acme`) or edit `tags` in `meeting.md` later. With no tag, the series is the calls of the same title, so `Weekly sync` does not join `Sync with Bob`. A call you did not name is called `2026-12-31 14:47 meeting` (its start) and has no series at the start; when it ends it takes the name of the first tile you clicked in it, or else a name from its talk. `tags_auto` never defines a series; it only helps search. There are no entity forms: no company field and no person form. A first interview has no "last time", so its brief starts with the agenda and the cues. Company and personal scopes never mix in a brief.

## After the call

The prep list in the summary view offers additions: questions that got a weak answer and words that were misspelled. Those you accept go into `questions.md` and `terms.txt`, and show in the next brief. Nothing is added without your yes.

# Knowledge base

Everything Sufler remembers is a folder of Markdown files. The files are the source of truth. You can read, edit, add and delete them with any editor, and keep them in git. A search index sits beside them and can be rebuilt from the files at any time.

## Layout

```
sufler-kb/
  meetings/2026/12/2026-12-30-mobile-sync/
    meeting.md       date, profile, pack, people, languages, index: true
    summary.md       5 lines, decisions, tasks, prep list
    outline.md       sections with times
    transcript.md    phrases with time and speaker
    answers.md       the answers shown, used or not useful
  people/anna-k.md   what this person asked or decided before
  notes/             your own notes, in any structure you like
  packs/             meeting packs
  .index/            the search index; safe to delete
```

Sound is not kept.

## Three levels per meeting

A lookup reads the short file first and opens a longer one only when it needs to. This is the idea OpenViking is built on, done with plain files.

| Level | File | Size |
|---|---|---|
| Short | `summary.md` | about 100 words |
| Middle | `outline.md` | one line per section |
| Full | `transcript.md` | everything |

## The index

One SQLite file with full text search and a multilingual embedding per section and per note. Until the index is built, `sufler search` runs `rg` over the folder.

| Rule | Detail |
|---|---|
| Follows the files | a saved file is indexed again within 5 seconds |
| Rebuildable | deleting `.index/` loses nothing; a rebuild gives the same results |
| Fast | a lookup takes under 0.2 seconds, because it sits inside the answer path |
| Leaving out | `index: false` in `meeting.md` or at the top of a note hides it from lookups; the file stays |
| Scopes | set by folder and by the profile in `meeting.md`; company and personal never mix |

## Filling and searching by hand

| You do | How |
|---|---|
| Add knowledge | write a Markdown file under `notes/`, or drop text, Markdown or PDF files there |
| Fix a transcript or a summary | edit the file; the index follows |
| Search | a search box on the page, and `sufler search "text"` in a terminal; results link to the file and line |
| Ask | "what did we decide about X" on the page; the answer cites files |
| Browse | any Markdown editor; links between meetings, people and notes are plain relative links |
| History | git, if you make the folder a repository |

## OpenViking

Not at the start. It is a context store for agents that also works in levels. If the plain index proves too weak, it can be put over the same folder, because the files stay as they are. The check that would bring it in: on the `store-50` fixture, fewer than 16 of 20 lookups return the right section in the top 5.

## People

| Item | Kept |
|---|---|
| Speaker name (your label or Person N) | with the phrase in `transcript.md` |
| Person file | built from stored meetings, editable by you |
| Voice labels | in the speech service's data folder (`~/.local/share/sufler-speech` on its host), not in the knowledge base, never searched, removed on request by name |

## Where it lives

On the GPU server, so both notebooks see the same knowledge base. How a notebook opens the files for editing (a git clone, a mounted folder or a sync tool) is an open question.

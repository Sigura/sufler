# Knowledge base

The knowledge base is a part of Sufler in its own right: you fill, edit and search it outside calls too. Everything Sufler remembers is a folder of Markdown files. The files are the source of truth. You can read, edit, add and delete them with any editor, and keep them in git. A search index sits beside them and can be rebuilt from the files at any time.

## Layout

```
sufler-kb/
  meetings/2026/12/2026-12-30-mobile-sync/
    meeting.md       date, profile, tags, people, languages, index: true
    summary.md       5 lines, decisions, tasks, prep list
    outline.md       sections with times
    transcript.md    phrases with time and speaker
  people/anna-k.md   what this person asked or decided before
  notes/             your own notes, in any structure you like
  packs/             meeting packs
  settings.json      advanced settings, edited by hand; synced, so both machines share them
  .index/            the search index; safe to delete
```

`settings.json` is optional. Sufler reads it at start and stops with a message on a key it does not know, a value of the wrong type or broken JSON. Its keys:

| Key | Default | Meaning |
|---|---|---|
| `cpu_work_on_battery` | `false` | `true` lets speech and embeddings run on this laptop's CPU on battery too (task 8 keeps them off) |
| `speech_check_s` | `10` | seconds between looks for a better speech service while a call is on a lesser one |
| `power_check_s` | `10` | seconds between checks of the power and of the need of the laptop's own speech service (`sufler serve --role laptop`) |
| `speech_idle_s` | `600` | seconds the laptop's own speech service stays up with no call that needs it |
| `cpu_whisper_model` | `"small"` | the whisper model a speech service with no GPU starts with, on the laptop or the server |
| `always_hq` | `false` | `true` never offers the small model on the laptop's CPU: sound waits for the server or a GPU. The Always HQ button in the top bar writes it |
| `kept_max_mb` | `2048` | kept sound of all calls together stops growing at this size; what is said then is not kept, and the top bar says so |
| `kept_max_days` | `7` | kept sound older than this is deleted when the hub starts, and the top bar says so until the next call |
| `search_every_s` | `15` | in a call, the store is searched on a question to you, on a change of topic, and otherwise at most once in this many seconds of talk |
| `broad_key` | `3` | a key word on more tiles than this (dismissed ones count) names no subject, such as a broad tag like "python", so it makes no siblings |
| `translation_wait_s` | `3.0` | a translation for the subtitle strip that takes longer than this is dropped |

Sound is kept only while no speech service can take it. It is encrypted on disk, and each part is deleted as soon as its text is written into the call's log. A Private call keeps sound the same way until its text is written; a call made Private deletes the sound it kept before. Kept sound is deleted too when its meeting is deleted (at the next start of the hub), and when it cannot be decrypted any more, for example after `kept.key` was replaced; the call's log then gets a `kept_lost` event with the reason.

Kept sound has limits, both in `settings.json`. At `kept_max_mb` a call stops keeping sound and the top bar warns: what is said after that is not kept, and the sound kept before stays whole. You can then start the small model on the laptop's CPU, so nothing more is lost. Sound older than `kept_max_days` is deleted when the hub starts, with a `kept_lost` event in its call's log and a line in the top bar. The top bar shows how many MB of kept sound wait for their text, and says once when it is transcribed and deleted.

## Three levels per meeting

A lookup reads the short file first and opens a longer one only when it needs to. This is the idea OpenViking is built on, done with plain files.

| Level | File | Size |
|---|---|---|
| Short | `summary.md` | about 100 words |
| Middle | `outline.md` | one line per section |
| Full | `transcript.md` | everything |

## The index

One SQLite file with full text search and a multilingual embedding per section and per note. Until `sufler index` has built it, `sufler search` says so and stops.

| Rule | Detail |
|---|---|
| Follows the files | the hub updates the index after each stored call and when it starts, which also picks up files you edited; `sufler index` does it at any time |
| Rebuildable | deleting `.index/` loses nothing; a rebuild gives the same results |
| Fast | a lookup takes under 0.2 seconds, because it sits inside the answer path |
| Leaving out | `index: false` in `meeting.md` or at the top of a note hides it from lookups; the file stays |
| Scopes | a note's `scope:` line, and the profile in `meeting.md` for a meeting's files; company and personal never mix. A file with no `scope:` line is private, described below. A note may list more than one scope, described below |

## A file with no scope

A note with no `scope:` line is private. Only a private call sees it, and a private call uses local models only. A company call never shows it, so a personal note you drop in by hand cannot reach an outside provider. `sufler index` lists every such file, so you can add `scope: company` to the ones a company call may use. This costs one line of front matter per note you write by hand; `sufler add` writes the line for you.

## A note in more than one scope

One file can serve two kinds of call without a second copy: `scope: [company, interview]` puts your self reviews in company calls and interviews too. The first scope is the note's own. Every other listed profile may call only providers that the first one may call, so company text never reaches a provider the Company profile does not allow. A list that breaks this, or one that names a profile that stores no calls, such as private, makes the note private. `sufler index` lists such notes, and the check runs again on every update, so changing a profile's providers in config.toml takes effect at the next one. A cover letter is your own text, so `scope: interview` alone is enough for it.

| File | Scope |
|---|---|
| A note with `scope: company` | company calls |
| A note with no `scope:` line | private calls only |
| A meeting's files | the profile in its `meeting.md` |
| A person file Sufler makes | the profile of the meeting it was made after, written as `scope:` in its front matter; a person file you wrote without the line is private |
| A pack's agenda in `packs/` | not indexed; read for the call whose pack you picked |

A file with no pack is still in every pack: the pack sorts notes, the scope keeps them apart.

## Ten thousand files

The store must hold 10,000 Markdown files. In a call only the index reads the store; the desk stays small.

The desk and the store are two things.

| | Desk | Store |
|---|---|---|
| Holds | the agenda, the series, and a few dozen subjects of the pack | every file |
| Size | bounded, whatever the store holds | 10,000 files and more |
| Read by | the page and the outline keeper | the index only |
| Becomes a tile | at the start | when a search result is close to the talk |

Rules for the index. Built so far: parts, only what changed, words and meaning, Russian word forms, exact search, scope first, and `store-50` as a test. `sufler index` builds the index outside a call. Once it exists, the hub updates it after each stored call and when the hub starts, in the background; on battery with no GPU it waits, like `sufler index`. The desk holds the agenda, the series and the 30 newest notes of the pack. In a call, a note on the desk takes its vector from the index, and a search hit close to a phrase becomes a sticker, at most 8 at a time. The query puts the root section's title and the open section's title in front of the last three phrases, or is the title of a question the keeper marked, and every lookup is logged. Still to come: the budget.

| Rule | Detail |
|---|---|
| Parts, not files | a file is split by its headings into parts of a few hundred words; each part carries the title and the heading path, and a result points to the file and the line |
| Only what changed | a file is indexed again only when its content hash changes; each vector is stored with the name of its model, and a new model means a rebuild |
| Words and meaning | full text ranking and vectors are searched together, and the two result lists are merged by rank, not by adding scores |
| Russian word forms | full text search matches "релиза" to "релиз": the Snowball stemmer cuts each word to its stem, when a file is indexed and when you search. The stemmer is the small pure Python snowballstemmer library, not a heavier lemma dictionary; aliases cover the words it gets wrong |
| One model | the same multilingual embedding model for notes and for speech, with normalised vectors and the prefixes the model asks for |
| The index's model for queries | a lookup's query is embedded with the model the index was built with, a local provider of the private profile, whatever the meeting's profile embeds phrases with; so the query stays in your network. When that model is not in reach (no provider has it, the index was built with another one, or it does not answer), the call logs one `store_off` event with the reason and the page shows it once |
| Never in the call | the files are embedded in batches when they are indexed; in a call only the phrase is embedded, with its section titles in front and the search query when one is due, all in one request |
| Search load | a search on a question to you, on a change of topic, and otherwise at most once in `search_every_s`; each call ends with a `load` event: embedding requests, texts, characters and milliseconds, and searches, per phrase and per minute. On a scripted five minute call, 63 requests and 22 searches instead of 179 and 60, with the same tile sizes |
| Exact search | all vectors sit in one matrix in memory; at this size an exact search takes milliseconds |
| Scope first | profile, pack and `index: false` filter the parts before ranking; a file with no scope is in the private scope only |
| A query with context | never one raw phrase: the last two or three phrases with the titles of the root section and the open section in front, or the title of a question the keeper marked |
| A budget | a prompt gets the best parts up to a token limit, never a whole file cut at a fixed length |
| Lookup log | every lookup is logged from the start: the query, the results, and what you clicked, pinned or dismissed |
| Test sets for critical parts only | about 20 questions that must find the right note (`store-50`), and questions to you that must be marked as such (`meet-30`); the rest is judged in real calls |
| Fine-tuned embeddings | later: decided after a few weeks of real use, and trained from the lookup log |

The stemmer comes from a library because SQLite's own one, the porter tokenizer of FTS5, is made for English: релиз, релиза and релизу would stay three different words. Snowball works by rules with no dictionary, so it is small, pure Python, and it also handles product words that no dictionary knows. Lemmas from a dictionary were the other choice; they are more exact but need a heavier library, and aliases cover the words the stemmer gets wrong.

A stronger model may reorder the top 20 to 50 results where there is time, for details and answers. Tile sizes never wait for it.

## Decisions and their sources

Facts, decisions and the summary matter more than who spoke. Each decision in `summary.md` keeps its source: who said it, when, and a link to its line in `transcript.md`. The compact form of a section already holds each fact with the id of its phrase.

Each line under Decisions, Tasks for me and Questions to me in `summary.md` is the marked phrase with its source:

```
- 12:00:08 **Anna**: We ship on Friday. ([line 5](transcript.md#L5))
```

The link is written from the id of the phrase, so it points at the line as Sufler wrote `transcript.md`. A line without a link, from an older summary or written by you, still counts.

## Filling and searching by hand

| You do | How |
|---|---|
| Add knowledge | write a Markdown file under `notes/`, or drop text, Markdown or PDF files there |
| Add many files | `sufler add <path>`, described below |
| Fix a transcript or a summary | edit the file; the index follows |
| Search | `sufler search "text"` in a terminal; results link to the file and line. A search box on the page is planned |
| Ask | planned: "what did we decide about X" on the page; the answer cites files |
| Browse | any Markdown editor; links between meetings, people and notes are plain relative links |
| History | git, if you make the folder a repository |

## Adding documents from a path

`sufler add <path> --scope company --pack team-review` brings a file or a folder of Markdown, text or PDF files into the knowledge base. Examples are a cover letter for one job, or the self reviews of your team. An Add documents button on the page, with the same steps, is planned.

| Step | Sufler does | You do |
|---|---|---|
| Scan | lists the files it found; a file whose content is already in the knowledge base is skipped | nothing |
| Propose | a local model suggests a title, `tags_auto`, aliases in both languages and a target folder for each file | nothing |
| Review | shows one table: file, scope, pack, tags | fix a row, drop a row, or mark a file `index: false` |
| Write | copies each file into `notes/<pack>/` as Markdown and adds the front matter; the text of the file is not changed | nothing |
| Report | prints how many files were added, skipped and left without tags | read it |

| Rule | Detail |
|---|---|
| Nothing is written before the review | closing the review adds no file |
| The scope is yours | `--scope` or the review sets it; a model never picks it, because the scope decides which provider may see the text |
| Local model only | the proposal step never calls an outside provider, whatever the scope |
| Copies, not links | the knowledge base holds its own copy, so one folder is synced and backed up; the original stays where it was |
| Run it again | the same path adds only new and changed files; a changed file replaces its copy and keeps your tags and aliases |
| Long files | a file is kept whole; the index splits it by heading |
| PDF | converted to Markdown by docling, the optional `pdf` extra (`uv sync --extra pdf`), which fetches its layout and table models from Hugging Face once; headings become `#` lines and tables Markdown tables, in Russian as in English. The copy's front matter names the PDF and its hash, so the same PDF is skipped next time and a changed one is offered as changed |
| PDF without headings | added as one file; the review table says so |
| PDF not read | a broken PDF, a scan with no text layer (no OCR), or a missing extra: listed as skipped with the reason, never added half |

| Example | Scope | Pack | Used by |
|---|---|---|---|
| Cover letter | personal | the interview pack of that company | the behaviour skill and `questions.md` |
| Self reviews of your team | company | the pack of the team's meetings | the brief and the tiles of those meetings |

## OpenViking

Not at the start. It is a context store for agents that also works in levels. If the plain index proves too weak, it can be put over the same folder, because the files stay as they are. The check that would bring it in: on the `store-50` fixture, fewer than 16 of 20 lookups return the right section in the top 5.

## People

| Item | Kept |
|---|---|
| Speaker name (your label or Person N) | with the phrase in `transcript.md` |
| Person file | built from stored meetings, editable by you; you can also write one by hand for someone with no voice label |
| Voice labels | in the speech service's data folder (`~/.local/share/sufler-speech` on its host), not in the knowledge base, never searched, removed on request by name |

A person file is `people/<name>.md`, with the name in lower case and hyphens (`Anna K` is `anna-k.md`). Sufler makes one when you name a voice, after the meeting or during it. A file you write by hand, for someone with no voice label, is kept as you wrote it until a stored meeting holds something of that person.

Sufler's part of the file sits between two markers, and only that part is ever rewritten:

```
# Anna K

Leads the mobile team.            <- yours

<!-- sufler: generated from the stored meetings; your own lines go outside it -->
## From meetings

### [Mobile sync, 2026-12-30](../meetings/2026/12/2026-12-30-1000-mobile-sync/summary.md)

- asked: Can you check the flag? ([12:00:04](../meetings/2026/12/2026-12-30-1000-mobile-sync/transcript.md#L4))
- decided: We ship on Friday. ([12:00:08](../meetings/2026/12/2026-12-30-1000-mobile-sync/transcript.md#L5))
<!-- sufler: end -->

Prefers mail.                     <- yours
```

| Rule | Detail |
|---|---|
| Built from | the Decisions, Tasks for me and Questions to me of each stored `summary.md`; asked is a question or a task the person gave you, decided is a decision they made |
| Written again | after each stored meeting and after each voice you name, for every person file; the newest meeting comes first |
| Your lines | everything outside the markers; a file without markers gets the part added at its end |
| Scope | a new file starts with `scope:` and the profile of its meeting; Sufler never changes the line afterwards |
| Not in it | voice prints; they stay with the speech service |

## Where it lives

On both machines, kept in sync by Syncthing. Company transcripts may be kept on your own server too (decided 2027-01-01). The laptop works from its own copy, so a lookup needs no network and a call works offline. The server holds the same files and is the backup.

| Rule | Detail |
|---|---|
| What is synced | the files only; `.index/` is not |
| Index | each machine builds its own from the files |
| Search | always local; over 10,000 files it takes milliseconds |
| GPU work | speech and embeddings go to the server when the laptop is busy or on battery |
| Same file changed on both machines | Syncthing keeps both; the other copy is renamed `<name>.sync-conflict-<date>-<time>-<device>.<ext>` |
| Backup | "Staggered" file versioning on the server, because a deletion syncs too |

Syncthing was chosen on 2026-12-31. It runs on both machines and syncs both ways a few seconds after a change, so no job has to be scheduled, and the laptop catches up after working offline. `.index/` is listed in `.stignore`.

It runs as a devbox service on each side, from `scripts/sync.sh`. The script writes the whole Syncthing config on every start: one folder, one peer, no discovery, no relays, no NAT traversal and no web page, so it talks to the other machine only. Keys stay in `.sync/` of the project.

1. On each machine, mount the folder into the devbox (`RW_MOUNTS`) and run `scripts/sync.sh id` for its device ID.
2. Server: `devbox serve sync --port <server LAN IP>:22000 -- scripts/sync.sh run --role server --peer <laptop ID>`, published on the LAN address, not localhost.
3. Laptop: `devbox serve sync --peer server.lan:22000 -- scripts/sync.sh run --role laptop --peer <server ID> --address tcp://server.lan:22000`; `--peer` lets the service reach the server's port past the proxy.

The laptop's service can reach the server only once devbox lets a service through to a peer's address and port (docs/15-requests.md, task 8).

Not chosen: rclone bisync runs only on a schedule and can stop for a manual `--resync`; git would commit `events.jsonl` all through a call; Unison needs the same version on both machines and a schedule.

## One module

The knowledge base is one module with three operations: search, add and read. The hub and the CLI call only these, and later a personal assistant calls the same ones through a tool server. The module imports nothing from the hub or the meeting code. Scope (profile, pack, `index: false`) is checked inside it on every operation, whoever calls it. The hub holds no knowledge base logic of its own. The command line uses the module now; the personal assistant gets a tool server on the same module later. Two writers are safe: a file is written whole, to a temporary file that is then renamed, and the index is keyed by content hash. Built in `src/sufler/kb/`: `KB(root, Scope(profile, pack))` with `search`, `read` and `add`; `add` writes notes under `notes/<pack>/` only. `sufler index` still calls the index update beside them, and the meeting files and person files are written by the meeting writer, whole, with the same temporary file and rename. The series summaries are still read outside the module, by the brief (`brief.py`), and the person files by the writer.

## Adding a folder

`sufler add <path> --scope ... --pack ...` brings existing files into the knowledge base.

| Step | What happens |
|---|---|
| Scan | lists the text, Markdown and PDF files under the path |
| Propose | a local model proposes a title, tags and aliases per file; an outside provider is never called |
| Review | a table of the proposals; nothing is copied until you confirm |
| Copy | each file is copied under `notes/` with front matter: scope, pack, tags, aliases |
| Report | how many files were added, changed, skipped, and why |

A second run adds only new and changed files, and keeps the tags and aliases you edited. Built, with one gap: the copy goes to `notes/<pack>/` under its path inside the folder you gave, so the model proposes no target folder. The review is a prompt in the terminal: `y`, `drop N`, `hide N`, `tags N a, b`, `scope NAME`; `--yes` skips it.

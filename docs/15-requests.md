# Requests

Every enhancement and decision asked for from 2026-12-30 to 2026-12-31, grouped by subject, including the decisions taken after the docs push on 2026-12-31. Each group says what is not built yet. When a request and another page or the code disagree, the request wins.

The page [schemes.html](schemes.html) draws how the data, the context for the models, the window and the names must work. Open it in a browser.

## Next

Tasks in the order to build them, added on 2026-12-31. Each one is a prompt for a session and ships with the quick-win skill. Done means `scripts/check.sh` passes.

### 1. Context in matching, and dismiss as a signal

Three decisions of 2026-12-31, in docs/03-sections.md and docs/05-windows.md; read them first and follow their wording.

1. No main agent: the outline is the memory. When a phrase is embedded for tile matching, put the root section title and the open section title in front of it.
2. Tiles tied to the open section get a signal multiplier. Propose the value as a named constant to tune later.
3. Every tile shows an × at all times, not only on hover (web/page.ts, src/sufler/web/index.html). A dismissed subject counts as not useful and does not come back in the same call, from the keeper or from search.

Add or extend scenario tests for each.

State on 2026-12-31: built (pull request #8, merged).

### 2. Make the architecture ready for answers (no answer card yet)

Answers to questions are not built and will not be built in this task. Prepare three things they need, so nothing has to be reworked later. Read docs/04-answers.md and src/sufler/provider.py first.

1. Streaming: Gate gets a streaming chat call next to chat(); the details writer uses it, and the page appends text to a tile as it arrives. The event log stores the final text once, so a replay gives the same result.
2. A model per stage: the config can name a provider and model per stage (keeper, details, compact, summary, later answer) inside a profile, with today's behaviour as the default when nothing is set. Private still uses local providers only.
3. Cancelling: a running writer call can be stopped when its tile is removed or replaced, building on the fix for win-16.

Measure and log the time to first words for details.

State on 2026-12-31: built (pull request #9, merged).

### 3. Sources of decisions, and people files

Two decisions of 2026-12-31, in docs/08-store.md; read it first.

1. Each decision and each task in summary.md carries its source: who said it, when, and a relative link to its line in transcript.md. The compact form of a section already keeps phrase ids (src/sufler/keeper.py compact); use them.
2. people/<name>.md: created when you name a voice after a call, and also when you write one by hand without a voice. A generated file lists what the person asked and decided, with links to the meetings. Your own lines in the file are never overwritten; say how generated and hand-written parts are kept apart before building it.

Voice prints stay with the speech service and never enter the knowledge base. Add scenario tests.

State on 2026-12-31: built (pull request #10, merged). The format of the source and of the person file is in docs/08-store.md.

### 4. The knowledge base as its own module

Read docs/08-store.md, docs/06-packs.md, docs/12-pieces.md and the sto-* and kb-* rows of docs/11-scenarios.md first. The docs decide; where the code disagrees, the code changes.

Why: a personal assistant will later use the same knowledge base through a tool server, so the hub must not own this logic. The target is 10,000 Markdown files.

Boundary:

- A module, src/sufler/kb/ or one file if it stays small, with three operations: search, add, read. It imports nothing from the hub or the meeting code.
- The hub and the CLI call only these operations. Move the knowledge base reads of writer.py behind them where they overlap; do not refactor anything else.
- Scope (profile, pack, `index: false`) is enforced inside the module on every operation, whoever calls it.
- Safe with two writers: files are written whole (temp file, then rename), and the index is keyed by content hash.

Steps, each with tests:

1. Index in SQLite: parts by heading with the title and heading path in front, full text search, one vector per part, a content hash per file, the model name stored with the vectors, the same results after a rebuild.
2. Indexing outside a call, in batches; in a call only the phrase is embedded.
3. Search: full text rank and vector rank merged by reciprocal rank fusion, scope before ranking, results with file and line; `sufler search "text"` (kb-05).
4. `sufler add <path> --scope ... --pack ...` as docs/08-store.md describes it (kb-07 to kb-10).
5. A bounded desk: agenda, series tiles and a capped number of subject tiles; a search hit becomes a tile when the talk reaches it; the keeper's prompt no longer grows with the number of notes.
6. The `store-50` fixture with 20 lookups and a test that reports how many land in the top 5 (sto-01).

Rules: no new dependency without your yes; the proposal step of `sufler add` never calls an outside provider; existing scenario tests keep passing. If the change is too large for one pull request, stop after step 3, open it, and say what is left.

State on 2026-12-31: steps 1, 2, 3, 5 and 6 are built (pull requests #5 and #6, merged). The stemmer was chosen over lemmas, and numpy is approved. The rest is built in src/sufler/kb/ (pull request #12, merged): step 4 (`sufler add`, without PDF), the module boundary, whole-file writes and a test that the keeper's prompt does not grow with the notes.

### 5. The search query and the lookup log

Two decisions of 2026-12-31, in docs/08-store.md (A query with context, Lookup log); read it first.

1. The search text is the last two or three phrases with the titles of the root section and the open section in front. For a question the keeper marked, it is the question's title. Never one raw phrase.
2. Every lookup is logged from the start, in the event log of the meeting: the query, the results with file and line, and later what you clicked, pinned or dismissed of the tiles it made.

Add scenario tests. `store-50` keeps passing.

State on 2026-12-31: built in src/sufler/meeting.py: each search is a `lookup` event with its query, results and tile, and the click, pin and dismiss of that tile name the lookup (pull request #13, merged).

### 6. Tiles: dismiss spreads, near duplicates merge, related tiles ordered

Decisions of 2026-12-31, in docs/05-windows.md (Dismiss, Near duplicates, Gather and divide) and docs/06-packs.md; read them first.

1. A dismiss spreads to siblings with less weight: shared key words, close meaning or the same source document. Build every row of the Dismiss table, with the penalty and the count of 2 as named constants.
2. Two tiles that say nearly the same thing merge into one. Propose the closeness as a named constant.
3. A gather orders the related tiles by a stronger model, waiting at most about 300 ms; tile sizes never wait for it.

Add scenario tests for each.

State on 2026-12-31: built in src/sufler/meeting.py (pull request #14, merged). Siblings share a key word, have tile vectors with a cosine of at least `SIBLING_CLOSE` (0.8), or come from the same note or search file. `DISMISS_PENALTY` is 1 and `MUTE_AFTER` is 2. Tiles with a cosine of at least `DUPLICATE_CLOSE` (0.92) merge, and the one from your preparation stays. The order comes from a new `order` stage within `ORDER_WAIT_S` (0.3 s). A late reply is logged as `late` and not used. `Undo dismiss` (Ctrl+Z) brings the last dismissed tile back.

### 7. A series is the calls that share a tag

A decision of 2026-12-31, in docs/13-preparation.md; read it first.

1. A tag typed in the title (`Second round #acme`) goes into `tags` of `meeting.md`; you can edit it there later.
2. The brief finds the series by your tags. With no tag, the series is the calls of the same title (decided 2026-12-31). `tags_auto` never defines a series.
3. No company field and no person form.

Add scenario tests, including a second round that finds the first.

State on 2026-12-31: built in src/sufler/writer.py (pull requests #14 and #15, merged). `meeting.md` gets the title without its tags and a `- tags:` line. A series is the stored meetings of the same profile whose tags share one with yours. On either side, a meeting with no tag joins only the meetings of the same title. A call started without a title is called `<date> <time> meeting` during the call; when it ends it takes the title of the first tile you clicked, or else a name from its talk (`TITLE_PROMPT` on the summary stage), and has no series before that.

### 8. Laptop and server roles: do the most that can be done

A decision of 2026-12-31. The same code runs on both machines, each as a devbox service in its role: `devbox serve sufler -- sufler serve --role laptop` and `--role server`. At every moment Sufler does as much as it can with what it reaches.

| Laptop situation | Speech and embeddings run on |
|---|---|
| the server answers | the server's GPU |
| no server, the laptop has a GPU | the laptop's GPU |
| no GPU, on mains power | the laptop's CPU, with a smaller model, once you confirm it for the call |
| no GPU, on battery | nothing during the call: the sound is kept and transcribed when the server or mains power comes back |

1. The order above, checked again when the server comes or goes, so a call never stops because one option went away. The top bar says which one is in use.
2. Kept sound: encrypted on disk, deleted as soon as its text is written, never kept for a Private call (decided 2026-12-31). The meeting files are written once its text is there.
3. Power: on battery the laptop does no speech or embedding work on its CPU.
4. Each role is one `devbox serve` command in docs/09-architecture.md, beside `scripts/sync.sh` for the folder.

State on 2026-12-31, step 1: built in src/sufler/sound.py (pull request #17, merged). `[speech]` takes `server` beside the laptop's `url`; the hub tries them in the order of the table, again every `CHECK_S` (10 s) while on a lesser option, and moves without stopping the call: the old service sends its last phrases. On battery with no GPU, or when nothing answers, the top bar says so (`keep`, or `off` in a Private call). scripts/start-speech.sh starts on the CPU with the model `small` when there is no GPU.

Step 2: built in src/sufler/sound.py (`Kept`) and hub.py (pull request #17, merged). Kept sound is a file per span under `~/.local/share/sufler/kept/<call>/`, each 100 ms chunk an AES-GCM record (cryptography). The key, `kept.key` beside config.toml, is made on first use with mode 0600. It guards copies of the sound files, not someone with your account. Each span goes to the service in a session of its own as soon as one answers, and is deleted when its text is in the log. A call stopped with kept sound is listed as waiting in the top bar.

Step 3: built in src/sufler/provider.py and cli.py (pull request #18, merged). On battery with no GPU, an embedding provider on this laptop (a loopback url) is skipped and the next listed one answers; the skip is logged once as a `call` with `skipped`. `sufler index` stops with a message rather than embed the index on the CPU, since a half-embedded index would keep files without vectors, and `sufler search` ranks by full text only. Speech follows the same rule since step 1. Chat calls to a model on this laptop are not held back: the rule names speech and embeddings only. The rule is your choice (pull request #19, not merged yet): `"cpu_work_on_battery": true` in `settings.json` of the knowledge base turns it off (docs/08-store.md, Layout). Not tested against a real server: that waits for the devbox change below.

Step 4: built in src/sufler/cli.py (pull request #18, merged). `sufler serve --role server` starts the speech service for the network, `--role laptop` the hub and the laptop's own speech service; the four `devbox serve` commands are in docs/09-architecture.md, Roles. devbox lets a service reach a named peer with `--peer` (devbox pull request #150), so the laptop reaches the server's ports 22000 and 8790 past the proxy. Checked on 2026-12-31 with both roles in one container over 127.0.0.1: a new file synced in 2 s each way, and a call moved from `keep` to `server GPU` within 10 s of the server coming up, its kept sound transcribed and deleted. The laptop's hub listens on 0.0.0.0 inside its service, and port 8765 is the service's, not Claude's container's. Not run on the two machines yet: the server is anton, the laptop sigura-ml; it waits for a devbox with `--peer`, the same `SUFLER_SPEECH_TOKEN` on both, and the knowledge base folder mounted on anton.

Step 5: the small model on the CPU transcribes worse, so it starts only when you say so. Built in src/sufler/sound.py and hub.py (pull request #19, not merged yet). While the laptop's CPU would be the best option left, the call stays on `keep` (`off` in a Private call) and the top bar says the small model transcribes worse, with a Start button. Start sends the kept spans and the live sound to the CPU for the rest of that call; the server still takes over when it comes back. After the call, and in a call the hub recovered after a restart, the CPU you did not confirm stays out: kept sound waits for the server, or for a Start in the recovered call. Beside Start, Dismiss keeps the CPU out for the rest of the call, and Always HQ does so for every call by writing `"always_hq": true` into `settings.json`.

## 1. Capture: sound only

- Meeting text comes only from OS sound. The microphone is me; the monitor source (speakers or headphones) is everyone else.
- No browser in the loop: no captions, no Meet, Teams or Zoom selectors, no extension for meetings. Sufler does not need to know which meeting app is running. Remove the caption and extension code, and take the extension out of check.sh and build-deb.sh.
- Speech service on the GPU (local laptop RTX 4090 or a GPU server): silero-vad pieces, faster-whisper text, torch pinned to a CUDA 12 build. scripts/start-speech.sh starts it.
- Long phrases: cut a piece after 6 s of unbroken speech, at the quietest point near that mark (a first value to measure). The name alert comes within 3 s of the end of the piece that holds the name.
- Known limits: any sound the notebook plays becomes "others" text, and speech while muted in the meeting app is still written as "me" (Pause stops it).
- Review the TinyASR model (huggingface.co/TelegramMessenger/TinyASR) as a speech-to-text option. It needs my yes for a Rust dependency and access to huggingface.co.

## 2. Voices

- Separate speakers by voice embeddings into groups: me, person 1, person 2, and so on. I add names, and the embeddings are kept for next time. Voice embeddings are not treated as biometric data here.
- Embeddings are not exact, so saved names come back only as suggestions. Separate people without confirming who they are.
- Voice labelling happens in the view after the meeting, not during the call.
- A person file can also be written by hand, for someone with no voice label.
- Enhancement: naming a voice during the call. Build it only if it is a quick win and naming works well.
- A piece of the others of 2 s or more is checked for a second voice, one ECAPA embedding per second; where neighbouring seconds differ, it is cut at the quietest frame within half a second, and each part gets its own text and voice group (a fast turn has no pause long enough to end the piece).

## 3. The window during a call

- No transcript during a meeting or interview. Show only relevant and associated information, one step ahead.
- The start view is a sticker desk: subjects prepared from agenda.md and notes, plus subjects from stored meetings of the same title.
- Meeting and interview layouts differ, but tiles and words must look the same in both.
- Words sit beside the tiles instead of a separate word cloud. They help pick the right section by how they relate to the meeting or section subject, not by how often they are said.
- Tile sizes: word, sticker, card, large. At most 2 large tiles and 5 cards (the oldest shrinks). A tile fades one size after 120 s; a gathered or pinned tile does not fade.
- Pin, dismiss, and a counter for new tiles. Pointer over the tiles freezes changes driven by the talk.
- Every tile shows its × at all times, not only under the pointer.
- Dismiss is a signal: a dismissed subject counts as not useful and does not come back in that call.
- Dismiss is a negative signal that spreads to siblings with less weight. Siblings are tiles with shared key words, close meaning or the same source document. A second dismiss in a group mutes it for the call; a muted group shrinks to words, and a click on a word or a question to you that names the subject brings a tile back. Pinning or gathering a sibling clears its penalty. The penalty lasts for the call only; across calls a dismiss is logged, not applied. One undo for the last dismiss. The penalty and the count of 2 are named constants (docs/05-windows.md, Dismiss).
- Two tiles that say nearly the same thing merge into one.
- When you gather a tile, a stronger model orders its related tiles. A click can wait about 300 ms; tile sizing cannot.
- The spread of a dismiss, muted groups, undo of a dismiss, merging near duplicates and the order by a stronger model are built (Next, task 6).
- A section change is never confirmed. `Undo section` takes a wrong one back with one key.
- Tiles from the talk: the outline keeper builds tiles from the talk and groups it.
- Layout A, history: earlier top-level sections move to a left column with short lines, while only the detailed subsections of the open section stay in the center. The left column is hidden until the first section closes.
- Translated subtitles: translation only, never a transcript.

## 4. Signals

- My own key words are a weak signal (sticker). Someone else's question with key words is a strong signal (card). A question to me makes the tile large.
- Clicking a tile or a word is a strong signal. It gathers the subject with all related information.
- Double click divides a tile into its parts, one tile per point, with words around them.
- Match by meaning too, not only exact key words (embedding signal). A key word plus a close embedding gives a card; a close embedding alone gives a sticker. The 0.6 threshold is a first value to tune on subjects-30.
- The last question of the open section stays large until the next question, or until the section closes; then it shrinks to a card (pack-09).
- No main agent keeps the call in a growing memory. The outline is the memory: every model call reads the root sections and the open section from it.

## 5. Level-2 details

- A gathered tile grows an explanation, an example and sources, written by a sub agent from my notes and what was said (win-02, win-03). One call per tile.
- Open: add a diagram, and check the 2 s target in real calls (the details stream, and the time to first words is logged).

## 6. Interviews and presets

- Interview types are packs. Data Scientist is the default; the type is picked at the start (win-07, win-14).
- Changing the type during the call swaps the note tiles to the new pack.
- The last preset (meeting or interview, profile, type) is remembered per title. You type or pick a title, press Listen to sound, and Sufler offers that title's preset; it listens once you confirm (win-11). A private call leaves no trace.
- A series is the calls that share one of your own tags, not the calls with the same title. A tag is typed inside the title (`Second round #acme`) or edited later in `meeting.md`. With no tag, the series is the calls of the same title. `tags_auto` never defines a series; it only helps search. No entity forms: no company field, no person form.
- The people in the brief are those labelled in earlier meetings of the series.
- Series by tags are built (Next, task 7).
- The Interview profile is built: the Interview preset always runs in it, with the providers of `[profiles.interview]` in config.toml, and stores the call. Its series, remembered preset and scoped notes are those of the interview profile, so interviews stored before under Company do not join a series with new ones. Internet search, the profile's other difference, waits for the answers (docs/04-answers.md).

## 7. Coding section

- A button switches to the coding view, Next goes to the next task, and Return goes back to questioning. Never switch to it automatically.
- Layout: code | tiles | details. The code gets a large area, because talk and questions go on during coding. Clicking a tile opens it in the details column as a column view, like Finder on macOS: bigger at the top, and a click expands into a new column.
- Task source: pressing Task is here binds the active tab or window for the call, and pressing it on another window moves the binding. If the keeper marks a coding task while nothing is bound, Sufler takes one screenshot and the Code button shows a badge.
- Task sources in order: optional extension, then selection, then screenshot, then speech. Without the extension, a local screenshot of the bound source is compared every 2 s and only a changed picture goes to the vision model.
- Optional coding page extension (piece 5b, milestone 3, optional; flow-01 does not wait for it):
  - Never runs on Meet, Teams or Zoom. Reads only the tab bound with Task is here, using the one-tab permission.
  - Reads the task text and the whole editor (Monaco, CodeMirror 5 and 6, Ace, plain text), and only reads. Its text is untrusted.
  - Sends each change to the hub over the local WebSocket. Marks where my code differs from the checked solution.
- Company profile: never send a screenshot to an outside provider. Answer from the selection, or from the talk and the knowledge base, showing the line "no selection; the screen was not read". Never block, never ask (cap-08).
- No-help rule: a written rule pauses Sufler when it is in text the extension read or in a screenshot.
- Not built yet: the coding view (win-18, win-19). It needs the page extension first.

## 8. Architecture, docs, packaging

- One hub process and one window (the separate Helper is gone).
- docs/12-pieces.md: every scenario ID in exactly one piece row, checked by a script. Unchecked items go under "Not checked yet".
- Docs style: short plain sentences, tables, no em or en dashes, no bold labels.
- build-deb.sh aligned with the sibling projects (text2audio, media_viewer, llm_coder, burnis). The speech service is not packaged. Reuse their code where it fits.

## 9. Knowledge base and search

- The knowledge base with meeting support is part of the product. You fill, edit and search it outside calls too.
- Facts, decisions and the summary matter more than who spoke. Each decision keeps its source: who said it, when, and a link to its line in the transcript.
- The folder lives on both machines and is kept in sync. The server is also the backup. Each machine builds its own index from the files.
- The server does the GPU work, speech and embeddings, when the laptop is busy or on battery.
- It must hold 10,000 Markdown files. Search is by words and by meaning together.
- Russian word forms: a stemmer, not lemmas, and no new dependency. Aliases cover the words it gets wrong.
- The search text is never one raw phrase: the last two or three phrases with the root section and open section titles in front, or the keeper's question title.
- Every lookup is logged from the start: the query, the results, and what you clicked, pinned or dismissed.
- Fine-tuned embeddings come later, decided after a few weeks of real use and trained from the lookup log.
- Test sets only for critical parts: about 20 questions that must find the right note (`store-50`), and questions to you that must be marked as such. The rest is judged in real calls.
- Index, search and import live in one module with three operations: search, add and read. The hub calls it and holds no knowledge base logic. The command line uses it now; the personal assistant gets a tool server on the same module later. Scope is enforced inside the module, whichever side asks.
- The index, the split between the desk and the store, the stemmer and `store-50` are built (pull requests #5 and #6). One phrase with the two titles in front is built (pull request #8). `sufler add` without PDF, the module boundary for a tool server and the rest of the rules on the Knowledge base page are built (Next, task 4), and so are the query of two or three phrases and the lookup log (Next, task 5).

## 10. Answers

- Answers without a click are skipped for now. The architecture is prepared for them.
- Built as preparation (pull request #9): replies that stream, a model chosen per stage, and a writer call that can be cancelled.

## Still open

- Tune the embedding threshold.
- Review TinyASR.
- Run the two roles on the laptop and the server, and check the folder sync and the move to the server's speech (task 8).
- The coding view.
- 5 real calls for milestone 1.

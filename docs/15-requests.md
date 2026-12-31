# Requests

Every enhancement and decision asked for from 2026-12-30 to 2026-12-31, grouped by subject. Each group says what is not built yet. When a request and another page or the code disagree, the request wins.

The page [schemes.html](schemes.html) draws how the data, the context for the models, the window and the names must work. Open it in a browser.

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
- Not built yet: splitting a piece when the voice changes (fast turns currently put both speakers in v1).

## 3. The window during a call

- No transcript during a meeting or interview. Show only relevant and associated information, one step ahead.
- The start view is a sticker desk: subjects prepared from agenda.md and notes, plus subjects from stored meetings of the same title.
- Meeting and interview layouts differ, but tiles and words must look the same in both.
- Words sit beside the tiles instead of a separate word cloud. They help pick the right section by how they relate to the meeting or section subject, not by how often they are said.
- Tile sizes: word, sticker, card, large. At most 2 large tiles and 5 cards (the oldest shrinks). A tile fades one size after 120 s; a gathered or pinned tile does not fade.
- Pin, dismiss, and a counter for new tiles. Pointer over the tiles freezes changes driven by the talk.
- Every tile shows its × at all times, not only under the pointer. Not built yet: the × shows on hover.
- Dismiss is a signal: a dismissed subject counts as not useful and does not come back in that call.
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
- Not built yet: the open section and its root theme go in front of the phrase before it is embedded, and tiles tied to the open section get a signal multiplier.

## 5. Level-2 details

- A gathered tile grows an explanation, an example and sources, written by a sub agent from my notes and what was said (win-02, win-03). One call per tile.
- Open: stream the details, add a diagram, measure the 2 s target.

## 6. Interviews and presets

- Interview types are packs. Data Scientist is the default; the type is picked at the start (win-07, win-14).
- Changing the type during the call swaps the note tiles to the new pack.
- The last preset (meeting or interview, profile, type) is remembered per title. You type or pick a title, press Listen to sound, and Sufler offers that title's preset; it listens once you confirm (win-11). A private call leaves no trace.
- A series is the meetings with the same title. The people in the brief are those labelled in earlier meetings of the series.
- Not built yet: the Interview profile.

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
- Not built yet: the index, the split between the desk and the store, and the rules on the Knowledge base page.

## 10. Answers

- Answers without a click are skipped for now. The architecture is prepared for them.
- Not built yet, as preparation: replies that stream, a model chosen per stage, and a writer call that can be cancelled.

## Still open

- Tune the embedding threshold.
- Build the Interview profile.
- Embed a note's full text, not only its title and key words.
- Split a piece when the voice changes.
- Review TinyASR.
- 5 real calls for milestone 1.
- The coding view.
- The index for 10,000 files, and how Russian word forms are matched.
- Is the title of an interview the company name, so a second round finds the first?
- Which tool keeps the folder in sync between the laptop and the server.

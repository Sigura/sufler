# Build order

Each piece is useful alone and ends with its scenarios passing.

| Piece | Gives | Scenarios |
|---|---|---|
| 0. Fixtures | the recordings every scenario needs | none; it ends when the fixtures exist. The caption-printing extension of the first plan is dropped |
| 1. Hub with the event log, bare page, replay mode, one provider adapter for the summary, the Company and Private profiles | text from a replayed log, and from live sound once piece 7 is in; the name alert; `transcript.md` and `summary.md` after each meeting, with meeting text sent only where its profile allows | cap-03, cap-05, win-08, kb-06, arch-01, arch-02 |
| 2. Outline with agenda | sections | sec-01 to sec-07 |
| 3. The window: presets, cards at levels 0 and 1, default pack | answers from one provider with the local fallback | ans-01, ans-02, ans-05, ans-06, ans-07, ans-11, win-01, win-05, win-07, win-09, win-11, win-17, ui-01, ui-03, ui-05, arch-04 |
| 4. Gather and divide, the deep dive sub agent, the card limit, pin and dismiss | tiles that grow and do not pile up | win-02, win-03, win-04, win-10, win-15, win-16 |
| 5. Coding tasks: capture from the bound task source by screenshot and selection, tabs, solving, checker | the coding space | code-01 to code-11, code-14, win-13, win-18, win-19 |
| 5b. Coding page extension (optional), needs piece 5 | the task and the whole code read from the bound tab, each change sent to the hub, your code compared with the checked solution | code-12, code-13, code-15, code-16, code-17 |
| 6. Subtitles and two-language cards | live translation of others' speech | tr-01 to tr-06, tr-09 |
| 7. Capture service and speech service | text from sound for every app and mixed-language calls, selection, screenshot, the sound check, the warning when the window sits on the meeting screen | cap-01, cap-02, cap-04, cap-06, cap-07, cap-08, tr-07, ans-03, win-06 |
| 8. Knowledge base, summary, Telegram | Markdown files, index, search | sto-01, sto-02, kb-01 to kb-05, kb-07 to kb-10, ui-02, ui-04, tr-08, arch-03 |
| 9. Packs, interview types, subject documents with tags, the signals that size the tiles, the "next" forecast, search, the Interview and Personal profiles | tuned meetings, rehearsal on a recording | pack-01 to pack-09, ans-04, ans-09, ans-10, ans-12, win-12, win-14, flow-01, flow-02 |
| 10. Voice groups | Person 1, 2, 3 per meeting, your labels, saved labels as suggestions | ppl-01, ppl-02 |
| 11. Wayland | the Desktop interface for Plasma 6 | way-01 |
| 12. Preparation: likely questions, the brief, rehearsal with a model as interviewer, the score | a call you come to prepared | prep-01 to prep-05 |

Order since 2026-12-30: 0, 1, 2, then 7 and 10, then 3 onward. Meeting text comes from sound only; the optional extension of piece 5b reads the coding task page only. Piece 5 ends on its own scenarios without 5b. Pieces 1 and 2 are built. Pieces 7 and 10 are built: the page's sound controls pass a browser test with a stand-in speech engine, and the caption and extension code is removed from the repository. They wait for a run with the real models and a test in real calls.

Piece 12 needs pieces 8 and 9, and can come before piece 11.

The index of piece 8 comes before pieces 5 and 9. Without it every note is a tile, which works for about a hundred notes and not for the 10,000 files the Knowledge base page asks for.

Piece 6 is built in two parts. The subtitle strip (tr-01 to tr-04) needs only the phrases from sound and one call per phrase, so it comes in milestone 2. Two-language cards and `Say it in English` (tr-05, tr-06, tr-09) come in milestone 4.

The profiles are split too. Piece 1 already sends meeting text to a provider for the summary, so the Company and Private profiles are built there, before the first real company call. The Interview and Personal profiles stay in piece 9.

## Milestones

A milestone groups pieces around something you use in real calls. It has no date. It ends when the scenarios of its pieces pass, its numbers are measured, and its own exit rule holds. Then you decide what comes next.

| Milestone | Pieces | You can then | Ends when |
|---|---|---|---|
| 1. Live transcript from sound | 0, 1, 2, 7, 10 | follow any call (Meet, Teams, Zoom, mixed languages) as text with voice groups, sections and a name alert, and get `transcript.md` and `summary.md` | you have used it in 5 real calls |
| 2. Meeting helper | 3, 4, the subtitle strip of 6 | get cards with answers, focus on one, read subtitles | the three target times on the Sections page are measured on `meet-30` |
| 3. Interview helper | 5, 8, 9, 12, and 5b as optional | read coding tasks, use your tagged notes, prepare and rehearse | flow-01 passes: `interview-20` from start to summary with no input from you; it does not wait for 5b |
| 4. Rest | the rest of 6, 11 | two-language cards, run on Wayland | each piece ends on its own; there is no shared exit |

Milestone 1 can be used in company calls only after the first two open questions below are answered. Until then, use it in personal calls.

## Progress

State on 2027-01-01, from the pieces above, the tasks on the Requests page and the code. It says what is built, not what was used in real calls.

✅ built and merged · 🟡 built, waits for a run with the real models or real calls · 🔨 in an open pull request · ⬜ not started

| Milestone | # | Step | Task | | Main features |
|---|---|---|---|---|---|
| 1. Live transcript | 1/5 | pieces 0, 1 | hub, event log, replay, profiles | ✅ | log, replay, Company and Private, name alert, `transcript.md`, `summary.md` |
| 1 | 2/5 | piece 2 | outline with agenda | ✅ | sections, agenda, compact form |
| 1 | 3/5 | piece 7 | capture and speech | 🟡 | microphone and monitor, silero and whisper, cut at 6 s and where the voice changes |
| 1 | 4/5 | piece 10 | voice groups | 🟡 | Person 1, 2, 3, labels, suggestions |
| 1 | 5/5 | exit | 5 real calls | ⬜ | waits for a run with the real models |
| 2. Meeting helper | 1/3 | piece 3 | window, presets, cards | 🟡 | tile desk, presets, level-2 details, answers prepared (#9), Mermaid diagrams in level-2 details; no answer card yet |
| 2 | 2/3 | piece 4 | gather, divide, pin, dismiss | ✅ | dismiss spreads, near duplicates merge, order (#14) |
| 2 | 3/3 | piece 6, part 1 | subtitle strip | 🔨 | live translation by any provider or a text2audio model (#35); GigaChat by default, nllb as fallback |
| 3. Interview helper | 1/4 | pieces 5, 5b | coding tasks, extension | 🔨 | extension: bound tab, visible text, editor code, where you work, screenshot through a vision model; laptop checks for capture and selection; coding view with tabs, versions, streamed solution and your code against it; no checker, no column view (win-19) |
| 3 | 2/4 | piece 8 | knowledge base | 🟡 | index, search, `sufler add`, lookup log (#5, #6, #12, #13); no Telegram |
| 3 | 3/4 | piece 9 | packs, signals | 🟡 | Data Scientist pack, type changed during the call, signals size the tiles, the Interview profile; no Personal profile |
| 3 | 4/4 | piece 12 | preparation | 🟡 | brief, series by tag or title (#15); no likely questions, no rehearsal |
| 4. Rest | 1/1 | pieces 6 part 2, 11 | two-language cards, Wayland | 🔨 | two-language cards: a card's line in the language the others speak, through the subtitle strip's translators; `Say it in English` (tr-06) and Wayland not yet |
| Next | 1–7/12 | tasks 1 to 7 | matching, answers, sources, kb module, lookup log, tiles, series | ✅ | #8 to #16 |
| Next | 8/12 | task 8, step 1 | order of speech options | ✅ | server GPU, laptop GPU, laptop CPU on mains, move without stopping the call (#17) |
| Next | 9/12 | task 8, step 2 | kept sound | ✅ | encrypted, transcribed later, calls that wait for their text (#17) |
| Next | 10/12 | task 8, step 3 | no CPU work on battery | ✅ | embeddings skip the laptop's CPU, the index waits for mains power (#18); your choice in `settings.json` (#19) |
| Next | 11/12 | task 8, step 4 | one command per role | 🟡 | `sufler serve --role`, `devbox serve` with `--peer` (#18); checked in one container, not on the two machines yet |
| Next | 12/12 | task 8, step 5 | the small model only on your OK | ✅ | Start, Dismiss and Always HQ in the top bar (#19) |

| Milestone | ✅ | 🟡 | 🔨 | ⬜ | Tasks |
|---|---|---|---|---|---|
| 1. Live transcript | 2 | 2 | | 1 | 5 |
| 2. Meeting helper | 1 | 1 | 1 | | 3 |
| 3. Interview helper | | 3 | 1 | | 4 |
| 4. Rest | | | | 1 | 1 |
| Next | 11 | 1 | | | 12 |
| All | 14 | 7 | 2 | 2 | 25 |

## Open questions

| Question | Why it matters |
|---|---|
| Which provider does the company allow for meeting content? | sets the Company profile; blocks company calls from milestone 1 on |
| Is it allowed to keep transcripts of company meetings on your own server? | sets what the Company profile stores; blocks company calls from milestone 1 on |
| Which speech model handles English and Russian in one call well enough? | mixed calls depend on it; needs a test on `mixed-10` |
| Is faster-whisper on cut pieces fast enough, or is a streaming engine needed? | the delay target depends on it; needs a test on the laptop GPU |
| Is a vision model's reading of a screenshot good enough for code? | coding tasks depend on it without the extension; needs a test on `code-pages` |
| Who adds the `desktop` role to devbox, and when? | pieces 3 and 7 are built and tested in it, and devbox has no such role today |
| Which findings of `llm_coder` and `burnish` carry over to the review and polish passes? | sets the reviewer's prompts, the round limit and the polish model |
| Do documents about named colleagues, such as team self reviews, stay with local models for answers too? | they are in the company scope, which may allow an outside provider; decides whether a note needs a local only mark |
| Which tool turns a PDF into Markdown for `sufler add`? | it is a new dependency; without it only Markdown and text are added |
| New dependencies to approve, listed on the Architecture page | none is added without your yes |
| Is the browser extension approved as a new part and dependency? | piece 5b starts only after your yes |
| Does the platform you interview on allow a browser extension? | without it, the task is read from screenshots and the selection |

## Not checked yet

- That the real speech models run on the laptop's RTX 4090 next to the hub, and that voice grouping holds at the chosen thresholds.
- That a browser window in app mode can be kept from taking the keyboard on Plasma 5.27.
- That the headphone monitor source records cleanly next to the microphone on this laptop.
- That the phone's browser lets a page vibrate. iPhone browsers may not.
- That Python in WebAssembly runs a typical interview solution fast enough, and that the worker can be kept without network access.
- Everything on the Wayland page.
- That Monaco's full text can be read from an extension in the laptop's own browser. In Playwright's Chromium it is, with a script inside the page (tests/test_extension.py), as are CodeMirror 6 and Ace.
- That the primary selection holds all the code after Ctrl+A in Monaco. Run `scripts/laptop-check-selection.sh` on the laptop.
- That a window can be captured while another one covers it on Plasma 5.27. Run `scripts/laptop-check-covered.sh` on the laptop; in the container a covered window was captured whole and a minimized one not at all.
- That the test browser can map meet.google.com, teams.microsoft.com and zoom.us to the local test server.
- That the browser's one-tab permission keeps the extension reading the bound tab while another window is active. In Playwright's Chromium it goes on reading while another tab is in front; another window on the laptop is not checked.
- That a screenshot of the bound source can be taken and compared every 2 seconds without a delay you notice. Run `scripts/laptop-check-shot-interval.sh` on the laptop.
- That cutting a piece at the quietest point near 6 seconds keeps words whole and the speech text as good as on full phrases.
- That search over 10,000 files stays under 0.2 seconds on the laptop, and that the first index of them is built in an acceptable time.
- Real delays and costs of any step.

Checked in a container on Ubuntu 24.04: KWin starts on a virtual display; `wmctrl`, `xdotool`, `xclip` and a screenshot work there; a file played into a virtual PulseAudio device is recorded from its monitor. PipeWire's own session manager did not start in the container, so tests there use PulseAudio.

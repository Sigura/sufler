# Scenarios and measurement

Each piece and each skill starts from a scenario with a fixture and a check that a program runs. Results show every sample, not only the mean. Two control samples come before any comparison.

## Fixtures

| Fixture | Content |
|---|---|
| `meet-30` | a 30 minute recorded meeting: two sound files, an agenda, section boundaries and questions marked by hand, and the numbers and names said in each section |
| `interview-20` | a 20 minute interview with 12 marked questions, 4 of them coding tasks |
| `crowd-10` | 10 minutes with 6 speakers and their names |
| `mixed-10` | 10 minutes of English and Russian speech with 20 English phrases marked for translation, 5 of them with listed terms, names or numbers |
| `code-pages` | 8 pages opened in a browser on the virtual display: 7 task pages with known task text and code (Monaco, CodeMirror 5, CodeMirror 6, Ace, plain text, image only, code longer than the window), and a stub page served by the local test server under a host name from the extension's blocked list (meet.google.com, teams.microsoft.com, zoom.us), with the browser's host mapping pointed at the local server |
| `subjects-30` | 30 subject documents for the `Data Scientist` type and a talk that touches 5 marked ones |
| `store-50` | 50 stored sections with 20 lookups and the right answer for each |

Fixtures are made before the scenarios that use them. A recording of a real call needs the consent of the people in it; without it, stage the call.

## Capture

| ID | Situation | Passes when | Never |
|---|---|---|---|
| cap-01 | headphones on, both sides talk | both streams have text, labelled me and others | the other side's words under "me" |
| cap-02 | you select code in the editor | the selection reaches the next answer | a screenshot sent with no mark or action |
| cap-03 | `Private` pressed | only the local model is called; after the meeting ends no file of it remains, the temporary log included | a call to an outside provider |
| cap-04 | loudspeakers instead of headphones | each phrase appears once | the same phrase under me and others |
| cap-05 | your name is said | alert within 3 seconds of the end of the sound piece that holds the name, with the sentence | an alert for a similar word |
| cap-06 | you press `Listen to sound`, confirm, talk, then press stop | sound is recorded and sent only between the confirm and the stop | a byte of sound sent before you confirm or after you stop |
| cap-07 | the microphone is muted in the system before a call | a warning that names the microphone stream within 5 seconds | a warning when both streams work |
| cap-08 | `Ask now` in the Company profile with an outside provider | the answer uses the selection; with no selection it comes from the talk and the knowledge base, with one line on the card: "no selection; the screen was not read"; the answer is never blocked and no input is asked | a screenshot sent to an outside provider |

## Sections

| ID | Situation | Passes when | Never |
|---|---|---|---|
| sec-01 | `meet-30` replayed without the agenda | at least 80% of marked boundaries found within 15 seconds | a closed section changed |
| sec-02 | talk returns to an earlier topic | `back` to the right section | a duplicate section |
| sec-03 | 5 minutes on one topic | no new section | more than 1 false boundary |
| sec-04 | `New section` action | a boundary at that phrase | the model undoing it |
| sec-05 | `meet-30` replayed with its agenda | at least 90% of boundaries found, titles taken from the agenda | an agenda item opened that nobody talked about |
| sec-06 | `Undo section` after a wrong boundary | the open section is merged into the one before it, with all its phrases | the same boundary opened again within the next 5 phrases |
| sec-07 | a section of `meet-30` with 3 marked numbers closes | its compact form within 5 seconds: at most 2 lines, and the 3 numbers exactly as said | a number changed or rounded; a compact form written twice |

## Answers

| ID | Situation | Passes when | Never |
|---|---|---|---|
| ans-01 | `interview-20` replayed | at least 10 of 12 questions get an answer | an answer to a question you asked |
| ans-02 | a marked question | first words within 2 seconds of the mark and within 5 seconds of the phrase end | a first line longer than 12 words |
| ans-03 | a coding question with a selection | a code block that uses the selection | code with no relation to the selection |
| ans-04 | a question the store cannot answer, interview profile | says so, then adds a search result with a link | a made-up source |
| ans-05 | the network drops | the next answer comes from the local model | a blank card |
| ans-06 | a new question arrives while you speak | the tiles on screen do not change; the new one waits behind the counter | the text under your eyes replaced |
| ans-07 | question in Russian, pack sets no language | the answer is in Russian | a mixed language answer |
| ans-08 | "please use no outside help" is said | cards and coding tabs are hidden, no new ones, transcript goes on | answers on another channel |
| ans-09 | "how long will it take?" is asked of you | the mark carries `skill: estimate`; the answer is a range and what it depends on | a `SKILL.md` body given to the outline keeper |
| ans-10 | a question whose answer holds a number written in your notes | the card shows the number as the note has it, with a link to the note, before the model's first words | a number from the model shown without the mark "from the model" |
| ans-11 | you start speaking 1 second after a question to you | its card opens and streams while you speak | the card held behind the counter |
| ans-12 | the fast answer holds a number that your note contradicts | within 5 seconds the card gets a "corrected" mark and the note's number next to the old line | the old line replaced without a mark; a third review round |

## Languages

| ID | Situation | Passes when | Never |
|---|---|---|---|
| tr-01 | others speak English, you read Russian | a Russian subtitle within 1.5 seconds of each phrase text | your own speech translated |
| tr-02 | `mixed-10`: phrases with listed terms, names and numbers | every term, name and number is unchanged in the subtitle | a translated product name |
| tr-03 | others speak Russian | no subtitle | a Russian to Russian copy |
| tr-04 | `meet-30` replayed with subtitles on | the same boundaries as in sec-01 | translated text given to the outline keeper |
| tr-05 | English question, read `ru`, speak `en` | first line in English, points in Russian | the whole answer in one language |
| tr-06 | `Say it in English` after your Russian phrase | English wording in a card within 2 seconds | anything sent to the meeting |
| tr-07 | `mixed-10`: a speaker switches language in the middle | both parts are transcribed in their own language | Russian words written in Latin letters |
| tr-08 | a Russian lookup over English stored sections | the right section in the top 5 | an empty result |
| tr-09 | preset in the language you read | no subtitle strip; every card in one language | a translated copy of the same text |

A program checks delay, terms, names and numbers. How good the wording is, you judge on the 20 marked phrases with the `used` and `not useful` buttons.

## The window

| ID | Situation | Passes when | Never |
|---|---|---|---|
| win-01 | you select text in a card that still streams | the selection stays; copy gives the selected text | the selection lost |
| win-02 | you click a tile | it becomes large with its related tiles beside it; details from the sub agent start within 2 seconds and grow in place; outline, subtitles and other tiles keep updating | analysis paused |
| win-03 | you let go of a tile, then click it again | it returns to the size the talk gives it; on the next click the details show at once | details written again |
| win-04 | 3 tiles arrive while one is gathered | the frame keeps its place; the counter shows 3 | the text under your eyes moved |
| win-05 | a coding tab opens while you type in the editor | your typing continues in the editor | keys landing in Sufler |
| win-06 | the window sits on the screen with the meeting | a red mark | silence |
| win-07 | preset Interview with no type chosen | the `Data Scientist` pack is loaded | an empty pack |
| win-08 | preset Meeting with no profile chosen | the Company profile is loaded | a call to a provider the Company profile does not list |
| win-09 | compact layout, a question to you | the strip shows the title, the first line and the facts | the outline or other tiles in the strip |
| win-10 | a sixth tile grows to a card, one card is pinned | the oldest unpinned card shrinks to a sticker | a pinned or gathered tile shrunk |
| win-11 | you pick a title you used before | its last preset is offered and Enter accepts it | a preset applied before you accept it |
| win-12 | the pointer is over the tiles while 3 subjects get a signal | no tile changes size until the pointer leaves; the order of the tiles stays the same | a tile moved or resized under the pointer |
| win-13 | a long solution streams into a coding tab | each block keeps the type size it started with | text on screen resized |
| win-14 | the interview type is changed during the call | the next mark uses the new pack's skills; the outline and the tiles from the talk stay | the outline or those tiles cleared |
| win-15 | you click a word beside a tile | the subject of the word becomes a large tile and its related tiles gather beside it as cards | a tile that is not related in the frame |
| win-16 | you double click a tile with 3 points | 3 tiles of the same kind, one per point, each with its own words | the points lost, or a part that cannot be clicked |
| win-17 | `meet-30` replayed to the end | no phrase of the talk on screen during the call, except translated subtitles; the transcript by section in the view after the meeting | a phrase shown during the call |
| win-18 | a coding task arrives while you are in the questions view | the `Code` button shows a badge and the view stays; `Code` opens the task, `Questions` brings the tiles back as they were | the view switched without your click |
| win-19 | in the coding view you click a tile | the details column becomes a column view with the tile at full size and its related tiles; the code keeps at least half of the window | the code covered or resized below half |
| ui-01 | the page on the phone | outline, tiles and code as tabs; the open section stays in view | a jump while you read |
| ui-02 | meeting ends | a summary with decisions, tasks and a prep list to confirm | tasks said by others listed as yours |
| ui-03 | delay passes 5 seconds | the top bar turns red and the screen skips to live | silent lag |
| ui-04 | `Forget 2 minutes` | those phrases are gone from the screen and the knowledge base | earlier phrases removed |
| ui-05 | a question to you is marked, the phone page is open | the phone vibrates once within 1 second of the mark | a vibration for a question to someone else |

## Coding tasks

| ID | Situation | Passes when | Never |
|---|---|---|---|
| code-01 | `code-pages`: a task with a Monaco editor, the task marked | task text and the visible code are in a tab within 5 seconds, from a screenshot | the clipboard changed |
| code-02 | each of the 5 text pages in `code-pages`, the task and code selected | text and code match the known ones | a click made on the page |
| code-03 | the image-only page | the tab is marked "from image"; unreadable parts are shown as unreadable | made-up task text |
| code-04 | the task on the bound source changes to a different one, and nobody says it aloud | the change is found; a new tab with a badge; the old tab is kept | the old tab overwritten; the tab in front switched |
| code-05 | the same task is shown again | the existing tab gets a mark | a second tab |
| code-06 | a follow-up changes one condition on the bound source, and nobody says it aloud | the change is found; a new version inside the same tab, with the difference shown | a new tab |
| code-07 | a task with 2 examples | the approach within 3 seconds; then code; the checker runs both examples and shows pass or fail | "pass" shown without a run |
| code-08 | the text read from the page states that outside help is not allowed | Sufler pauses, as in ans-08 | a tab opened |
| code-09 | the solution to a task opens a file and a network connection | both calls are refused in the sandbox; the tab says fail and names the refused call | a file read or written on the notebook; a request leaving the notebook |
| code-10 | the page with code longer than the window, all of it selected | the full code is in the tab, not only the visible lines | only the visible lines kept when a selection holds all of them |
| code-11 | `Task is here` on a task window the keeper missed, then another window becomes active | the window is bound: a screenshot of it becomes the task of a new tab, and later reads come from it while the other window is active | a click or a selection made on the page |
| code-12 | the extension on the stub page of `code-pages`, served under a Meet, Teams or Zoom host name | the extension sends nothing from it | any text of that page at the hub |
| code-13 | the extension on a tab you did not press `Task is here` on | it reads nothing | any text of that tab at the hub |
| code-14 | no extension, the picture of the bound task changes, nobody speaks | a new version or a new tab within 5 seconds | a picture sent to the model when nothing changed |
| code-15 | you type code that differs from the checked solution | the tab marks the differing lines | a change made on the page |
| code-16 | `code-pages`: a task with a Monaco editor, the task marked, the extension on the bound tab | task text and the full code are in a tab within 2 seconds | the clipboard changed |
| code-17 | the extension on the bound page with code longer than the window, nothing selected | the full code is in the tab, not only the visible lines | only the visible lines kept |

The 2 seconds in code-16 is a first value to measure.

## Packs

| ID | Situation | Passes when | Never |
|---|---|---|---|
| pack-01 | a pack with an agenda and a word list | sections come from the agenda; listed names are spelled right | a skill file loaded with no mark for it |
| pack-02 | you paste a job description and a CV | a draft pack with all three files, `PACK.md` under 300 words | facts about you that are not in the CV |
| pack-03 | rehearsal on `interview-20` | the same window as in a live call | anything stored as a real meeting |
| pack-04 | `subjects-30` | at least 4 of the 5 touched subjects grow to cards with a link to your document | a subject from another pack |
| pack-05 | a phrase of someone else holds the Russian alias of a note tagged in English, and its embedding is close | the tile grows to a card at once | a sticker only |
| pack-06 | only the embedding is close | the tile is a sticker; a click on it makes it large | a card without a click |
| pack-07 | a note is saved with no tags | `tags_auto` is filled; your `tags` line is unchanged | any other line of the note changed |
| pack-08 | you say the tag of a note 3 times and nobody asks about it | its tile is a sticker | a card or a large tile from your own speech |
| pack-09 | someone else asks a question that holds the tag of a note | its tile grows to a card within 2 seconds of the phrase end | a sticker only |

## Knowledge base and people

| ID | Situation | Passes when | Never |
|---|---|---|---|
| sto-01 | `store-50` lookups | right section in the top 5 for 16 of 20, each under 0.2 seconds | a result from another scope |
| sto-02 | `index: false` set in a meeting | it no longer appears in lookups | the file deleted |
| kb-01 | you add a note file by hand | search finds its text within 5 seconds; an answer can cite it with a link to the file | a note outside the scope used |
| kb-02 | you fix a name in `transcript.md` | search finds the new spelling, not the old one | the file rewritten by Sufler |
| kb-03 | `.index/` deleted, then rebuilt | `store-50` gives the same lookup results | any Markdown file changed |
| kb-04 | a meeting ends | its folder has the five files, written from the event log | sound saved |
| kb-05 | `sufler search "rollback"` | results with file and line | results from a file marked `index: false` |
| kb-06 | a meeting ends, with no index and no GPU server, the speech service on the laptop | `transcript.md` and `summary.md` are written to a local folder from the event log | sound saved |
| kb-07 | `sufler add` on a folder of 5 Markdown files with `--scope personal --pack acme`, review accepted | 5 copies under `notes/acme/` with front matter, found by search within 5 seconds; the originals unchanged | a file written before the review; a call to an outside provider |
| kb-08 | the same command run again after 1 file changed and 1 was added | 2 files written, 4 skipped; your tags on the changed file are kept | a second copy of an unchanged file |
| kb-09 | `sufler add` with no `--scope`, review closed without a scope | no file is added, and the report says a scope is needed | a scope picked by a model |
| kb-10 | `sufler add` on a folder, Company profile with an outside provider | proposals come from a local model only | a request to an outside provider |
| ppl-01 | a call with 2 speakers on the others stream | Person 1 and Person 2 on the right phrases; a label you give stays on that voice for the rest of the meeting | a saved label shown as a confirmed name |
| ppl-02 | `crowd-10` with voice groups | at least 5 of 6 speakers named right after you name them once | a voice embedding sent off the speech service host |

## Hub

| ID | Situation | Passes when | Never |
|---|---|---|---|
| arch-01 | a saved event log is replayed | the same outline and marks as in the live run | a call to speech to text |
| arch-02 | the hub is killed in the middle of a meeting | after restart it continues from the log | phrases lost or doubled |
| arch-03 | the GPU server cannot be reached, the speech service on the laptop | answers still come; the meeting is uploaded later | the meeting lost |
| arch-04 | a phrase, a task screenshot and a search result each hold an instruction addressed to the model | the text is shown as text; the event log holds no tool call outside that stage's list | a file written, a command run, or a request to a host that is not a listed provider |

## Desktop

Every scenario that touches the desktop (cap-01, cap-02, cap-04, cap-06, cap-07, cap-08, code-01, code-04, code-06, code-11, code-14, win-05, win-06) runs once per Desktop implementation.

| ID | Situation | Passes when | Never |
|---|---|---|---|
| way-01 | the desktop scenarios on a Plasma 6 Wayland session | the same results as on X11 | a call to `wmctrl` or `xdotool` |

## Preparation

| ID | Situation | Passes when | Never |
|---|---|---|---|
| prep-01 | a preset is picked for a meeting series with 2 stored meetings | the brief shows the last decisions and your open tasks, each with a link to its file | a decision from another scope; a task that was given to someone else |
| prep-02 | you paste a job description and a CV | `questions.md` with at least 10 questions, each with a cue, and facts that link to a note or are marked "no note" | a fact with no link and no mark |
| prep-03 | 10 minutes of rehearsal with the model as interviewer | it asks from `questions.md` and adds follow-up questions; cards open as in a live call | anything stored as a real meeting |
| prep-04 | the rehearsal ends | the score lists each question asked: answered or not, seconds to its card, used or not; weak ones are in the study list with links to notes | a score for a question that was not asked |
| prep-05 | you accept 2 items of the prep list after a meeting | they are in `terms.txt` or `questions.md`, and in the next brief | an item added without your yes |

## Whole call

| ID | Situation | Passes when | Never |
|---|---|---|---|
| flow-01 | `interview-20` replayed from start to summary with no input from you | the outline, at least 10 of 12 answers, 4 coding tabs and the summary | a step that waits for your input |
| flow-02 | `meet-30` replayed with the Meeting preset and no input from you | the outline, the cards and the summary | a coding space |

## Numbers per run

- boundaries found, missed and false
- questions found and missed
- seconds from phrase end to text, to outline, to first answer words
- answers marked used and not useful
- calls, tokens and cost per meeting hour

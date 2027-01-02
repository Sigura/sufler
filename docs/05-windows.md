# The window

Sufler is one window. You put it on a screen you do not share, and it stays there. The same layout opens as a page on the phone and the second notebook.

The window never shows the transcript. You hear the talk; the window shows what helps with it: subjects prepared for the call, what was said about them before, and what may come next. The transcript is still written, for the stages and for the stored files.

## Tiles

Every subject Sufler has for the call is a tile: one you prepared, one taken from stored meetings, or one that came up in the talk. Nobody knows in advance how a call will go, so before it starts all the predicted subjects are on screen. Once the call runs, the tiles close to the talk grow and show more, and you see what is likely in the next 40 seconds.

| Tiles | From |
|---|---|
| Agenda | one per item of `agenda.md` |
| Last time | decisions and open points of the last meeting in the series |
| Your tasks | open tasks for you, with dates |
| People | one per person labelled in earlier meetings of the series: what they asked or decided before |
| Prepared subjects | your subject documents for the pack, and for an interview the cues from `questions.md` |
| From the talk | questions to you, and subjects that no other tile covers, found by the outline keeper; the title is the keeper's wording, never the phrase; a question to you arrives large, a task or design question as a card, any other subject as a sticker |

A tile has one of four sizes. The size says how close the subject is to the talk now. The signals that set it are on the Packs page.

| Size | Shows | When |
|---|---|---|
| Word | the title in small type, beside the tile it is closest to | no signal |
| Sticker | the title and one line | before the call; in the call, after a weak signal |
| Card | the answer line and up to 3 points | after a strong signal, or gathered by your click |
| Large | the points, the exact facts and a link to your note | the subject of the talk now |

| Rule | Detail |
|---|---|
| Before the call | every tile is a sticker; agenda items and your tasks are cards |
| Words | a tile shows the words closest to it above and below: 2 by a sticker, 4 by a card, 6 by a large tile, the closest next to the tile; closeness is the key words two tiles share plus the phrases that gave both a signal; a word with no close tile, or over the count, keeps its place in the order |
| Colour | the colour of the edge says which group of the first table the tile belongs to |
| Next | a tile expected in the next 40 seconds has a dashed border and the mark "next" |
| Limit | at most 2 large tiles and 5 cards; when a sixth card arrives, the oldest one shrinks to a sticker |
| Fading | a tile with no new signal for 2 minutes shrinks one size, down to a word |
| Place | tiles keep their order; a change of size never reorders them |
| Mouse over | no tile changes size while the mouse pointer is over the tiles |
| New tile | a tile that appeared or changed size less than 0.3 seconds ago ignores a click |
| While you speak | tiles do not change, except the tile for a question asked before you began to speak |
| Pin | a pinned tile keeps its size for the whole call: it neither grows, fades nor gives way to the limit, though it still counts in it; `Pin` on the tile, or P with the pointer over it, pins it and again lets it go |
| Dismiss | Delete with the pointer over a tile, or × on it, removes a tile; it counts as not useful, and the subject does not come back in this call. Every tile shows its × at all times. The rules are under Dismiss below |
| Near duplicates | two tiles that say nearly the same thing merge into one |
| Scope | Company and Personal tiles never mix |
| Same look | tiles look and behave the same in the meeting and interview layouts; only what fills them differs |

The "next" mark is a forecast, and each preset makes it from different material.

| Preset | "Next" comes from |
|---|---|
| Interview | the sections likely to come next, from `questions.md` and the type's topics; terms the interviewer just used |
| Meeting | subjects linked to the open section in stored meetings: decisions, open tasks, people |

## Presets

You pick a preset before the call. You know what the call will be, so nothing is guessed. Sufler remembers the last preset for the title you type or pick at the start and offers it as the default. The active window's title only orders the list of recent titles. Enter accepts it.

The language, and for an interview the type, can be changed from the top bar during the call. A new type loads its pack and skill list from the next phrase on. The outline and the tiles stay.

| Preset | You choose | Loads |
|---|---|---|
| Meeting + language + profile | the meeting language and the profile, Company or Personal; Company is the default | that profile, a meeting pack, the meeting layout |
| Interview + language | the interview language and a type | the Interview profile, the pack of that type, the interview layout |

The default interview type is `Data Scientist`. Other types are packs you add.

## Layout

| Area | Shows | Size |
|---|---|---|
| Top bar | preset, type, languages, listening state, delay, cost, actions | one line |
| Outline | the open section and its subsections as a strip of titles, then the agenda items nobody has talked about yet | one line at the top of the main area, above the tiles; in the coding view of an interview, a column at the right end, as a list |
| Earlier sections | the top-level sections the talk has left, each with its 2 compact lines, newest at the bottom; a click on one shows its subsections | a narrow column on the left; in the coding view of an interview, under the outline list at the right end; hidden at the start, until the talk leaves its first section |
| Subtitles | the last 2 phrases of others, translation only | strip under the outline; hidden when no translation is needed |
| Tiles | every subject of the call, sized by how close it is to the talk | the main area; in the coding view of an interview, a column on the right |
| Coding space | one tab per coding task | interview only: the large area on the left of the coding view |

The meeting and interview layouts place the outline and the earlier sections the same way. When a top-level section closes, it moves from the strip to the column as one entry, its subsections folded into it. When the talk goes back to it, it returns to the strip.

A meeting has no coding view. On the phone the areas become tabs: outline, tiles, code.

## Compact layout

Looking at another screen shows on camera. The compact layout is a narrow strip that you put under the camera, so your eyes stay near it. It shows the listening state and, for the largest tile, the title, the first line and the facts. The `Compact` action switches between the strip and the full window.

## Dismiss

A dismiss is a negative signal. It counts fully on the tile and, with less weight, on its siblings: tiles with shared key words, a close meaning or the same source document. A key word on more than 3 tiles of the desk (`broad_key` in `settings.json`), dismissed ones included, names no subject (a tag such as `python` on most notes), so it makes no siblings. Without that rule, two dismisses on a desk where 8 of 12 tiles carry `python` muted 6 of the 10 tiles left.

| Rule | Detail |
|---|---|
| First dismiss | the tile is removed and does not come back in this call; each sibling needs one more signal than usual to grow |
| Second dismiss in a group | the group is muted for the rest of the call |
| Muted group | its tiles shrink to plain words; a click on a word brings its tile back |
| A question to you | one that names a muted subject brings that tile back |
| Pin or gather | pinning or gathering a sibling clears its penalty |
| This call only | across calls a dismiss is logged, not applied |
| Undo | one undo for the last dismiss |
| Tuned later | the penalty and the count of 2 are named constants, tuned after real use |

## Gather and divide

You can direct the forecast. A click tells Sufler which subject matters now, and it brings everything related to it together.

| Input | Effect |
|---|---|
| A click on a tile | the tile becomes large, and the tiles related to it gather beside it as cards in one frame; the other tiles shrink to stickers below, except pinned ones |
| A click on a word | the same, for the subject of that word |
| A second click, or Esc | lets go; sizes follow the talk again, and the sub agent stops after the level it is writing |
| A double click on a tile | divides it into tiles of the same kind, one per point, each with its own words; a part can be gathered and divided again |
| Arrow keys and Enter | move between tiles and gather one |

| Rule | Detail |
|---|---|
| Order of the related tiles | a stronger model orders them; a click can wait about 300 ms for it, tile sizes never wait |
| Strong signal | your click counts as a strong signal for the subject and for those related to it, so the next forecast starts from them |
| Details | a sub agent writes level 2 for the gathered tile, and it grows in place |
| Analysis goes on | the outline, the subtitles, other tiles and the coding tabs keep updating while tiles are gathered |
| Nothing moves under your eyes | the frame keeps its place; new tiles wait behind a counter in the frame's label and show when you let go |
| Kept | what was written stays with the tile and shows at once the next time |
| One at a time | gathering another tile moves the sub agent to it |
| Text | selectable and copyable; a tile never redraws while you hold a selection |

## What a tile holds

The content of a tile has levels, and each level is filled only when needed.

| Level | Content | Filled |
|---|---|---|
| 0 | title, 12 words at most, and one line | at once |
| 1 | the answer line and up to 3 points | at once, for questions to you and for subjects from your prepared documents |
| 2 | explanation in plain words, an example, a diagram, sources with links | when you gather the tile; a sub agent writes it |
| 3 | a deeper dive on one point | when you divide the tile and gather that part |

## Questions view and coding view

An interview has two views. The questions view is the tiles. The coding view gives the large area to the code. The talk goes on during a coding task and questions keep coming, so the tiles stay on screen in the coding view, as a column.

| Action | Effect |
|---|---|
| `Code` or `C` | switches to the coding view; the button shows how many tasks there are, with a badge for a new one |
| `Next task` or `N` | brings the next coding tab to the front |
| `Questions` | returns to the questions view |

| Rule | Detail |
|---|---|
| First task | the `Code` button appears with the first coding task; Sufler never switches the view by itself |
| Columns | left to right: the code, the tile column, then the outline column at the right end |
| Tile column | in the coding view the tiles are one column beside the code, the largest on top; below the first three, a tile is one line |
| Outline column | the open section and its subsections as a list, with the earlier sections under it |
| Click on a tile | opens the tile in the details column: the details become a column view, the way columns open in a file manager, with the tile at full size and the tiles related to it; a click in that view opens the next column there |
| Code keeps its place | the code keeps at least half of the window; when a new column in the details does not fit, the leftmost of those columns closes |
| Let go | a second click or Esc closes the columns opened from that tile; when none is left, the details show the outline again |
| Question to you | its tile arrives large on top of the column, as it does in the questions view |
| Same tiles | both views show the same tiles with the same sizes and signals; only their arrangement differs |

## Coding space

| Rule | Detail |
|---|---|
| A tab per task | the title comes from the task; the task text is shown as captured, with its source: extension, selection, screenshot or speech |
| Bound source | the task is read from the tab or window bound with `Task is here`; a change there makes a new version or a new tab with nobody saying it aloud |
| Same task again | the existing tab gets a mark; no second tab |
| Task changed a little | a new version inside the same tab, with the difference shown |
| New task | a new tab with a badge; the tab you are reading stays in front |
| Inside a tab | the task, the approach in 3 lines, the code, complexity, the check result, follow-up questions |
| Check | the strongest model a profile can reach checks the code against the examples from the task; nothing runs the code (Architecture page); the tab says pass, fail or not checked |
| Type size | chosen once for each block when it appears, from its length, in 3 fixed steps; a block on screen never changes size, and all text can be selected |
| Languages | code and names in the language of the task; comments in the language you speak |
| Close | a tab closes with its `×` or `W`; `Undo close` brings the closed tabs back, the last first |
| Your own code | with the extension, the tab compares the code you type with the checked solution and marks where they differ |

## The window itself

| Rule | Detail |
|---|---|
| Keyboard | the window never takes the keyboard from the app you type in |
| Place | you place it and it stays there; Sufler never moves it |
| Type | large, with a dark theme |

X11 cannot hide a window from screen capture, so keeping it on a screen you do not share is what keeps it out of the call. On Wayland, sharing one window keeps it out as well.

With no call running, `Free GPU` in the top bar unloads the laptop's speech and translation models at once instead of after 10 minutes idle. A call that still waits for its text, or a voice name on its way, loads the speech models again. The vision model stays until you stop it, as you started it by hand.

## Debug panel

The debug panel shows how Sufler itself is doing during the call. It is hidden at the start of every call and never opens by itself.

| Rule | Detail |
|---|---|
| Open | `Debug` at the right end of the top bar, or the backtick key while the window has focus; the same again closes it; the panel never takes the keyboard |
| Place | a drawer on the right, a third of the width, over the tiles; the tiles do not move |
| Delays | in ms, the last, the median and the worst: from the end of a phrase in the sound to its text, from the text to the outline update, from a click to the first words of the details |
| Speech | the speech option in use, the phrases from speech per minute, and the kept spans that wait for a speech service |
| Models | per stage: the provider, the model, the calls, the errors and the tokens |
| Per minute | texts embedded (one request can hold several) and searches, over the last minute and as the average of the call |
| Lookups | the last 10 searches: the time, the query, each result as file, line and closeness, and the tile it made |
| Tile under the pointer | its signals with their reasons and closeness, its sizes, its penalty and whether it is muted; the panel keeps the last tile when the pointer leaves the tiles |
| Updates | the hub sends the numbers once a second, and only while a window has the panel open |

## Report

After the call, `Report` in the view after the meeting, or `sufler report <meeting folder or events.jsonl>`, writes the numbers of the whole call into the meeting folder. The numbers come from the event log, the same way as in the debug panel, so a replayed log has a report too.

| Form | File | Holds |
|---|---|---|
| Numbers only, the default | `report.md` | the delays, speech, models and rates of the debug panel for the whole call, and how many tiles you clicked, pinned and dismissed; no phrase, title, name, query or file path: tiles by id, such as `prep-3`, and searches by their closeness only |
| Full | `report-full.md`, from `Full report` or `--full` | the same, with the queries, the files found and the tile titles |

A private call has no folder, so it has no report. A report is kept out of the index.

## After the meeting

A summary view opens for you to confirm. The same text goes to Telegram once the assistant bot exists.

| Part | Content |
|---|---|
| Summary | 5 lines |
| Transcript | the whole talk by section, with voices and times; the only place the window shows it |
| Decisions | each with the person who made it |
| Tasks for me | each with a date when one was said |
| Questions to me | each with the person who asked it, and a link to its line in the transcript, like decisions and tasks |
| Tiles and coding tabs | tiles that were a card or larger, and the tabs, marked used or not useful; you mark the ones that are still unmarked |
| Prep list | questions that got a weak answer, and words that were misspelled, offered as additions to the pack |
| Report | `Report` and `Full report` write the numbers of the call into its folder, as described under Report above |

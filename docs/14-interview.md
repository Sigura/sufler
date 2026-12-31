# An interview, step by step

How one interview goes, from your side and from Sufler's. The same flow without the coding steps is a meeting.

## Steps

| When | You | Sufler |
|---|---|---|
| Before, optional | add articles with tags; rehearse | tags and indexes them; drafts `questions.md`; shows the brief |
| Start | join the interview in any app; type or pick a title, press `Listen to sound`, pick the language and the type, confirm | shows the preset remembered for that title; listens to both sound streams once you confirm |
| Talk | listen and answer | shows the open section and its subsections in a strip above the tiles, and earlier sections in a column on the left that stays hidden until the first section closes; grows the tiles for the last topic, facts from your notes first; marks the tiles expected next |
| A question to you | answer | opens the card even if you already started to speak; a review follows the fast answer |
| A coding task appears | press `Task is here` on the task tab or window; press `Code` | reads the task from the bound source, through the extension when it runs; with nothing bound, takes one screenshot of the active window and puts a badge on `Code` that asks for `Task is here`; fills a tab: the task, the approach, the code with comments, the check result |
| Questions during the task | read the tile column beside the code, or press `Questions` | keeps sizing the tiles from the talk; a click on a tile opens it with its related tiles in the details column, as a column view |
| The task changes | nothing | finds the change in the bound source with nobody saying it aloud; a new version in the same tab, or a new tab that stays behind the one you read |
| Your notes are not enough | click the tile | has a search result ready for it |
| "Use no outside help" is said, or written in text the extension read or in a screenshot Sufler took | nothing | pauses: cards and tabs are hidden; the transcript goes on; a rule elsewhere on the page is not seen |
| The call changes kind | change the language or the type in the top bar | loads the other pack; keeps the outline and the cards |
| End | confirm the summary | writes the Markdown files; shows the summary and the prep list |

## What you may do and never have to

With no input from you, every step above still happens. Each input corrects Sufler or asks for more.

| Input | Effect |
|---|---|
| `Undo section` | a wrong section is merged back |
| A click on a tile or a word | gathers that subject with what is related to it |
| A double click on a tile | divides it into tiles, one per point |
| Pin | keeps a tile at its size; Sufler adds details to it while they are available |
| Dismiss | removes a tile that came from a wrong mark |
| `Task is here` | binds the active tab or window as the task source for the call; pressed on another window, it moves the binding |
| `Code`, `Next task`, `Questions` | switch to the coding view, to the next task, and back to the tiles |
| `Ask now` | answers the last question again with the current screenshot and selection |

## The coding area

| Rule | Detail |
|---|---|
| Where | the large area on the left of the coding view, with the tiles as a column on the right |
| Found by | the bound task source: the extension's text first, else your selection (Ctrl+A in the editor takes all the code), else a screenshot of the bound source read by a vision model, else the task as said aloud |
| Changes | found in the bound source with nobody saying them aloud: by the extension, or by a local screenshot compared on the notebook, with only a changed picture sent to the vision model |
| Shown | the task as captured, the approach in 3 lines, the code with comments, complexity, the check result |
| Type size | set once per block, from its length; never changed on screen |
| Text | can be selected and copied |
| Check | lint, then a run on the task's examples in memory only, with no file system and no network |
| Your code | with the extension, the tab marks where the code you type differs from the checked solution |

## A meeting

| Differs | Meeting |
|---|---|
| Preset | language and profile, Company by default |
| Layout | the same strip and column of earlier sections as an interview, the tiles as the main area, no coding area |
| Default skill | `context`: what was decided before, with links to stored meetings |
| Search | off in the Company profile |
| Brief | starts with "last time" and your open tasks |

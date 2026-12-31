# Overview

Sufler (суфлёр, the theatre prompter) is a dialog helper. It listens to a meeting and shows you, in real time, what is being discussed, what was asked of you, and a short answer in plain words. It is for you only. Main uses are company meetings and interviews.

This started as a plan. The Progress table in [12-pieces.md](12-pieces.md) says what is built; the sound capture and speech service have not run with the real models yet. Facts about Linux, the meeting apps and the tools are from memory unless a line says otherwise. Every time and percentage is a goal to measure against.

## The idea

You know the subject, but under pressure the exact figure, name or formula slips away. So a card does two things. It gives a cue, a few words that wake up what you already know. Next to the cue it puts the exact facts you would otherwise guess: numbers, names, dates and formulas, each with its source.

Where a picture is read faster than words, the card shows one: a table, a diagram or a formula.

## What it does

1. Gets the words of the meeting from two sound streams, with voices grouped by speaker.
2. Splits the talk into sections and subsections as it goes, helped by an agenda when you have one.
3. Marks questions and tasks addressed to you.
4. Shows subjects and answers as tiles in one window on a screen you do not share, never the transcript. Before the call every prepared subject and those from earlier meetings are on screen. During the call the tiles close to the talk grow and show more. A tile you click gathers what is related to it and grows with details while the analysis goes on.
5. Reads a coding task from the page through an optional extension, from your selection or from a screenshot, and solves it in a tab of its own.
6. Stores the transcript, the sections, the answers and a short summary as Markdown files you can edit and search.

## Parts

| Part | Form | Job |
|---|---|---|
| Capture | the hub on the laptop, and an optional browser extension | sound, selected text, active window, screenshot of the bound task source, hotkeys; the extension reads the coding task page only |
| Speech service | on the laptop's GPU, or on the GPU server for a laptop without one | text from the two sound streams, voice groups |
| Outline keeper | small fast model | sections, questions, tasks |
| Answer writer | strong model, may be an outside provider | answers, code, diagrams |
| Meeting pack | folder of text files | tunes the helper for one kind of meeting |
| Translator | fast model or local translation model | subtitles for speech in a language you do not read |
| Knowledge base | Markdown files with a search index | past meetings, people, your own notes |
| Window | one window, also served as a page | outline, subtitles, tiles, coding tabs |

## What it shares with your other projects

| Project | Shared |
|---|---|
| GPU server | speech service for a laptop without a GPU; embeddings |
| Local chat models from `llm_coder` (ports 8080, 8086) | optional second lane: work that can wait, private meetings, fallback |
| Assistant plan | the speech to text service; the Telegram bot for the summary |
| `text2audio` | its local translation models, for private meetings |
| devbox and OpenCode | the file format for packs and skills |
| `llm_coder` | the measurement method: a program scores recorded meetings |

## Decisions so far

| Decision | Value |
|---|---|
| Models | outside providers allowed, because answers must keep up with speech |
| Helper form | the hub and one window |
| Presets | Meeting + language + profile, Interview + language + type; default profile Company, default type `Data Scientist` |
| Meeting apps | any: browser or desktop client |
| Text source | text of the meeting comes from sound only; an optional extension reads the coding task page and nothing else |
| Storage | text is kept until you ask to archive it; sound only while no speech service can take it, encrypted, and deleted as soon as its text is written; never for a Private call |
| Memory | Markdown files are the source of truth; a rebuildable index beside them; OpenViking only if the index proves too weak |
| Code | Python hub and speech service, TypeScript page |
| Desktop | X11 now, Wayland behind the same interface later |
| Screen share | the window stays on a screen you do not share |
| No-help request | the helper pauses |
| Languages | English and Russian, mixed calls included; live subtitles for others' speech |

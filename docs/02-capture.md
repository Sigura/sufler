# Capture

## Start and stop

Join the call in any app. On the page, type a title or pick a recent one, or leave it empty, press `Listen to sound`; Sufler shows the preset remembered for that title, with an optional agenda, and you confirm with Enter or the start button. A call you leave untitled is called by its start time (`2026-12-31 14:47 meeting`) until it ends; then it takes the name of the first tile you clicked, or else a name from its talk, and the name goes into `meeting.md`. Listening never starts by itself, and it stops when you press stop. The top bar always shows whether Sufler listens. Later, Sufler may offer the start by itself when the active window's title shows a call; it will still wait for you to confirm.

Before a call a 5 second sound check runs by itself. When both streams have sound and text it shows nothing. When one is silent or flat it shows a warning that names the stream. A button in the top bar shows the levels and one line of text from each stream when you ask.

## Text from sound

All text comes from sound, for every meeting app. Sufler does not read the meeting page: caption reading was dropped on 2026-12-30. The optional extension under Coding tasks reads the coding task page only. Caption markup changes without notice, and sound works the same for Meet, Teams, Zoom and desktop clients.

| Stream | Source | Label |
|---|---|---|
| Microphone | default input | me |
| Headphone sound | monitor source of the output device | others |

The hub records both streams on the laptop, through PulseAudio. The page does not record; it shows whether Sufler listens. PipeWire offers every output as a monitor source, so this works with headphones. Two streams give "me" against "others" without any model.

| Limit | Detail |
|---|---|
| Other sound | the monitor source carries every sound the notebook plays; a notification or a video becomes text under "others", so keep other sound off |
| Mute | Sufler cannot see the meeting app's mute button; what you say while muted is still written under "me" and stored; `Pause` stops it |

A voice detector cuts each stream on pauses. Each piece goes to the best speech service within reach: the GPU server (`server` in `[speech]`) while it answers, else the laptop's own service (`url`) on its GPU, else the laptop's service on its CPU with a smaller model while on mains power, once you accept it. The server comes first so the laptop keeps its GPU memory (about 5 GB for the speech models) and its battery: `sufler serve` starts the laptop's service only while a call's sound has no other service, and with no server set also when the start form opens, so the models load while you fill it in. It stops after `speech_idle_s` (10 minutes) with no call that needs it. Sound said while the laptop's models load is kept and transcribed once they are up. With none of these, the sound is kept, encrypted, and transcribed as soon as a service answers; its text goes into a section `Kept sound, 14:02–14:09` at the times it was said, with no name alert, and the kept sound is deleted once its text is written. A Private call keeps its sound the same way, and it is deleted once its text is written; making a call Private deletes what was kept before. A call stopped before its kept sound has text waits: its files are written once the text is there, another call can start meanwhile, and a hub that restarts goes on waiting. The choice is made again when a service goes, and every 10 seconds while a better one may come back, so a call moves without stopping; the top bar shows the option in use. Voices heard after such a move are new groups: the two services do not share them. When the same words arrive on both streams, as with loudspeakers, the microphone copy is dropped.

A piece is also cut after 6 seconds of unbroken speech, at the quietest point near that mark, so text, subtitles and the name alert do not wait for a long phrase. The 6 seconds is a first value to measure. A piece from the others of 2 seconds or more is also cut where the voice changes, so a quick answer with no pause gets its own voice: the voice is compared second by second, and the cut falls at the quietest point within half a second of the change.

The pack's word list is given to speech to text as a hint, so names and product words are spelled right.

Russian pieces go to GigaAM-v3 (Sber's open Russian model, pinned by revision and checksum), the others to faster-whisper large-v3; a piece whose language is not known yet is sent to whisper's language check first. A voice whose language the check found at 80% or more keeps it for its next 3 pieces without a check, since each check is a pass of whisper's encoder of its own; a quote in another language inside those pieces is transcribed as the voice's language. `--russian whisper` on the speech service keeps whisper for Russian too. GigaAM writes lowercase words without punctuation and spells numbers out, and it takes no word list, so the hint reaches English pieces only. Measured on 2027-01-01 on an RTX 4090, 100 Russian audiobook clips of 4 to 7 s, each clean and with noise at 5 dB SNR in the phone band, word error rate against the subtitles:

| Russian | Clean | Noisy | Median per piece | Worst |
|---|---|---|---|---|
| GigaAM-v3 | 10.9% | 14.1% | 0.15 s | 2.0 s |
| GigaChat speech recognition (cloud) | 14.5% | 15.9% | 0.40 s | 13.7 s |
| faster-whisper large-v3 | 14.9% | 20.0% | 0.55 s | 15.1 s |

GigaChat's recognition takes only Russian: on English meeting phrases it had 72% word errors against whisper's 20%.

Without a GPU the service uses GigaAM for Russian too, and whisper `small` for the rest (`scripts/start-speech.sh`). On 8 CPU threads a 6 s Russian piece takes 1.2 s with GigaAM, against 5.1 s with whisper `small`, which also got more words wrong. When a call may be in either language, whisper's language check adds about 3.6 s a piece on the CPU (4.8 s in all, against 8.4 s with whisper `small` before); a call in one language skips it.

## Screen and selection

Not built as a desktop reader: the extension reads the bound tab and takes its screenshots instead (below). Reading the desktop itself would need a different tool on X11 and on Wayland; the Wayland page lists them.

| Signal | How | When |
|---|---|---|
| Active window title | the desktop's own interface | on every change |
| Selected text | the primary selection | on change, limited to 4,000 characters |
| Screenshot | one frame of the bound task source; of the active window when nothing is bound | on `Task is here`, on `Ask now`, when the outline keeper marks a coding task, and while a task source is bound, as under Coding tasks |

Screenshots are not sent all the time. That keeps the delay and the cost low, and it keeps unrelated windows out of the model.

In the Company profile no screenshot goes to an outside provider. `Ask now` uses the selection there, and a screenshot only when the local model answers.

## Coding tasks

The task comes from the task source. Pressing `Task is here` once binds the active tab or window as the task source for the call. Sufler reads that source from then on, whatever window is active. Pressing it again on another window moves the binding. Meeting pages are never read.

| Order | Source | How | Limit |
|---|---|---|---|
| 1 | Extension | the optional browser extension reads the bound tab | a browser tab only; needs the extension |
| 2 | Selected text | you select the task or the code (Ctrl+A in the editor selects all of it); the primary selection is read | needs one selection from you; only what is selected |
| 3 | A picture of the source | a screenshot of the bound source, read by a vision model | only the visible lines; slower; may misread code |
| 4 | Speech | the task as the interviewer says it | no starter code |

When the outline keeper marks a coding task and nothing is bound, Sufler takes one screenshot of the active window, and the `Code` button shows a badge that asks for `Task is here`.

| Extension rule | Detail |
|---|---|
| Where | it never runs on Meet, Teams or Zoom |
| Which tab | only the tab you bound with the extension's toolbar button (`Alt+Shift+B`), with the browser's one-tab permission; it needs no access to all sites. Binding also asks for that one site's permission: given, a reload or another page of the same site keeps the tab bound; declined, loading another page unbinds it. Leaving the site or closing the tab always unbinds it |
| What | the task text and the whole editor content, lines not on screen included, from Monaco, CodeMirror 6, Ace and a plain text area; CodeMirror 5 not yet |
| Hidden text | text a person cannot see is dropped before anything is sent: hidden, transparent, coloured like its background, tiny, clipped, off the page or covered by another element, and zero-width, direction and tag characters. The `task` event counts what was dropped in `hidden` |
| Where you work | the focused field, the cursor line, the lines changed since binding and the selected text go with the task, so help can start where you are |
| Image to text | On any other page, not a call app, the same hotkey copies the visible text: the hub reads it through the Gate with the call's profile, or the company profile outside a call, and sends it back to the extension only. It goes to the clipboard and a notice on the page shows it for 5 s; it never becomes part of the task |
| Picture | `Alt+Shift+S` takes a screenshot of the bound tab. It goes through the Gate to the profile's `vision` list in order (without one, its providers that have a `vision_model`), and its text becomes a `task` event. A provider that answers 503 gets one more try a second later; a local model on a laptop on battery is skipped. Private uses local ones only. The extension crops the picture to the selection, or else to an image or canvas under the mouse, and sends one pixel per CSS pixel (a 200% screen sends a quarter of its pixels) unless that draws the smallest visible text under 10 px. The hub cuts off the empty margin around the content, then shrinks it to each provider's `max_image_pixels` (default 2,000,000), and when that too would draw the text under 10 px it sends horizontal strips that overlap by a tenth and joins their text, keeping the lines of each overlap once; a provider gets as many strips at once as its `rpm` allows, and each strip past that waits up to a minute for a free slot; a strip with nothing in it is not sent, since a model invents text for an empty picture. The picture itself is not kept. Suggested order: the GPU server, GigaChat, the laptop's own model, then DeepSeek, which read Russian worst (docs/15-requests.md, task 10) |
| Reports | each change of the task or the code, to the hub over the local WebSocket, once typing pauses (0.8 s) and at least every 3 s while it goes on. A hidden tab (another tab in front, the window minimized) is not read; it is read once when it shows again. The `task` event keeps the text and the code only when they changed since the last one from the same source and url; where you work goes in every time |
| Only reads | no click, no edit, no clipboard change |
| Untrusted | its text is untrusted, under the rules on the Architecture page |

Without the extension, or when the task is in a desktop app or shown through screen share: while a task source is bound, a local screenshot of it is compared every 2 seconds on the notebook, and only a changed picture is sent to the vision model. The 2 seconds is a first value to measure.

New text from the extension, a changed picture or a selection is compared with the open tabs: the same text marks the existing tab, a small change makes a new version, and a different text opens a new tab.

A tab made from a picture says so, and unreadable parts are shown as unreadable.

## Actions

Every action is a button in the top bar and a large button on the phone page. Three also have a global hotkey on the laptop: `Ask now`, `Pause` and `Catch me up`. More than three is hard to remember in the middle of a call. You can give a hotkey to any other action in the config.

| Action | Effect |
|---|---|
| Ask now | answer the last question again with the current screenshot and selection |
| Catch me up | 3 lines on the last 5 minutes |
| New section | force a section boundary |
| Deselect | let go of the gathered tile |
| Undo close | reopen the closed coding tabs, the last first |
| Pause | stop listening until pressed again |
| Private | this meeting is not stored and uses the local model only |
| Forget 2 minutes | remove the last 2 minutes from the screen and the knowledge base |
| Subtitles | turn live translation off and on |
| Say it in English | wording in your speaking language for your last phrase or the selection |
| Compact | switch between the full window and the strip under the camera |
| Undo section | merge the open section back into the one before it |
| Task is here | bind the active tab or window as the task source for the call; on another window, move the binding |
| Code | switch to the coding view |
| Next task | bring the next coding tab to the front |
| Questions | return from the coding view to the tiles |
| Pin | keep the gathered tile at its size |
| Dismiss | remove a tile that came from a wrong mark |

## Name alert

When your name is said, the top bar flashes and the phone vibrates, with the sentence that held the name. The alert is a text match on the phrase and needs no model beyond speech to text.

The phone also vibrates once, more briefly, when a question to you is marked.

## Speaker names

The speech service groups voices within a meeting as Person 1, 2, 3 from voice embeddings (ECAPA). Click a name in the transcript of the view after the meeting to give it a label; the label goes into the meeting's files, and the speech service keeps it for later meetings. Each speech session hands the hub its voices' prints when it ends, kept in memory only, so a label given after the laptop's service stopped starts the service again (the page says so) and reaches it with the print; the service stops again after `speech_idle_s`. A Private call's labels stay in its files only. A label saved from an earlier meeting comes back only as a suggestion, never as a confirmed name. Grouping is weaker when people talk over each other.

Voice embeddings and labels stay on the host that runs the speech service and can be removed by name.

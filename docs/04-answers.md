# Answers and providers

## When an answer opens

A phrase marked `question_to_me`, `task_for_me` or `design` opens a card. A coding task, heard, selected or read from a screenshot, opens a tab in the coding space. `Ask now` does either. Subjects from your prepared documents open cards when the talk touches them: the subject matcher finds them by tags and embeddings, as the Packs page describes, and calls no model.

The levels of a tile and the rules for gathering one are on the page "The window".

## Shape of an answer

| Part | Content | Limit |
|---|---|---|
| Title | the question in one line | 12 words |
| First line | the answer itself, in large type | 12 words |
| Points | cues in plain words, a few words each, enough to remind you of what you know | 3 |
| Facts | exact values you should not say from memory: numbers, names, dates, formulas; each with its source, and a value with no source is marked as from the model | 5 |
| More | details, folded until you open them | |
| Sources | links to stored meetings, documents or web pages, each marked knowledge base, model or search | 3 |
| Code | shown for coding marks, with a copy button | one block |
| Picture | a Markdown table, a Mermaid diagram or a formula, drawn in the window, when it reads faster than words | one |

The answer streams word by word. Facts found in your notes show first, because that lookup takes under 0.2 seconds, and the model's text follows. The first line is in the language you speak and the rest in the language you read, as set on the Languages page. With no setting, it uses the language of the question. "Not sure" is an allowed first line.

Each answer has two buttons, `used` and `not useful`. They feed the measurement. You need not press them during a call: a card you focused or copied from counts as used, and the summary view asks about the rest.

## While you speak

While your microphone is active, nothing on screen moves or is replaced. A card that is already open keeps streaming.

You often start talking before the answer arrives. So the card for a question that was asked before you began to speak still opens while you speak. Cards for anything marked after you began wait behind a counter and show when you stop.

## What the answer writer receives

1. `PACK.md` and the skill for this mark.
2. The compact forms of the closed sections, then the open section and its parent titles.
3. The last 2 minutes of text with speaker labels.
4. Up to 5 results from the knowledge base.
5. The selected text and a screenshot, when a coding mark or `Ask now` asked for them.

## Internet search

Used in the interview and personal profiles. The writer asks for a search only when it says the knowledge base did not hold the answer. The first answer shows at once and the search result is added when it arrives, 1 to 3 seconds later.

When a tile of sticker size has no prepared document, the searcher looks its subject up in the background, one subject at a time, and keeps the result ready. It shows only when you click that tile.

## Two lanes

Sufler works without the local chat models. When they run, they take the work that can wait.

| Task | Main provider | Local models |
|---|---|---|
| Outline keeper, live answer | yes | fallback when the network drops or the provider is slow |
| Second, longer code answer after the quick one | | yes |
| Checking code with a compile or a small test | | yes |
| Summary, decisions and tasks after the meeting | | yes |
| Person notes, indexing, pack drafts | | yes |
| Private meetings | | yes, the only lane |

A coding question gets a fast answer from the main provider, then a checked one from the local lane in the same window. Whether the local models are fast enough for the live lane is not measured.

## Fast first, then reviewed

The first answer must be fast, so it is a draft. A review follows it in the background.

| Pass | Who | When | You see |
|---|---|---|---|
| Fast | the main provider | at once | the answer |
| Review | a second model checks the answer against the question, the notes it cites and, for code, the check result; at most 2 rounds | right after the fast pass | a "reviewed" mark, or a correction |
| Polish | a model improves the wording of text you will say or send later: `Say it in English` cards and the summary | after the review | the polished wording |

A correction never replaces a line you may be reading. The card gets a "corrected" mark, and the new line shows next to the old one. The first line of a live answer is not polished, because you have said it by then.

The review method comes from `llm_coder`, where a reviewer model reads the coder's output for up to 2 rounds, and the polish step from `burnish`. Which of their findings carry over is an open question.

## Providers

One config file lists providers. Each profile picks a fast model for the outline keeper and a strong model for the answer writer. A profile can name a provider and model per stage: keeper, details, compact, summary, order (of gathered tiles) and, later, answer. A stage with none set uses the first listed provider that answers, as today, and Private still uses local providers only. A stage names one of its profile's providers in `[profiles.<name>.stages]`, as `details = { provider = "deepseek", model = "deepseek-pro" }`, and then calls only that one.

A writer streams its reply: the details of a tile show on the page as they are written, and the event log keeps the final text once, so a replay gives the same result. Another provider is tried only while no text has arrived. When the tile is removed or replaced, the call stops and its connection closes. Each streamed call logs the time to its first words as `first_ms`.

| Provider | Use |
|---|---|
| Claude | answer writer |
| OpenAI | answer writer or outline keeper |
| DeepSeek | cheaper answer writer |
| GigaChat | Russian meetings |
| Local server (ports 8080, 8086) | second lane and fallback |

## Profiles

| Profile | Providers | Search | Stored |
|---|---|---|---|
| Company | Claude, a provider the company has an agreement with, or local | off | yes, on the laptop and on your own server |
| Interview | any | on | yes |
| Personal | any | on | yes |
| Private | local only | off | no |

A private meeting still needs its event log to recover from a crash. The log is a temporary file on the notebook, and it is deleted when the meeting ends.

The Company profile may send meeting content to Claude (decided 2027-01-01). One hard limit holds in every profile, and the local model counts as an AI tool too: patient data never goes to an AI tool in any form, whether names, contact details, clinical notes or photos. Patient IDs alone are fine. If a meeting turns to a patient, press `Pause`, then `Forget 2 minutes`. `Forget 2 minutes` clears the screen and the knowledge base. It cannot take back what a provider already received, so pause as soon as you hear it coming.

### Patient data in a live company call

Not built; options for a decision. A company call is transcribed live, and someone may say a patient's name. Without a guard, the phrase leaves the network with the next outside call: the subtitle translation within about 1.5 seconds, the outline keeper within 3 seconds, details when you click, the summary at the end.

| Option | Added delay | What it misses | What you see |
|---|---|---|---|
| A. A local model checks each phrase before any outside call; a phrase it flags is left out of every outside material, and its subtitle is translated locally | each phrase waits for one local check, about 0.3 to 0.8 s on the laptop GPU (inferred, not measured); the subtitle and the keeper wait with it | what the model fails to flag: a name said with no clinical context, a misheard name | the held phrase's subtitle marked "held back", and a count in the header |
| B. A company call keeps meeting text local: keeper, compact, translation, order, title and summary run on local models; only details go outside, with your note and the tile but not the phrases said | none; local models are slower and weaker than Claude at the keeper and the summary | a name that reached a tile's title, since the keeper writes titles from the talk; a name in your own note | nothing new; details carry less of the talk |
| C. Words that look like names of people not in your people files are replaced by placeholders before any outside call, by a local name list and word-form rules | a few milliseconds | Russian case forms and rare names, clinical details with no name | placeholders like "[name]" in subtitles and details |

Pause is not enough on its own: the subtitle and the keeper send a phrase within 1.5 to 3 seconds of its text, sooner than you can react, and the summary sends the whole transcript at the end unless you forget those minutes.

Recommendation: B for every company call, plus A for its one outside stage. The check then runs once per click on a tile's details, about half a second, not on every phrase. Pause and `Forget 2 minutes` stay as the manual way.


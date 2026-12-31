# Languages and live translation

Sufler works in English and Russian, and in meetings that mix them.

The preset sets the languages, and the whole window follows.

| Preset language | You read | Subtitles | Cards | Code comments |
|---|---|---|---|---|
| English, and you read English | English | hidden | English | English |
| English, and you read Russian | Russian | Russian only | first line English, the rest Russian | English |
| Russian | Russian | hidden | Russian | Russian |

## Three language settings

Set in `PACK.md`, changeable from the top bar during a call.

| Setting | Meaning | Example |
|---|---|---|
| `meeting` | languages spoken in the call | `en`, `ru`, or `en,ru` |
| `read` | the language you read on screen | `ru` |
| `speak` | the language you answer in | `en` |

## Live translation

When someone else speaks in a language other than `read`, each finished phrase is translated and shown as a subtitle.

| Rule | Detail |
|---|---|
| Whose speech | others only; your own speech is never translated |
| Where | a subtitle strip under the outline: the translation of the last 2 phrases, without the original. It is the only text of the talk on screen during a call |
| When | on each finished phrase; target 1.5 seconds after its text appears |
| Terms | words from `terms.txt`, names, numbers and code stay as they are |
| Hard phrases | an idiom gets a short note in brackets |
| Off switch | an action and a button turn subtitles off and on |
| History | the transcript after the meeting shows both the original and the translation of each phrase |

Translation is text only. It is not voiced, because a second voice would cover the speaker.

## Everything else keeps working

| Part | How it behaves with two languages |
|---|---|
| Outline keeper | reads the original text, never the translation; section titles are in `read` |
| Answers | the first line is in `speak`, ready to say; the points and details are in `read` |
| Code and diagrams | not translated |
| Store | embeddings are multilingual, so a Russian question finds an English section |
| Summary | in `read`; decisions keep a link to the original phrase |
| Speech to text | a model that handles both languages and a switch in the middle of a call |

## Say it in English

One more action. It takes your last Russian phrase, or the selected text, and opens a card with the wording in `speak`. Nothing is sent to the meeting.

## Who translates

| Lane | Use |
|---|---|
| Fast outside model | default, for speed |
| Local translation models already used by `text2audio` | private meetings, and when the cost per hour matters |
| GigaChat | an option for Russian wording |

Each translator is a provider in `config.toml`: an OpenAI-style one, `kind = "gigachat"`, or `kind = "text2audio"` with the model name and the checkout in `dir`. A text2audio model runs on the machine of the hub, stays loaded for the meeting, is always local, and only translates. `[profiles.<name>.stages] translation = { provider = "..." }` picks the translator of a profile; without it the profile's list is tried in order. A translation that takes longer than `translation_wait_s` in settings.json (3 s) is dropped.

Translating every phrase adds one call per phrase. The cost per meeting hour is shown in the top bar.

### Measured speed

`scripts/measure-translate.sh` sends the 60 English phrases of `tests/call_5.py` to each translator one at a time, as the subtitle strip does, and prints the seconds per phrase. Measured on 2026-12-31, en to ru, from the devbox; the local models ran on an RTX 4090. Load time is not counted.

| Translator | Median | Worst | Over 1.5 s | Load |
|---|---|---|---|---|
| DeepSeek (`deepseek-flash`) | 1.18 s | 2.56 s | 14 of 60 | |
| towerplus-9b | 0.93 s | 4.12 s | 1 of 60 | 36 s |
| seedx-7b | 0.88 s | 2.37 s | 1 of 60 | 27 s |
| nllb-3.3b | 0.45 s | 0.98 s | 0 of 60 | 24 s |

DeepSeek varies between runs: its worst phrase took 2.46 s, 3.77 s and 2.56 s in three runs. All three local models turned "The build is green" into a green building; only DeepSeek kept the term. As a sufler provider (`kind = "text2audio"`, measured on 2027-01-01) nllb-3.3b loads in 17 s and gives the same speed: median 0.45 s, worst 0.93 s. GigaChat is not measured yet: its token needs the authorization key.

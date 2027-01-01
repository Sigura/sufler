# Languages and live translation

Sufler works in English and Russian, and in meetings that mix them.

The preset sets the languages, and the whole window follows.

| Preset language | You read | Subtitles | Cards | Code comments |
|---|---|---|---|---|
| English, and you read English | English | hidden | English | English |
| English, and you read Russian | Russian | Russian only | the line in English to say aloud, above the Russian one; the rest Russian | English |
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
| GigaChat (`GigaChat-4-37B-A4B`, AI Studio) | default: as fast as nllb, keeps terms, $0 on the free plan |
| Local translation models already used by `text2audio` | private meetings, and when GigaChat answers 429 |
| Fast outside model (DeepSeek) | when neither is there |

Each translator is a provider in `config.toml`: an OpenAI-style one (GigaChat through `https://api.aistudio.giga.chat/v1` is one), or `kind = "text2audio"` with the model name and the checkout in `dir`. A text2audio model runs on the machine of the hub, stays loaded for the meeting, is always local, and only translates. `[profiles.<name>.stages] translation = { provider = "..." }` picks the translator of a profile; without it the profile's list is tried in order. A translation that takes longer than `translation_wait_s` in settings.json (3 s) is dropped.

Limits and batches. `rpm` on a provider is the requests a minute its key may send. Every call to it, from any stage, counts first in a file shared by every tool that follows the same rule (burnish and text2audio can): `${XDG_STATE_HOME:-~/.local/state}/llm-limits/<first 16 hex of sha256(host, a newline, key)>.log`, one epoch second a line, locked with `flock`, lines older than 60 s dropped. The file also holds what a 429 taught: `limit N SINCE`, the requests the key took in that minute, and `full UNTIL`, a pause until a request of that minute ages out or for the server's `Retry-After`. GigaChat sends no rate-limit headers, so a 429 is the only sign that its limit changed. The learned limit climbs back by one each minute without a 429, up to `rpm`, and is then dropped. Past the limit, or during the pause, the call goes to the next provider, and the call log shows it as `skipped`. A translation provider takes one request at a time: the phrases that come while one is out go together in the next request as numbered lines, and a reply that loses a number sends them all to the next provider. One live batch of 5 phrases took GigaChat 0.69 s. With `rpm = 20` the timing script sent all 60 phrases with no 429 (median 0.40 s, worst 8.68 s).

The suggested setup lists GigaChat first and nllb after it, with no translation stage, so a phrase GigaChat refuses goes to nllb:

```toml
[providers.gigachat]
url = "https://api.aistudio.giga.chat/v1"
model = "GigaChat-4-37B-A4B"
key_env = "GIGA_TOKEN"
rpm = 20

[providers.nllb]
kind = "text2audio"
dir = "~/text2audio"
model = "nllb-3.3b"

[profiles.company]
providers = ["gigachat", "nllb"]  # after the providers already listed

[profiles.private]
providers = ["nllb"]
```

Translating every phrase adds one call per phrase. The cost per meeting hour is shown in the top bar.

### Measured speed

`scripts/measure-translate.sh` sends the 60 English phrases of `tests/call_5.py` to each translator one at a time, as the subtitle strip does, and prints the seconds per phrase. Measured on 2026-12-31, en to ru, from the devbox; the local models ran on an RTX 4090. Load time is not counted.

| Translator | Median | Worst | Over 1.5 s | Load |
|---|---|---|---|---|
| DeepSeek (`deepseek-flash`) | 1.18 s | 2.56 s | 14 of 60 | |
| towerplus-9b | 0.93 s | 4.12 s | 1 of 60 | 36 s |
| seedx-7b | 0.88 s | 2.37 s | 1 of 60 | 27 s |
| nllb-3.3b | 0.45 s | 0.98 s | 0 of 60 | 24 s |
| GigaChat-4-37B-A4B | 0.45 s | 0.66 s | 0 of 24 | |
| GigaChat-4-708B-A41B | 1.12 s | 8.94 s | 1 of 25 | |

DeepSeek varies between runs: its worst phrase took 2.46 s, 3.77 s and 2.56 s in three runs. All three local models turned "The build is green" into a green building; only DeepSeek kept the term. As a sufler provider (`kind = "text2audio"`, measured on 2027-01-01) nllb-3.3b loads in 17 s and gives the same speed: median 0.45 s, worst 0.93 s.

GigaChat (measured on 2027-01-01) allows about 25 requests a minute per key, shared by its models, so both runs stopped with HTTP 429 after 24 and 25 phrases. At speaking pace, one phrase every 3 s, GigaChat-4-37B translated 59 of 60 phrases: median 0.42 s, one phrase 8.6 s (dropped by the strip), and one 429 left over from the run before. Both GigaChat models kept "build" as «сборка». The small model is as fast as nllb and translates terms better, so it is the default; the large one is slower and no better on these phrases. The limit is per key, so translation and any other stage or tool using the same key share it.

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

Translating every phrase adds one call per phrase. The cost per meeting hour is shown in the top bar.

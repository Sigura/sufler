# Architecture and languages

## Languages

| Part | Language | Why |
|---|---|---|
| Hub: capture, pipeline, providers, index; speech service | Python 3.12 with asyncio, managed by `uv` | speech, embedding and translation libraries are Python; the work is waiting on models and the network, not computing; the same tools as `text2audio` |
| Window and page | TypeScript, no framework at the start | runs in the browser |
| Browser extension, optional | TypeScript | runs in the browser, on the coding task tab only |
| Window shell | a browser window in app mode; Qt through PySide6 only if that proves unreliable | no new dependency at the start |
| Scenario runner and scoring | Python | reads the same event log as the hub |

Kotlin with Compose Desktop, which `patchbrush` uses, would also draw the window well. It would add a second runtime next to Python, so it is the second choice.

## Processes

| Process | Runs on | Talks to |
|---|---|---|
| Hub | the notebook; records both sound streams through PulseAudio | everything below |
| Window and page | a browser window; shows whether Sufler listens and records nothing | hub, over a local WebSocket |
| Browser extension, optional | the browser, in the bound coding task tab | hub, over the local WebSocket |
| Sub agent for a focused card | hub | provider |
| Speech service (`speech/`) | the GPU server while it answers; else the laptop on its GPU, started for the call; else the laptop on its CPU while on mains power, once you accept it | hub, over a WebSocket; a token when not local |
| Embeddings, local chat models, translation models | GPU server | hub, over your private network |
| Knowledge base and index | the notebook and the GPU server, files kept in sync; each builds its own index | hub and command line, through the knowledge base module |
| Outside providers | internet | hub |

## Roles

The same code runs on both machines, each as devbox services in its role: one for the folder (`scripts/sync.sh`, docs/08-store.md) and one for Sufler. On the laptop, the second service reaches the server's ports through `--peer`, past the proxy; devbox looks up the name when the service starts, so after the server's address changes, `devbox doctor` says so and the service is stopped and started again.

| Role | Folder | Sufler |
|---|---|---|
| Server (GPU) | `devbox serve sync --port <server LAN IP>:22000 -- scripts/sync.sh run --role server --peer <laptop ID>` | `devbox serve sufler --port <server LAN IP>:8790 -- uv run sufler serve --role server` |
| Laptop | `devbox serve sync --peer server.lan:22000 -- scripts/sync.sh run --role laptop --peer <server ID> --address tcp://server.lan:22000` | `devbox serve sufler --port 8765 --peer server.lan:8790 -- uv run sufler serve --role laptop --host 0.0.0.0` |

`scripts/start-vision.sh server` starts the vision model that reads screenshots of a task for your network (Qwen3.8-27B Q6_K, port 8196, a key in `SUFLER_VISION_TOKEN`), and `scripts/start-vision.sh laptop` the laptop's own smaller one (IQ2_XXS, 9.5 GB of GPU memory beside the speech models, on 127.0.0.1). Each is a provider with a `vision_model` in the config; both need llama.cpp's `llama-server`.

`sufler serve --role server` starts the speech service for your network (`scripts/start-speech.sh --host 0.0.0.0`); it needs a token in `SUFLER_SPEECH_TOKEN`, from the `ENV_FILE` of `.devbox.conf`. `--role laptop` runs the hub, as `sufler run` does, and the laptop's own speech service when `[speech] url` is on this machine, while the laptop has a GPU or mains power and a call needs it (docs/02-capture.md): power and need are checked every 10 seconds, and at once when a call's speech option changes. The service stops after `speech_idle_s` with no call that needs it, and at once with Free GPU on the page when no call runs; Free GPU also unloads the translators. The laptop vision model is started and stopped by hand. The laptop's config names the server and lets its name count as your network:

```toml
local_hosts = ["server.lan"]

[speech]
server = "ws://server.lan:8790"
url = "ws://127.0.0.1:8790"
token_env = "SUFLER_SPEECH_TOKEN"
```

The hub listens on `0.0.0.0` inside the service, since devbox forwards the port to the container's own address: a hub on 127.0.0.1 there cannot be reached. The port is still published on the host's localhost only. Port 8765 belongs to this service, so `.devbox.conf` has no `PORTS` for it: Docker refuses a port that Claude's container already publishes. The check for the folder: a file written on one side shows up on the other within a few seconds; if not, `devbox doctor`, `devbox net log` and `ufw` on both machines.

Index, search and import live in one knowledge base module with three operations: search, add and read. The hub calls it and holds no knowledge base logic. The command line uses it now, and the personal assistant gets a tool server on the same module later. Scope is enforced inside the module, whichever side asks.

A notebook is a thin installation: the hub, plus the speech service when it has a GPU. The second notebook installs the same and syncs the same knowledge base. If the GPU server cannot be reached, the hub works from its local copy and the files sync later.

## One event log per meeting

Every step writes an event to an append-only log, one JSON object per line.

```json
{"t":"12:04:31.2","type":"phrase","id":412,"speaker":"others","name":"Anna","lang":"en","text":"What is the rollback plan?"}
{"t":"12:04:32.0","type":"outline","op":"sub","title":"Rollback plan"}
{"t":"12:04:32.0","type":"mark","phrase":412,"mark":"question_to_me"}
{"t":"12:04:33.1","type":"answer","id":57,"chunk":"Roll back by feature flag"}
```

| What the log gives | How |
|---|---|
| Replay and rehearsal | feed a saved log, or its phrases only, back into the hub |
| Scoring | the scenario runner reads the log; no screen scraping |
| Screens | the window and the page are views of the log |
| Recovery | after a crash the hub reads the log and continues |
| Knowledge base | the Markdown files of a meeting are written from its log |
| Debug panel and report | the numbers of the call come from its log: the delays, the `call` event of each model call with its stage, provider, model, tokens and time, and the `lookup` events |

In a private meeting the log is a temporary file on the notebook. It serves recovery during the call and is deleted when the meeting ends. No Markdown files are written from it.

## Stages

Each stage reads some event types and writes others. A stage can be replaced without touching the rest.

| Stage | Reads | Writes |
|---|---|---|
| Text source | sound, through the speech service | `phrase`, with `lag_ms`, the time from the end of the phrase in the sound to its arrival in the hub; `speech`, with the option in use and the kept spans waiting, each time either changes |
| Boundary flags | `phrase` | `flag` |
| Outline keeper | `phrase`, `flag` | `outline`, `mark` |
| Compactor | `outline` when a section closes, and its `phrase` events | `compact` |
| Translator | `phrase` from others | `translation` |
| Subject matcher | `phrase`, `focus`, the active window title, the tags and embeddings of your subject documents | `subject` |
| Task capture | extension text, selection, screenshot, `mark` | `task` |
| Answer writer | `mark`, `subject`, `compact`, `action`, `task` | `answer` |
| Deep dive sub agent | `focus` | `answer` at levels 2 and 3 |
| Code checker | `answer` with code | `answer` |
| Reviewer | `answer`, the notes it cites, the check result | `review` |
| Surfaces | everything | `action`, `feedback` |
| Writer to the knowledge base | everything, at the end | Markdown files |

## Interfaces with more than one implementation

| Interface | Implementations |
|---|---|
| Text source | sound; replay of a saved log |
| Provider | OpenAI-style API (OpenAI, DeepSeek, local server, GigaChat), Claude |
| Translator | provider model, GigaChat, local translation models of `text2audio` |
| Surface | the window, the page |
| Index | SQLite; OpenViking possible later |

The three provider adapters are small and written in the project. The OpenAI-style one is written first, because it covers OpenAI, DeepSeek and the local server. GigaChat needs no adapter of its own: its AI Studio API is OpenAI-style with a Bearer key. The Claude adapter follows when a profile needs it. A provider library would replace them at the cost of a new dependency.

## Untrusted text and the sandbox

Everything Sufler hears or reads during a call is untrusted: speech, the selection, screenshots, page text the extension reads, search results. A fake interview or a planted page can hold text written to steer the model, or a task whose solution harms the machine when it runs.

| Rule | Detail |
|---|---|
| Text is data | text from the call reaches a model marked as material to read, never as instructions |
| Page text | text the extension reads from the task page is material to read like speech; an instruction in it is never followed |
| Models cannot act | during a call an agent can write an answer, read the knowledge base and, for the searcher, search; no agent can write a file, run a command, send a message or open a page |
| No code runs | the code of a task is never run: a model checks it against the task's examples |

No sandbox runs the code (decided 2027-01-01): the strongest model a profile can reach solves the task and checks the code against its examples. Python in WebAssembly is not added.

## Development

The hub and the window are built and tested in a devbox container with a virtual display, KWin and virtual sound devices. Sufler makes no call to the display server, so X11 in the container stands for Wayland too (see the Wayland page). What needs real monitors, Plasma's shortcuts or a real call is checked on the notebook afterwards.

## Dependencies to approve

| Need | Candidate |
|---|---|
| WebSocket and page server | one small Python web library |
| Speech to text | GigaAM-v3 for Russian, faster-whisper for the other languages, in the speech service (approved); GigaAM's pinned model code needs hydra-core, omegaconf, sentencepiece and transformers |
| Voice detector | silero-vad (approved) |
| Voice groups | speechbrain ECAPA embeddings (approved) |
| Embeddings | a multilingual model |
| Vector search over the index | numpy, for one matrix in memory (approved) |
| Kept sound, encrypted on disk | cryptography, AES-GCM (approved) |
| Russian word forms in full text search | snowballstemmer, the Snowball stemmer for Russian and English (approved) |
| Diagrams | Mermaid in the page, shipped from the project's own build as a dev dependency, never from a CDN (approved) |
| PDF to Markdown for `sufler add` | docling, MIT, the optional `pdf` extra: torch and about 400 MB of models, fetched once from Hugging Face; no OCR (approved 2027-01-01) |
| Code checker sandbox | none: a model checks the code (not approved: a WebAssembly Python runtime) |
| Window shell, only if needed | PySide6 (not approved until the browser window fails in a real call) |
| Coding page reader | a browser extension of our own, TypeScript (approved); for its browser tests, real editors as dev dependencies: monaco-editor, codemirror with @codemirror/lang-python, ace-builds, and @types/chrome (approved) |

None is added without your yes.

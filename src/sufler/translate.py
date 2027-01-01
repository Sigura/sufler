"""Translation for the subtitle strip: the prompt for a chat model, and the text2audio models run
on this machine, each kept loaded in a process of text2audio's own environment."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import threading
from collections import deque
from typing import IO

from .config import ProviderConfig
from .wire import ProviderError

LANGUAGES = {"en": "English", "ru": "Russian"}

# Run by text2audio's Python: one translator stays loaded and answers one JSON line per line.
# Its own output goes to stderr, so stdout carries the answers only.
BRIDGE = """
import json, sys
out, sys.stdout = sys.stdout, sys.stderr
from text2audio.core.translate import open_translator, runnable_translators
from text2audio.models.store import ModelStore
name, source, target = sys.argv[1:4]
store = ModelStore()
ready, skipped = runnable_translators(source, target, store)
pick = next(((t, s) for t, s in ready if t.name == name), None)
if pick is None:
    why = [w for w in skipped if w.startswith(name + ":")] or [f"no {source} to {target}"]
    out.write(json.dumps({"error": why[0]}) + "\\n")
    sys.exit(1)
with open_translator(pick[0], store, source, target, pick[1]) as engine:
    out.write(json.dumps({"ready": True}) + "\\n")
    out.flush()
    for line in sys.stdin:
        out.write(json.dumps({"texts": engine.run(json.loads(line)["texts"])}) + "\\n")
        out.flush()
"""


def prompt(target: str) -> str:
    language = LANGUAGES.get(target, target)
    return (
        f"Translate the speech in the material into {language}. Keep terms, names, numbers and "
        "code unchanged. Reply with the translation only."
    )


def batch_prompt(target: str) -> str:
    language = LANGUAGES.get(target, target)
    return (
        f"Translate each numbered line of the material, one phrase of speech, into {language}. "
        "Keep terms, names, numbers and code unchanged. Reply with the same numbered lines, one "
        "translation each, and nothing else."
    )


def numbered(texts: list[str]) -> str:
    return "\n".join(f"{i}. {' '.join(text.split())}" for i, text in enumerate(texts, 1))


def split_numbered(provider: str, reply: str, count: int) -> list[str]:
    """The translations of a batch, in order; a reply that lost a number fails the batch."""
    found: dict[int, str] = {}
    for line in reply.splitlines():
        match = re.match(r"\s*(\d+)[.)]\s*(.*)", line)
        if match:
            found[int(match[1])] = match[2].strip()
    if sorted(found) != list(range(1, count + 1)):
        raise ProviderError(
            f"{provider}: the reply to {count} numbered phrases had the numbers {sorted(found)}"
        )
    return [found[i] for i in range(1, count + 1)]


class _Worker:
    def __init__(self, provider: ProviderConfig, source: str, target: str) -> None:
        self.provider = provider
        self.source = source
        self.target = target
        self.lock = threading.Lock()
        self.process: subprocess.Popen[str] | None = None
        self.ended = False  # by close_all: a thread still waiting on the lock starts no model
        self.errors: deque[str] = deque(maxlen=5)  # the last lines text2audio wrote to stderr

    def _fail(self, what: str) -> ProviderError:
        self.close()
        tail = " | ".join(line.strip() for line in self.errors)[-300:]
        return ProviderError(f"{self.provider.name}: {what} {tail}".strip())

    def _read_errors(self, stream: IO[str]) -> None:
        for line in stream:
            self.errors.append(line)

    def _start(self) -> subprocess.Popen[str]:
        if self.ended:
            raise ProviderError(f"{self.provider.name}: the call has ended")
        self.errors.clear()
        try:
            process = subprocess.Popen(
                [
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-c",
                    BRIDGE,
                    self.provider.model,
                    self.source,
                    self.target,
                ],
                cwd=self.provider.dir,
                # Run from sufler's own environment, uv would warn about it on every start.
                env={k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # `uv run` starts python as its child: the kill goes to both, by their group.
                start_new_session=True,
            )
        except OSError as exc:
            raise self._fail(f"cannot start text2audio in {self.provider.dir}: {exc}") from exc
        assert process.stdout and process.stderr
        threading.Thread(target=self._read_errors, args=(process.stderr,), daemon=True).start()
        # Set before the load, so close_all can kill a model that is still loading.
        self.process = process
        first = process.stdout.readline()
        try:
            answer = json.loads(first) if first else {}
        except ValueError:
            answer = {}
        if not answer.get("ready"):
            raise self._fail(str(answer.get("error", "text2audio stopped while loading")))
        return process

    def load(self) -> None:
        with self.lock:
            if self.process is None:
                self._start()

    def run(self, text: str, wait: float | None) -> str:
        """Loads the model on the first call, which takes as long as the load. A phrase that
        waits behind a load or a hung model for longer than `wait` seconds gives up: its subtitle
        would be dropped as late anyway, and the waiting thread would hold a pool slot."""
        if not self.lock.acquire(timeout=-1 if wait is None else wait):
            raise ProviderError(f"{self.provider.name}: busy loading or translating")
        try:
            process = self.process or self._start()
            assert process.stdin and process.stdout
            try:
                process.stdin.write(json.dumps({"texts": [text]}) + "\n")
                process.stdin.flush()
                line = process.stdout.readline()
                return str(json.loads(line)["texts"][0])
            except (OSError, ValueError, KeyError, IndexError) as exc:
                raise self._fail("text2audio stopped") from exc
        finally:
            self.lock.release()

    def close(self, ended: bool = False) -> None:
        self.ended = self.ended or ended
        # Taken first: close_all runs outside the lock, and a failing run may close meanwhile.
        process, self.process = self.process, None
        if process:
            with contextlib.suppress(ProcessLookupError):  # the group is gone already
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


_workers: dict[tuple[str, str, str], _Worker] = {}
_workers_lock = threading.Lock()


def _worker(provider: ProviderConfig, source: str, target: str) -> _Worker:
    with _workers_lock:
        key = (provider.name, source, target)
        if key not in _workers:
            _workers[key] = _Worker(provider, source, target)
        return _workers[key]


def local(
    provider: ProviderConfig, text: str, source: str, target: str, wait: float | None
) -> tuple[str, int]:
    """A text2audio provider's translation and the tokens it cost, none. With `wait`, gives up
    after that many seconds behind another translation or a load."""
    return _worker(provider, source, target).run(text, wait), 0


def warm(provider: ProviderConfig, source: str, target: str) -> None:
    """Loads the model now, so the first phrase does not wait for it."""
    _worker(provider, source, target).load()


def close_all() -> None:
    """Kills every loaded model. Not under the worker's lock: a translation that was dropped as
    late may still hold it, waiting on the process; the kill ends that wait too."""
    with _workers_lock:
        for worker in _workers.values():
            worker.close(ended=True)
        _workers.clear()

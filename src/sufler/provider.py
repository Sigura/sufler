"""OpenAI-style chat adapter (OpenAI, DeepSeek, a local server) behind the profile's gate.

A model is reached only through `Gate.chat`, which calls the providers the meeting's profile
lists and logs every call, so a scenario can check that no other provider was called. The one
exception is `Gate.embed_by`, which may call a local provider the profile does not list."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from . import images, translate
from .config import Machine, Profile, ProviderConfig, on_battery_cpu, this_machine
from .limits import take_slot
from .wire import ProviderError, chat_once, embed_batch, read_image

RETRY_S = 1.0  # a 503 is often gone a second later (GigaChat, measured 2027-01-01)
SLOT_WAIT_S = 1.0  # a strip past the provider's per-minute allowance waits in steps this long
SLOT_WAIT_MAX_S = 61.0  # a minute's requests have aged out by then, unless a 429 paused the key


class Chat(Protocol):
    def __call__(
        self,
        provider: ProviderConfig,
        system: str,
        material: str,
        on_text: Callable[[str], None] | None = None,
        stop: threading.Event | None = None,
    ) -> tuple[str, int]: ...


Embed = Callable[[ProviderConfig, list[str]], tuple[list[list[float]], int]]
See = Callable[[ProviderConfig, str, str], tuple[str, int]]
LocalTranslate = Callable[[ProviderConfig, str, str, str], tuple[str, int]]
R = TypeVar("R")


class _Lane:
    """Translations by one chat provider for one language pair: one request at a time, and the
    phrases that come while it is out go together in the next one."""

    def __init__(self, gate: Gate, provider: ProviderConfig, target: str) -> None:
        self.gate, self.provider, self.target = gate, provider, target
        self.waiting: list[tuple[str, asyncio.Future[str | None]]] = []
        self.task: asyncio.Task[None] | None = None

    async def put(self, text: str) -> str | None:
        future: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self.waiting.append((text, future))
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._send())
        return await future

    async def _send(self) -> None:
        while self.waiting:
            # A phrase whose wait ended before its turn is not sent.
            batch = [(text, f) for text, f in self.waiting if not f.done()]
            self.waiting = []
            if not batch:
                continue
            try:
                replies = await self.gate._batch(self.provider, [t for t, _ in batch], self.target)
            except asyncio.CancelledError:
                for _, future in batch:
                    future.cancel()
                raise
            except Exception as exc:
                for _, future in batch:
                    if not future.done():
                        future.set_exception(exc)
                raise
            for i, (_, future) in enumerate(batch):
                if not future.done():
                    future.set_result(replies[i] if replies else None)


class Gate:
    def __init__(
        self,
        profile: Profile,
        log_call: Callable[..., Any],
        chat: Chat = chat_once,
        embed: Embed = embed_batch,
        machine: Callable[[], Machine] = this_machine,
        see: See = read_image,
        local_translate: LocalTranslate | None = None,
        local_warm: Callable[[ProviderConfig, str, str], None] | None = None,
    ) -> None:
        self.profile = profile
        self._log_call = log_call
        self._chat = chat
        self._embed = embed
        self._see = see
        self._local_translate = local_translate or translate.local
        self._local_warm = local_warm or translate.warm
        self._machine = machine
        self._held: set[str] = set()  # providers skipped on battery, logged once each
        self._lanes: dict[tuple[str, str, str], _Lane] = {}
        self.closed = False

    def close(self) -> None:
        """A call already running stops before its next provider (cap-03)."""
        self.closed = True

    @property
    def providers(self) -> tuple[ProviderConfig, ...]:
        return self._local_if_private(self.profile.providers)

    def _local_if_private(
        self, providers: tuple[ProviderConfig, ...]
    ) -> tuple[ProviderConfig, ...]:
        if self.profile.name == "private":
            return tuple(p for p in providers if p.local)
        return providers

    def for_stage(self, stage: str) -> tuple[ProviderConfig, ...]:
        """The provider the profile names for this stage, and only it; with none named, every
        listed provider in order."""
        picked = self.profile.stages.get(stage)
        return self._local_if_private((picked,) if picked else self.profile.providers)

    async def chat(self, stage: str, system: str, material: str) -> str | None:
        """The first provider of the stage that answers; None when none does."""
        return await self._first(stage, lambda p: self._chat(p, system, material), chat=True)

    async def translate(self, text: str, source: str, target: str) -> str | None:
        """`text` in the language `target`, by the first translation provider that answers: a
        chat model, in a batch with the phrases waiting for it, or a text2audio model run on
        this machine."""
        for provider in self.for_stage("translation"):
            if self.closed:
                return None
            if provider.kind == "text2audio":
                reply = await self._attempt(
                    "translation",
                    provider,
                    lambda p: self._local_translate(p, text, source, target),
                )
            else:
                key = (provider.name, source, target)
                lane = self._lanes.setdefault(key, _Lane(self, provider, target))
                reply = await lane.put(text)
            if reply is not None:
                return reply.strip()
        return None

    async def _batch(
        self, provider: ProviderConfig, texts: list[str], target: str
    ) -> list[str] | None:
        """One request for all `texts`; None when the provider does not answer them all."""

        def call(p: ProviderConfig) -> tuple[list[str], int]:
            if len(texts) == 1:
                reply, tokens = self._chat(p, translate.prompt(target), texts[0])
                return [reply], tokens
            reply, tokens = self._chat(p, translate.batch_prompt(target), translate.numbered(texts))
            return translate.split_numbered(p.name, reply, len(texts)), tokens

        return await self._attempt("translation", provider, call, phrases=len(texts))

    async def warm(self, sources: list[str], target: str) -> None:
        """Loads the text2audio translation models of the profile before the first phrase."""
        for provider in self.for_stage("translation"):
            if provider.kind != "text2audio":
                continue
            for source in sources:
                try:
                    await asyncio.to_thread(self._local_warm, provider, source, target)
                except ProviderError as exc:
                    self._log("translation", provider, error=str(exc))

    async def _first(
        self, stage: str, call: Callable[[ProviderConfig], tuple[str, int]], chat: bool
    ) -> str | None:
        for provider in self.for_stage(stage):
            if chat and not provider.can_chat:
                continue
            if self.closed:
                return None
            reply = await self._attempt(stage, provider, call)
            if reply is not None:
                return reply
        return None

    async def _attempt(
        self,
        stage: str,
        provider: ProviderConfig,
        call: Callable[[ProviderConfig], tuple[R, int]],
        **size: Any,
    ) -> R | None:
        """One logged call; None when the provider fails or its key has no request left this
        minute."""
        if not self._slot(stage, provider):
            return None
        start = time.monotonic()
        try:
            reply, tokens = await asyncio.to_thread(call, provider)
        except ProviderError as exc:
            self._log(stage, provider, error=str(exc), **size)
            return None
        ms = int((time.monotonic() - start) * 1000)
        self._log(stage, provider, tokens=tokens, ms=ms, **size)
        return reply

    def _log(self, stage: str, provider: ProviderConfig, **fields: Any) -> None:
        models = {"vision": provider.vision_model, "embed": provider.embed_model}
        model = models.get(stage, provider.model)
        self._log_call(stage=stage, provider=provider.name, model=model, **fields)

    def _slot(self, stage: str, provider: ProviderConfig, count: int = 1) -> bool:
        if take_slot(provider, count):
            return True
        self._skip(stage, provider)
        return False

    def _skip(self, stage: str, provider: ProviderConfig) -> None:
        self._log(stage, provider, skipped=f"{provider.rpm} requests a minute")

    async def stream(
        self, stage: str, system: str, material: str, on_text: Callable[[str], None]
    ) -> str | None:
        """`chat`, with each piece of the reply passed to `on_text` as it arrives. The next
        provider is tried only while nothing has arrived: one tile never shows two replies.
        Cancelling the awaiting task closes the connection. The call is logged with the time to
        its first words."""
        loop = asyncio.get_running_loop()
        for provider in self.for_stage(stage):
            if not provider.can_chat:
                continue
            if self.closed:
                return None
            if not self._slot(stage, provider):
                continue
            stop = threading.Event()
            start = time.monotonic()
            first: list[float] = []

            def arrived(piece: str, stop: threading.Event = stop) -> None:
                if not stop.is_set():
                    on_text(piece)

            def heard(piece: str, first: list[float] = first) -> None:
                if not first:
                    first.append(time.monotonic())
                loop.call_soon_threadsafe(arrived, piece)

            try:
                reply, tokens = await asyncio.to_thread(
                    self._chat, provider, system, material, heard, stop
                )
            except asyncio.CancelledError:
                stop.set()
                self._log(stage, provider, cancelled=True)
                raise
            except ProviderError as exc:
                self._log(stage, provider, error=str(exc))
                if first:
                    return None
                continue
            ms = int((time.monotonic() - start) * 1000)
            first_ms = int((first[0] - start) * 1000) if first else None
            self._log(stage, provider, tokens=tokens, ms=ms, first_ms=first_ms)
            return reply
        return None

    @property
    def vision(self) -> tuple[ProviderConfig, ...]:
        """The providers a screenshot goes to, in order: the profile's `vision` list, or else its
        providers that have a vision model."""
        listed = self.profile.vision or tuple(p for p in self.profile.providers if p.vision_model)
        return self._local_if_private(listed)

    async def _wait_slot(self, provider: ProviderConfig) -> bool:
        waited = 0.0
        while not take_slot(provider):
            if self.closed:
                return False
            if waited >= SLOT_WAIT_MAX_S:
                self._skip("vision", provider)
                return False
            await asyncio.sleep(SLOT_WAIT_S)
            waited += SLOT_WAIT_S
        return not self.closed

    async def _see_piece(
        self, provider: ProviderConfig, system: str, piece: str
    ) -> tuple[str, int] | None:
        """One picture read; a 503 gets one more try after a second. None when the gate closed
        or the provider has no slot left for the retry."""
        try:
            return await asyncio.to_thread(self._see, provider, system, piece)
        except ProviderError as exc:
            if exc.status != 503:
                raise
            self._log("vision", provider, error=str(exc), retry=True)
        await asyncio.sleep(RETRY_S)
        if self.closed or not self._slot("vision", provider):
            return None
        return await asyncio.to_thread(self._see, provider, system, piece)

    async def read_image(self, system: str, png: str, min_font: float | None = None) -> str | None:
        """The text the first vision provider that answers reads off a PNG (base64); None when
        none does. The picture is fitted to each provider's size (`image_pieces`; `min_font` is
        its smallest text in pixels, when known), and a provider is tried only with a slot for
        as many strips as its per-minute allowance; each strip past it waits up to a minute for
        a slot of its own. A 503 gets one more try of that strip after a second before the next
        provider; a local model on a laptop on battery is skipped. The image itself is not
        logged."""
        for provider in self.vision:
            if self.closed:
                return None
            if on_battery_cpu(provider.url, self._machine()):
                self._log("vision", provider, skipped="on battery")
                continue
            pieces = await asyncio.to_thread(
                images.image_pieces, png, provider.max_image_pixels, min_font
            )
            ahead = min(len(pieces), provider.rpm) if provider.rpm else len(pieces)
            if not self._slot("vision", provider, ahead):
                continue
            start = time.monotonic()
            read: list[tuple[str, int]] = []
            try:
                for i, piece in enumerate(pieces):
                    if i >= ahead and not await self._wait_slot(provider):
                        break
                    got = await self._see_piece(provider, system, piece)
                    if got is None:
                        break
                    read.append(got)
            except ProviderError as exc:
                self._log("vision", provider, error=str(exc))
                continue
            if self.closed:
                return None
            if len(read) < len(pieces):
                continue
            ms = int((time.monotonic() - start) * 1000)
            self._log(
                "vision",
                provider,
                tokens=sum(tokens for _, tokens in read),
                ms=ms,
                **({"pieces": len(pieces)} if len(pieces) > 1 else {}),
            )
            return images.join_strips([text for text, _ in read])
        return None

    async def embed(self, text: str, why: str = "") -> list[float] | None:
        """The first listed provider with an embedding model that answers. `why` names what the
        text is for in the call log."""
        found = await self.embed_with_model([text], why)
        return found[0][0] if found else None

    @property
    def embedder(self) -> ProviderConfig | None:
        """The provider `embed_with_model` tries first."""
        return next((p for p in self.providers if p.embed_model), None)

    async def embed_with_model(
        self, texts: list[str], why: str = ""
    ) -> tuple[list[list[float]], ProviderConfig] | None:
        """All `texts` in one request to the first listed provider with an embedding model that
        answers, and that provider: only vectors of one model compare."""
        for provider in self.providers:
            if self.closed:
                return None
            if not provider.embed_model:
                continue
            found = await self.embed_by(provider, texts, why)
            if not isinstance(found, str):
                return found, provider
        return None

    async def embed_by(
        self, provider: ProviderConfig, texts: list[str], why: str = ""
    ) -> list[list[float]] | str:
        """The embeddings from this one provider, in one request, whatever the profile lists,
        or why there are none. The caller picks it: the index's queries go to the index's own
        local model. Logged like every call, with the number and length of the texts, and kept
        off the laptop's CPU on battery."""
        if self.closed:
            return "the call ended"
        if not provider.local and provider not in self.providers:
            return f"{provider.name} is neither local nor listed in the {self.profile.name} profile"
        if on_battery_cpu(provider.url, self._machine()):
            if provider.name not in self._held:
                self._held.add(provider.name)
                self._log("embed", provider, skipped="on battery")
            return f"{provider.name} runs on this laptop's CPU, which is on battery"
        self._held.discard(provider.name)
        if not self._slot("embed", provider):
            return f"{provider.name} sent its {provider.rpm} requests of the last minute"
        start = time.monotonic()
        size = {"texts": len(texts), "chars": sum(map(len, texts)), **({"why": why} if why else {})}
        try:
            vectors, tokens = await asyncio.to_thread(self._embed, provider, texts)
        except ProviderError as exc:
            ms = int((time.monotonic() - start) * 1000)
            self._log("embed", provider, error=str(exc), ms=ms, **size)
            return str(exc)
        ms = int((time.monotonic() - start) * 1000)
        self._log("embed", provider, tokens=tokens, ms=ms, **size)
        return vectors

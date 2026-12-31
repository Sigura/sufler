"""The models: silero-vad for speech, faster-whisper for text, ECAPA for voice embeddings."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

RATE = 16000
FRAME = 512  # samples per speech check; the size silero-vad takes at 16 kHz


class Engine(Protocol):
    def new_vad(self) -> Callable[[bytes], float]:
        """A speech detector for one stream: a frame of FRAME samples in, the chance of speech
        out. It keeps state between frames, so each stream gets its own."""
        ...

    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        """Text and language of a speech piece; the language is one of `languages`."""
        ...

    def embed(self, pcm: bytes) -> list[float]: ...


class Models:
    def __init__(self, whisper: str, device: str, cache: Path) -> None:
        import torch
        from faster_whisper import WhisperModel
        from speechbrain.inference.speaker import EncoderClassifier

        self._torch = torch
        compute = "float16" if device.startswith("cuda") else "int8"
        kind, _, index = device.partition(":")
        self._whisper = WhisperModel(
            whisper, device=kind, device_index=int(index or 0), compute_type=compute
        )
        self._ecapa = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            savedir=str(cache / "spkrec-ecapa-voxceleb"),
            run_opts={"device": device},
        )

    def _audio(self, pcm: bytes) -> Any:
        import numpy as np

        return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

    def new_vad(self) -> Callable[[bytes], float]:
        from silero_vad import load_silero_vad

        # torch 2.16 dropped torch.jit.load, which silero's default TorchScript model needs.
        model = load_silero_vad(onnx=True)

        def chance(frame: bytes) -> float:
            return float(model(self._torch.from_numpy(self._audio(frame)), RATE).item())

        return chance

    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        audio = self._audio(pcm)
        prompt = ", ".join(words) or None
        language = languages[0] if len(languages) == 1 else None
        if language is None:
            _, _, probs = self._whisper.detect_language(audio)
            allowed = [(p, lang) for lang, p in probs if lang in languages] or [(0.0, "en")]
            language = max(allowed)[1]
        segments, _ = self._whisper.transcribe(
            audio, language=language, initial_prompt=prompt, beam_size=5, vad_filter=False
        )
        return " ".join(s.text.strip() for s in segments).strip(), language

    def embed(self, pcm: bytes) -> list[float]:
        signal = self._torch.from_numpy(self._audio(pcm)).unsqueeze(0)
        with self._torch.no_grad():
            vector = self._ecapa.encode_batch(signal).squeeze()
        return [float(x) for x in vector.cpu().tolist()]

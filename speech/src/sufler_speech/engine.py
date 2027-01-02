"""The models: silero-vad for speech, GigaAM for Russian text, faster-whisper for the other
languages, ECAPA for voice embeddings."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

RATE = 16000
FRAME = 512  # samples per speech check; the size silero-vad takes at 16 kHz

# GigaAM-v3 RNN-T, pinned: its model code comes with the weights, so each file is checked.
GIGAAM_REPO = "ai-sage/GigaAM-v3"
GIGAAM_REVISION = "c7f128b8accdd9624df905e5c2d7b7a48c27c0d8"
GIGAAM_FILES = {
    "modeling_gigaam.py": "269be43b635b1e510115baa2a843c5cbaa052e8adf0be30dc133a2ba5b5f2d86",
    "config.json": "ca2998f00f064648988111c426deaa4c8bc86872a8bbe443598f2b1511dc0947",
    "pytorch_model.bin": "a89b662052ad2b8129b334ab45c171b04fc6699d69bd6917575013ff79172ec2",
}
GIGAAM_WINDOW_S = 25  # the longest audio the model takes at once


class Engine(Protocol):
    def new_vad(self) -> Callable[[bytes], float]:
        """A speech detector for one stream: a frame of FRAME samples in, the chance of speech
        out. It keeps state between frames, so each stream gets its own."""
        ...

    def detect(self, pcm: bytes, languages: list[str]) -> tuple[str, float]:
        """The likeliest of `languages` for a speech piece, and its probability."""
        ...

    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        """Text and language of a speech piece; the language is one of `languages`, detected
        when there are several."""
        ...

    def embed(self, pcm: bytes) -> list[float]: ...


class GigaAM:
    """Russian speech to text: lowercase, no punctuation, numbers as words. It beats
    whisper large-v3 on Russian (docs/02-capture.md) and is faster."""

    def __init__(self, device: str, cache: Path) -> None:
        import hydra
        import omegaconf
        import torch
        from huggingface_hub import hf_hub_download

        paths = {
            name: Path(
                hf_hub_download(
                    GIGAAM_REPO, name, revision=GIGAAM_REVISION, cache_dir=cache / "huggingface"
                )
            )
            for name in GIGAAM_FILES
        }
        for name, path in paths.items():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != GIGAAM_FILES[name]:
                raise RuntimeError(f"{path} has sha256 {digest}, expected {GIGAAM_FILES[name]}")
        spec = importlib.util.spec_from_file_location(
            "modeling_gigaam", paths["modeling_gigaam.py"]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules["modeling_gigaam"] = module  # the config's _target_ names this module
        spec.loader.exec_module(module)
        config = json.loads(paths["config.json"].read_text(encoding="utf-8"))
        model = hydra.utils.instantiate(
            omegaconf.OmegaConf.create(config["cfg"]["model"]), _recursive_=False
        )
        weights = torch.load(paths["pytorch_model.bin"], map_location="cpu", weights_only=True)
        model.load_state_dict({k.removeprefix("model."): v for k, v in weights.items()})
        self._torch, self._device = torch, torch.device(device)
        self._model = model.to(self._device).eval()

    def __call__(self, audio: Any) -> str:
        torch, model = self._torch, self._model
        window = GIGAAM_WINDOW_S * RATE
        texts = []
        with torch.inference_mode():
            for start in range(0, len(audio), window):
                x = torch.from_numpy(audio[start : start + window]).to(self._device)
                x = x.to(model._dtype).unsqueeze(0)
                length = torch.full([1], x.shape[-1], device=self._device)
                encoded, encoded_len = model.forward(x, length)
                texts.append(model.decoding.decode(model.head, encoded, encoded_len)[0])
        return " ".join(t for t in texts if t)


class Models:
    def __init__(self, whisper: str, device: str, cache: Path, russian: str = "gigaam") -> None:
        import torch
        from faster_whisper import WhisperModel
        from speechbrain.inference.speaker import EncoderClassifier

        self._torch = torch
        compute = "float16" if device.startswith("cuda") else "int8"
        kind, _, index = device.partition(":")
        self._whisper = WhisperModel(
            whisper, device=kind, device_index=int(index or 0), compute_type=compute
        )
        self._gigaam = GigaAM(device, cache) if russian == "gigaam" else None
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

    def detect(self, pcm: bytes, languages: list[str]) -> tuple[str, float]:
        _, _, probs = self._whisper.detect_language(self._audio(pcm))
        allowed = [(p, lang) for lang, p in probs if lang in languages] or [(0.0, "en")]
        probability, language = max(allowed)
        return language, probability

    def transcribe(self, pcm: bytes, languages: list[str], words: list[str]) -> tuple[str, str]:
        audio = self._audio(pcm)
        prompt = ", ".join(words) or None
        language = languages[0] if len(languages) == 1 else self.detect(pcm, languages)[0]
        if language == "ru" and self._gigaam:
            return self._gigaam(audio), language
        segments, _ = self._whisper.transcribe(
            audio, language=language, initial_prompt=prompt, beam_size=5, vad_filter=False
        )
        return " ".join(s.text.strip() for s in segments).strip(), language

    def embed(self, pcm: bytes) -> list[float]:
        signal = self._torch.from_numpy(self._audio(pcm)).unsqueeze(0)
        with self._torch.no_grad():
            vector = self._ecapa.encode_batch(signal).squeeze()
        return [float(x) for x in vector.cpu().tolist()]

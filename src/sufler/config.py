"""Config file: who you are, the providers, and which of them each profile may use."""

from __future__ import annotations

import ipaddress
import json
import os
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import urlsplit

CONFIG_PATH = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "sufler/config.toml"
)

SAMPLE = """\
# Sufler config. Provider keys are never written here: `key_env` names the environment variable.

kb = "~/sufler-kb"

[me]
# Every spelling that should raise the name alert.
names = ["Artur", "Артур"]
read = "en"

# [providers.local]
# url = "http://127.0.0.1:8080/v1"
# model = "local"
# embed_model = "bge-m3"  # optional: the topic-shift flag; in the private profile, the index
# local = true            # allowed only for a loopback or private address, or a host in local_hosts
# vision_model = "local"  # optional: reads screenshots of a task; a llama-server with --mmproj
# max_image_pixels = 2000000  # optional: a screenshot is shrunk to this, or cut into strips

# [providers.deepseek]
# url = "https://api.deepseek.com"
# model = "deepseek-flash"
# key_env = "DEEPSEEK_API_KEY"

# GigaChat through AI Studio: key_env names its API key. rpm keeps sufler under the requests a
# minute the key allows (about 25); past it a call goes to the next provider.
# [providers.gigachat]
# url = "https://api.aistudio.giga.chat/v1"
# model = "GigaChat-4-37B-A4B"
# key_env = "GIGA_TOKEN"
# rpm = 20

# A translation model of text2audio, run on this machine from its checkout: always local.
# Models: nllb-3.3b, seedx-7b, towerplus-9b (en and ru, on a GPU), opus-mt-ru-en.
# [providers.nllb]
# kind = "text2audio"
# dir = "~/text2audio"
# model = "nllb-3.3b"

# local_hosts = ["gpu.lan"]

# A profile calls only the providers it lists, in this order. Private always uses local ones only.
# A screenshot goes to the listed providers with a vision_model, in the same order, or to the
# profile's own `vision` list, which may also name providers used for nothing else:
# vision = ["gpu-vision", "gigachat", "laptop-vision", "deepseek"]
[profiles.company]
providers = []
# A stage can name one of the profile's providers, and a model of it; that stage then calls only
# it. Stages: keeper, details, compact, summary, answer, order (of gathered tiles), translation
# (the subtitle strip). A stage not named here calls the list.
# [profiles.company.stages]
# keeper = { provider = "local" }
# details = { provider = "deepseek", model = "deepseek-pro" }
# translation = { provider = "nllb" }

# The Interview preset always loads this profile: any provider may be listed.
[profiles.interview]
providers = []

[profiles.private]
providers = []

# Meetings from sound: your microphone and what your speakers play go to the speech service.
# This laptop's own service (scripts/start-speech.sh) on its GPU is tried first, then the GPU
# server while it answers, then the laptop's service on its CPU, only while on mains power.
# [speech]
# server = "ws://gpu.lan:8790"
# url = "ws://127.0.0.1:8790"
# token_env = "SUFLER_SPEECH_TOKEN"
# languages = ["en", "ru"]
# mic = "@DEFAULT_SOURCE@"
# others = "@DEFAULT_MONITOR@"
"""


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    url: str
    model: str
    key_env: str = ""
    local: bool = False
    embed_model: str = ""  # for the topic-shift flag; none means no such flag
    kind: str = "openai"  # one of KINDS
    dir: str = ""  # the text2audio checkout of a text2audio provider
    rpm: int = 0  # requests a minute the key allows, shared by providers of one url and key; 0: any
    vision_model: str = ""  # reads screenshots; none means this provider gets no image
    max_image_pixels: int = 2_000_000  # the largest picture it is sent, width times height

    @property
    def can_chat(self) -> bool:
        """A text2audio model only translates."""
        return self.kind != "text2audio"


KINDS = ("openai", "text2audio")


@dataclass(frozen=True)
class SpeechConfig:
    url: str  # this laptop's own speech service; empty when it has none
    token_env: str = ""
    languages: tuple[str, ...] = ("en", "ru")
    mic: str = "@DEFAULT_SOURCE@"
    others: str = "@DEFAULT_MONITOR@"
    server: str = ""  # the GPU server's speech service


STAGES = ("keeper", "details", "compact", "summary", "answer", "order", "translation")


@dataclass(frozen=True)
class Profile:
    name: str
    providers: tuple[ProviderConfig, ...]
    store: bool
    stages: dict[str, ProviderConfig] = field(default_factory=dict)
    vision: tuple[ProviderConfig, ...] = ()  # where screenshots go, in order; () means providers


@dataclass(frozen=True)
class Config:
    kb: Path = Path.home() / "sufler-kb"
    names: tuple[str, ...] = ()
    read: str = "en"
    profiles: dict[str, Profile] = field(
        default_factory=lambda: {
            "company": Profile("company", (), True),
            "interview": Profile("interview", (), True),
            "private": Profile("private", (), False),
        }
    )
    speech: SpeechConfig | None = None
    settings: Settings = field(default_factory=lambda: Settings())

    def profile(self, name: str) -> Profile:
        if name not in self.profiles:
            raise ConfigError(f"unknown profile '{name}'; known: {', '.join(self.profiles)}")
        return self.profiles[name]


SETTINGS_NAME = "settings.json"


@dataclass(frozen=True)
class Settings:
    """Advanced settings, edited by hand in settings.json of the knowledge base, so Syncthing
    gives both machines the same ones."""

    # Speech and embeddings may run on this laptop's CPU on battery too (task 8 keeps them off).
    cpu_work_on_battery: bool = False
    # While on a lesser speech option, how often a better one is looked for.
    speech_check_s: float = 10.0
    # How often the laptop's own speech service checks the power.
    power_check_s: float = 10.0
    # The whisper model a speech service with no GPU starts with (scripts/start-speech.sh).
    cpu_whisper_model: str = "small"
    # Never offer the small model on the laptop's CPU: sound waits for the server or a GPU.
    always_hq: bool = False
    # Kept sound, all calls together, stops growing at this size: what is said then is not kept.
    kept_max_mb: float = 2048.0
    # Kept sound older than this is deleted when the hub starts.
    kept_max_days: float = 7.0
    # In a call the store is searched on a question to you, on a change of topic, and otherwise
    # at most once in this many seconds of talk.
    search_every_s: float = 15.0
    # A key word on more tiles than this names no subject (a broad tag such as "python"), so it
    # makes no siblings.
    broad_key: int = 3
    # A translation for the subtitle strip that takes longer than this is dropped.
    translation_wait_s: float = 3.0


@dataclass(frozen=True)
class Machine:
    gpu: bool
    mains: bool
    cpu_work_on_battery: bool = False

    @property
    def cpu_allowed(self) -> bool:
        """This machine's CPU may do speech and embedding work."""
        return self.mains or self.cpu_work_on_battery


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def this_machine() -> Machine:
    """An NVIDIA GPU, and mains power: a machine with no battery is always on mains."""
    gpu = any(Path("/proc/driver/nvidia/gpus").glob("*"))
    supplies = list(Path("/sys/class/power_supply").glob("*"))
    batteries = [p for p in supplies if _read(p / "type") == "Battery"]
    plugged = any(_read(p / "online") == "1" for p in supplies if p not in batteries)
    return Machine(gpu, plugged or not batteries)


def machine_for(config: Config) -> Machine:
    return replace(this_machine(), cpu_work_on_battery=config.settings.cpu_work_on_battery)


def load_settings(kb: Path) -> Settings:
    path = kb / SETTINGS_NAME
    if not path.exists():
        return Settings()
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: must be a JSON object")
    defaults = Settings()
    known = sorted(f.name for f in fields(Settings))
    for key, value in raw.items():
        if key not in known:
            raise ConfigError(f"{path}: unknown setting '{key}'; known: {', '.join(known)}")
        default = getattr(defaults, key)
        if isinstance(default, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ConfigError(f"{path}: '{key}' must be a number of seconds above 0")
            raw[key] = float(value)
        elif type(value) is not type(default) or value == "":
            raise ConfigError(f"{path}: '{key}' must be a {type(default).__name__}")
    return Settings(**raw)


def on_this_machine(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def on_battery_cpu(url: str, machine: Machine) -> bool:
    """Work sent to `url` would run on this machine's CPU while it is on battery: it is not
    sent (task 8)."""
    return on_this_machine(url) and not machine.gpu and not machine.cpu_allowed


def is_local_url(url: str, local_hosts: tuple[str, ...]) -> bool:
    host = urlsplit(url).hostname or ""
    if host in local_hosts or host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def _stages(
    path: Path,
    profile: str,
    raw: dict[str, object],
    providers: dict[str, ProviderConfig],
    listed: list[str],
) -> dict[str, ProviderConfig]:
    """The provider each stage names, with its model. Only a provider the profile lists can be
    named, so a stage never reaches past what the profile allows."""
    named = raw.get("stages", {})
    if not isinstance(named, dict):
        raise ConfigError(f"{path}: profiles.{profile}.stages must be a table")
    stages: dict[str, ProviderConfig] = {}
    for stage, pick in named.items():
        if stage not in STAGES:
            raise ConfigError(
                f"{path}: profile '{profile}' names unknown stage '{stage}'; known: "
                f"{', '.join(STAGES)}"
            )
        if not isinstance(pick, dict) or pick.get("provider") not in listed:
            raise ConfigError(
                f"{path}: stage '{stage}' of profile '{profile}' must name one of its providers "
                f'{listed} as {{ provider = "..." }}'
            )
        provider = providers[pick["provider"]]
        if not provider.can_chat and stage != "translation":
            raise ConfigError(
                f"{path}: stage '{stage}' of profile '{profile}' names '{provider.name}', a "
                "text2audio model, which only translates"
            )
        stages[stage] = replace(provider, model=str(pick.get("model", provider.model)))
    return stages


def _vision(
    path: Path, profile: str, raw: dict[str, object], providers: dict[str, ProviderConfig]
) -> tuple[ProviderConfig, ...]:
    """The profile's own order for screenshots. It may name any provider with a vision model,
    listed in `providers` or not; the private profile only local ones."""
    named = raw.get("vision", [])
    if not isinstance(named, list):
        raise ConfigError(f"{path}: profiles.{profile}.vision must be a list of provider names")
    unknown = [n for n in named if n not in providers]
    if unknown:
        raise ConfigError(f"{path}: profile '{profile}' vision names unknown providers: {unknown}")
    blind = [n for n in named if not providers[n].vision_model]
    if blind:
        raise ConfigError(
            f"{path}: profile '{profile}' vision names providers without a vision_model: {blind}"
        )
    if profile == "private" and (outside := [n for n in named if not providers[n].local]):
        raise ConfigError(
            f"{path}: the private profile may list local providers only, not {outside}"
        )
    return tuple(providers[n] for n in named)


def load(path: Path = CONFIG_PATH) -> Config:
    if not path.exists():
        return Config(settings=load_settings(Config().kb))
    with path.open("rb") as f:
        raw = tomllib.load(f)
    local_hosts = tuple(raw.get("local_hosts", ()))
    providers: dict[str, ProviderConfig] = {}
    for name, p in raw.get("providers", {}).items():
        kind = p.get("kind", "openai")
        if kind not in KINDS:
            raise ConfigError(
                f"{path}: provider '{name}' has unknown kind '{kind}'; known: {', '.join(KINDS)}"
            )
        try:
            if kind == "text2audio":
                # It runs on this machine, so it is local whatever the profile.
                folder = str(Path(p["dir"]).expanduser())
                provider = ProviderConfig(name, "", p["model"], local=True, kind=kind, dir=folder)
            else:
                provider = ProviderConfig(
                    name,
                    p["url"].rstrip("/"),
                    p["model"],
                    p.get("key_env", ""),
                    p.get("local", False),
                    p.get("embed_model", ""),
                    kind,
                    rpm=p.get("rpm", 0),
                    vision_model=p.get("vision_model", ""),
                    max_image_pixels=p.get("max_image_pixels", 2_000_000),
                )
        except KeyError as exc:
            raise ConfigError(f"{path}: provider '{name}' has no {exc}") from exc
        if not isinstance(provider.rpm, int) or provider.rpm < 0:
            raise ConfigError(f"{path}: provider '{name}' has rpm {provider.rpm!r}; give a count")
        pixels = provider.max_image_pixels
        if not isinstance(pixels, int) or isinstance(pixels, bool) or pixels < 100_000:
            raise ConfigError(
                f"{path}: provider '{name}' has max_image_pixels {pixels!r}; give at least 100000"
            )
        remote = provider.kind != "text2audio" and not is_local_url(provider.url, local_hosts)
        if provider.local and remote:
            raise ConfigError(
                f"{path}: provider '{name}' is marked local, but {provider.url} is not a loopback "
                "or private address and its host is not in local_hosts"
            )
        providers[name] = provider
    profiles: dict[str, Profile] = {}
    for name in ("company", "interview", "private"):
        listed = raw.get("profiles", {}).get(name, {}).get("providers", [])
        unknown = [p for p in listed if p not in providers]
        if unknown:
            raise ConfigError(f"{path}: profile '{name}' lists unknown providers: {unknown}")
        chosen = tuple(providers[p] for p in listed)
        if name == "private":
            outside = [p.name for p in chosen if not p.local]
            if outside:
                raise ConfigError(
                    f"{path}: the private profile may list local providers only, not {outside}"
                )
        stages = _stages(path, name, raw.get("profiles", {}).get(name, {}), providers, listed)
        vision = _vision(path, name, raw.get("profiles", {}).get(name, {}), providers)
        profiles[name] = Profile(
            name, chosen, store=name != "private", stages=stages, vision=vision
        )
    speech = None
    if "speech" in raw:
        sp = raw["speech"]
        if not sp.get("url") and not sp.get("server"):
            raise ConfigError(f"{path}: [speech] has no url and no server")
        for key in ("url", "server"):
            # Private meetings use it too, so the sound must not leave your own network.
            if sp.get(key) and not is_local_url(sp[key], local_hosts):
                raise ConfigError(
                    f"{path}: [speech] {key} {sp[key]} is not a loopback or private address and "
                    "its host is not in local_hosts"
                )
        speech = SpeechConfig(
            sp.get("url", ""),
            sp.get("token_env", ""),
            tuple(sp.get("languages", ("en", "ru"))),
            sp.get("mic", "@DEFAULT_SOURCE@"),
            sp.get("others", "@DEFAULT_MONITOR@"),
            sp.get("server", ""),
        )
    me = raw.get("me", {})
    kb = Path(raw.get("kb", "~/sufler-kb")).expanduser()
    return Config(
        kb=kb,
        names=tuple(me.get("names", ())),
        read=me.get("read", "en"),
        profiles=profiles,
        speech=speech,
        settings=load_settings(kb),
    )

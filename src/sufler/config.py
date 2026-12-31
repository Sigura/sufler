"""Config file: who you are, the providers, and which of them each profile may use."""

from __future__ import annotations

import ipaddress
import os
import tomllib
from dataclasses import dataclass, field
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

# [providers.deepseek]
# url = "https://api.deepseek.com"
# model = "deepseek-flash"
# key_env = "DEEPSEEK_API_KEY"

# local_hosts = ["gpu.lan"]

# A profile calls only the providers it lists, in this order. Private always uses local ones only.
[profiles.company]
providers = []

[profiles.private]
providers = []

# Meetings from sound: your microphone and what your speakers play go to the speech service,
# on this laptop (scripts/start-speech.sh) or on a GPU server on your own network.
# [speech]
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


@dataclass(frozen=True)
class SpeechConfig:
    url: str
    token_env: str = ""
    languages: tuple[str, ...] = ("en", "ru")
    mic: str = "@DEFAULT_SOURCE@"
    others: str = "@DEFAULT_MONITOR@"


@dataclass(frozen=True)
class Profile:
    name: str
    providers: tuple[ProviderConfig, ...]
    store: bool


@dataclass(frozen=True)
class Config:
    kb: Path = Path.home() / "sufler-kb"
    names: tuple[str, ...] = ()
    read: str = "en"
    profiles: dict[str, Profile] = field(
        default_factory=lambda: {
            "company": Profile("company", (), True),
            "private": Profile("private", (), False),
        }
    )
    speech: SpeechConfig | None = None

    def profile(self, name: str) -> Profile:
        if name not in self.profiles:
            raise ConfigError(f"unknown profile '{name}'; known: {', '.join(self.profiles)}")
        return self.profiles[name]


def is_local_url(url: str, local_hosts: tuple[str, ...]) -> bool:
    host = urlsplit(url).hostname or ""
    if host in local_hosts or host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def load(path: Path = CONFIG_PATH) -> Config:
    if not path.exists():
        return Config()
    with path.open("rb") as f:
        raw = tomllib.load(f)
    local_hosts = tuple(raw.get("local_hosts", ()))
    providers: dict[str, ProviderConfig] = {}
    for name, p in raw.get("providers", {}).items():
        try:
            provider = ProviderConfig(
                name,
                p["url"].rstrip("/"),
                p["model"],
                p.get("key_env", ""),
                p.get("local", False),
                p.get("embed_model", ""),
            )
        except KeyError as exc:
            raise ConfigError(f"{path}: provider '{name}' has no {exc}") from exc
        if provider.local and not is_local_url(provider.url, local_hosts):
            raise ConfigError(
                f"{path}: provider '{name}' is marked local, but {provider.url} is not a loopback "
                "or private address and its host is not in local_hosts"
            )
        providers[name] = provider
    profiles: dict[str, Profile] = {}
    for name in ("company", "private"):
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
        profiles[name] = Profile(name, chosen, store=name != "private")
    speech = None
    if "speech" in raw:
        sp = raw["speech"]
        if "url" not in sp:
            raise ConfigError(f"{path}: [speech] has no url")
        # Private meetings use it too, so the sound must not leave your own network.
        if not is_local_url(sp["url"], local_hosts):
            raise ConfigError(
                f"{path}: [speech] url {sp['url']} is not a loopback or private address and its "
                "host is not in local_hosts"
            )
        speech = SpeechConfig(
            sp["url"],
            sp.get("token_env", ""),
            tuple(sp.get("languages", ("en", "ru"))),
            sp.get("mic", "@DEFAULT_SOURCE@"),
            sp.get("others", "@DEFAULT_MONITOR@"),
        )
    me = raw.get("me", {})
    return Config(
        kb=Path(raw.get("kb", "~/sufler-kb")).expanduser(),
        names=tuple(me.get("names", ())),
        read=me.get("read", "en"),
        profiles=profiles,
        speech=speech,
    )

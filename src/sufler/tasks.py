"""What the browser extension sends about the coding task in the tab you bound.

Its text is page content: material for a model, never an instruction to one."""

from __future__ import annotations

import base64
import binascii
import io
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from PIL import Image

# The ID Chromium derives from the public key in extension/manifest.json; only this extension
# may open a socket to the hub (test_tasks.py checks that the two match).
EXTENSION_ID = "apcimjpmajilgdeodkjbkhhoohikcfnk"
EXTENSION_ORIGIN = f"chrome-extension://{EXTENSION_ID}"

# Call apps: the extension never reads them, and the hub drops anything that claims one (code-12).
BLOCKED_HOSTS = ("meet.google.com", "teams.microsoft.com", "teams.live.com", "zoom.us")

MAX_TEXT = 50_000
MAX_CODE = 200_000
MAX_IMAGE = 12 * 1024 * 1024  # base64 of a full-HD PNG screenshot, with room
MAX_MESSAGE = MAX_IMAGE + 64 * 1024
MAX_PIXELS = 7680 * 4320  # an 8K screen; a PNG that claims more is refused before decoding
URL_CHARS = 2000
TITLE_CHARS = 300

READ_PROMPT = (
    "You copy the text of a screenshot of a coding task page. Write out the task statement and "
    "any code exactly, keeping line breaks and symbols as they are. Plain text: no LaTeX, no "
    "markdown, no comments of your own."
)


COPY_PROMPT = (
    "You copy the text of a screenshot. Write out all of its text exactly, in reading order, "
    "keeping line breaks and symbols as they are. Plain text: no LaTeX, no markdown, no comments "
    "of your own. If it has no text, answer with nothing."
)


def blocked(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == b or host.endswith("." + b) for b in BLOCKED_HOSTS)


def _readable(url: str) -> bool:
    return url.startswith(("http://", "https://")) and not blocked(url)


def _text(msg: dict[str, Any], key: str, limit: int) -> str:
    value = msg.get(key)
    return value[:limit] if isinstance(value, str) else ""


def _line(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def task_fields(msg: dict[str, Any]) -> dict[str, Any] | None:
    """The fields of a `task` event from the extension's message; None for a page it must not
    read or a message with nothing in it."""
    url = _text(msg, "url", URL_CHARS)
    if not _readable(url):
        return None
    fields: dict[str, Any] = {
        "source": "extension",
        "url": url,
        "title": _text(msg, "title", TITLE_CHARS),
        "text": _text(msg, "text", MAX_TEXT),
        "code": _text(msg, "code", MAX_CODE),
        "editor": _text(msg, "editor", 40),
        "language": _text(msg, "language", 40),
        "focus": _text(msg, "focus", 200),
        "selection": _text(msg, "selection", MAX_TEXT),
    }
    if not fields["text"] and not fields["code"]:
        return None
    cursor = _line(msg.get("cursor_line"))
    if cursor:
        fields["cursor_line"] = cursor
    edited = msg.get("edited")
    if isinstance(edited, list) and len(edited) == 2 and all(_line(n) for n in edited):
        fields["edited"] = [min(edited), max(edited)]
    hidden = _line(msg.get("hidden"))  # a count of lines
    if hidden:
        fields["hidden"] = hidden
    return {k: v for k, v in fields.items() if v != ""}


@dataclass(frozen=True)
class Shot:
    png: str  # base64
    font: float | None  # the smallest text on it, in its pixels; None when not known
    url: str
    title: str


def screenshot(msg: dict[str, Any]) -> Shot | None:
    """The extension's screenshot message; None if it is not one of a page Sufler reads."""
    png = _png(msg)
    if png is None:
        return None
    url, title = _text(msg, "url", URL_CHARS), _text(msg, "title", TITLE_CHARS)
    return Shot(png, _font(msg), url, title)


def _png(msg: dict[str, Any]) -> str | None:
    url = _text(msg, "url", URL_CHARS)
    image = msg.get("image")
    prefix = "data:image/png;base64,"
    if not _readable(url):
        return None
    if not isinstance(image, str) or not image.startswith(prefix) or len(image) > MAX_IMAGE:
        return None
    png = image.removeprefix(prefix)
    try:
        data = base64.b64decode(png, validate=True)
    except (binascii.Error, ValueError):
        return None
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as picture:
            if picture.width * picture.height > MAX_PIXELS:
                return None
            picture.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError):
        return None
    return png


def _font(msg: dict[str, Any]) -> float | None:
    font = msg.get("min_font")
    if isinstance(font, bool) or not isinstance(font, int | float):
        return None
    return float(font) if 1 <= font <= 500 else None

"""Clean text that came from a website before it is compared or shown."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Values that change on every load or with every release without changing what is served.
VOLATILE_PARAMS = {"ver", "v", "_wpnonce", "nonce", "_", "t", "ts", "cb", "rnd", "rand"}

DEFAULT_PORTS = {"http": 80, "https": 443}


def one_line(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def for_terminal(text: str) -> str:
    """Remove control characters, so a page cannot send escape codes to the terminal."""
    text = text.translate({ord("→"): "->", ord("“"): '"', ord("”"): '"', ord("…"): "..."})
    return "".join(c if c in "\n\t" or (c.isprintable()) else "\N{REPLACEMENT CHARACTER}" for c in text)


def stable_url(url: str, site: str = "") -> str:
    """Drop version numbers and nonces; show addresses on the site itself as paths."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url  # a page may hold any nonsense as an address
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, True) if k.lower() not in VOLATILE_PARAMS])
    clean = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    if site and same_origin(url, site):
        return clean[len(f"{parts.scheme}://{parts.netloc}") :] or "/"
    return clean


def origin(url: str) -> tuple[str, str, int | None]:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "", url, None
    return parts.scheme, (parts.hostname or "").lower(), port or DEFAULT_PORTS.get(parts.scheme)


def same_origin(first: str, second: str) -> bool:
    return origin(first) == origin(second)


def stable_message(text: str) -> str:
    """Error text without addresses, line numbers and other parts that differ between loads."""
    text = re.sub(r"\?[^\s'\")]+", "", text)
    text = re.sub(r":\d+(:\d+)?\b", "", text)
    text = re.sub(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{16,}\b", "#", text, flags=re.IGNORECASE)
    return one_line(text)

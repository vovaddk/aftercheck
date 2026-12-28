"""Choose the pages to check: the given ones, and one of every template type."""

from __future__ import annotations

import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from aftercheck.capture import Camera, basic_auth, page_url
from aftercheck.config import Config
from aftercheck.text import same_origin

MAX_SITEMAPS = 30
MAX_BYTES = 10_000_000
MISSING_PATH = "/aftercheck-page-that-does-not-exist/"


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


@dataclass
class Found:
    pages: list[tuple[str, str]] = field(default_factory=list)  # address, why it was chosen
    caveats: list[str] = field(default_factory=list)


def http_client(config: Config) -> httpx.Client:
    # Redirects are followed by hand where needed: credentials must not leave the site.
    return httpx.Client(
        timeout=config.network.timeout_seconds,
        headers={"User-Agent": "aftercheck", **basic_auth(config)},
        follow_redirects=False,
    )


def fetch(client: httpx.Client, url: str, site: str) -> Answer | None:
    """Get an address of the site, but never more than MAX_BYTES of it."""
    for _ in range(5):
        if not same_origin(url, site):
            return None
        try:
            with client.stream("GET", url) as response:
                if not response.is_redirect:
                    body = bytearray()
                    for chunk in response.iter_bytes(65536):
                        body += chunk
                        if len(body) > MAX_BYTES:
                            break
                    return Answer(response.status_code, bytes(body[:MAX_BYTES]))
                url = urljoin(url, response.headers.get("location", ""))
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return None
    return None


def read_sitemaps(client: httpx.Client, site: str, limit: int) -> list[str]:
    """Page addresses from the sitemaps, taken in turns so that every kind of content is present."""
    waiting = [f"{site}/wp-sitemap.xml", f"{site}/sitemap_index.xml", f"{site}/sitemap.xml"]
    robots = fetch(client, f"{site}/robots.txt", site)
    if robots is not None and robots.status == 200:
        listed = re.findall(r"(?im)^sitemap:\s*(\S+)", robots.text)
        waiting = listed or waiting
    seen: set[str] = set()
    lists: list[list[str]] = []
    while waiting and len(seen) < MAX_SITEMAPS:
        url = waiting.pop(0)
        if url in seen or not same_origin(url, site):
            continue
        seen.add(url)
        response = fetch(client, url, site)
        if response is None or response.status != 200:
            continue
        kind, addresses = parse_sitemap(response.body)
        if kind == "sitemapindex":
            waiting = addresses + waiting
        elif addresses:
            lists.append([a for a in addresses if same_origin(a, site)])
    result: list[str] = []
    for row in range(max((len(item) for item in lists), default=0)):
        for item in lists:
            if row < len(item) and item[row] not in result:
                result.append(item[row])
                if len(result) >= limit:
                    return result
    return result


def parse_sitemap(content: bytes) -> tuple[str, list[str]]:
    if content[:2] == b"\x1f\x8b":
        try:
            # Unpacked piece by piece: a small file can hold gigabytes.
            content = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(content, MAX_BYTES)
        except zlib.error:
            return "", []
    try:
        root = ElementTree.fromstring(content)
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        return "", []
    kind = str(root.tag).rsplit("}", 1)[-1]
    addresses = []
    for entry in root:
        for child in entry:
            if str(child.tag).rsplit("}", 1)[-1] == "loc" and child.text:
                addresses.append(child.text.strip())
    return kind, addresses


def choose_pages(config: Config, camera: Camera, pause: Callable[[], None]) -> Found:
    settings = config.pages
    found = Found([(page_url(config, path), "from the settings") for path in dict.fromkeys(settings.paths)])
    if len(found.pages) > settings.max_pages:
        found.caveats.append(f"max_pages is {settings.max_pages}, but {len(found.pages)} pages are listed")
        return found
    listed = {url for url, _ in found.pages}
    templates: set[str] = set()
    candidates: list[str] = []
    if settings.sitemap:
        with http_client(config) as client:
            candidates = read_sitemaps(client, config.site.url, settings.scan_limit)
        if not candidates:
            found.caveats.append("no sitemap was found, so only the listed pages were checked")
    if settings.templates:
        candidates += [f"{config.site.url}/?s=a", config.site.url + MISSING_PATH]
        for url in listed:
            pause()
            templates.add(camera.template_of(url))
    extra: list[tuple[str, str]] = []
    for url in candidates:
        if len(found.pages) + len(extra) >= settings.max_pages:
            break
        if url in listed or not urlsplit(url).scheme.startswith("http"):
            continue
        if not settings.templates:
            extra.append((url, "from the sitemap"))
            continue
        if url.endswith(MISSING_PATH):
            name = "error404"
        else:
            pause()
            name = camera.template_of(url)
        if name and name not in templates:
            templates.add(name)
            extra.append((url, f"template {name}"))
    found.pages += extra
    return found

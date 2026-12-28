from __future__ import annotations

import http.server
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from PIL import Image

from aftercheck.config import Config
from aftercheck.model import PageShot, Sample, Snapshot

Reply = tuple[int, dict[str, str], str]


@dataclass
class Web:
    """A tiny website. `pages` maps a path to HTML, or to a function that makes a reply."""

    url: str = ""
    pages: dict[str, str | Callable[[], Reply]] = field(default_factory=dict)
    requests: list[tuple[str, str]] = field(default_factory=list)


@pytest.fixture
def web() -> Iterator[Web]:
    site = Web()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            site.requests.append((self.command, self.path))
            status, headers, body = 200, dict[str, str](), ""
            page = site.pages.get(self.path, site.pages.get(self.path.split("?")[0]))
            if page is None:
                status, body = 404, "<h1>Nothing here</h1>"
            elif callable(page):
                status, headers, body = page()
            else:
                body = page
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", headers.pop("Content-Type", "text/html; charset=utf-8"))
            self.send_header("Content-Length", str(len(data)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET

        def log_message(self, *_: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    site.url = f"http://127.0.0.1:{server.server_port}"
    yield site
    server.shutdown()
    server.server_close()


def settings(url: str = "https://example.com", **parts: object) -> Config:
    return Config.model_validate(
        {
            "site": {"url": url},
            "pages": {"delay_seconds": 0},
            "viewport": [{"name": "desktop", "width": 800, "height": 600}],
            **parts,
        }
    )


@dataclass
class Shots:
    """Builds pairs of snapshots without a browser."""

    root: Path
    config: Config = field(default_factory=settings)
    count: int = 0

    def picture(self, folder: str, draw: Callable[[Image.Image], None] | None = None) -> str:
        self.count += 1
        image = Image.new("RGB", (160, 160), "white")
        if draw:
            draw(image)
        name = f"{self.count}.png"
        (self.root / folder).mkdir(exist_ok=True)
        image.save(self.root / folder / name)
        return name

    def snapshot(self, folder: str, samples: list[Sample], **parts: object) -> Snapshot:
        for sample in samples:
            sample.status = sample.status or 200
            sample.final_url = sample.final_url or "/"
            sample.image = sample.image or self.picture(folder)
        return Snapshot.model_validate(
            {
                "name": folder,
                "created": "2026-01-01T00:00:00+00:00",
                "tool": "test",
                "settings": self.config.fingerprint(),
                "site": self.config.site.url,
                "frozen_time": 0,
                "pages": [PageShot(url="https://example.com/", why="test", samples=samples)],
                **parts,
            }
        )


@pytest.fixture
def shots(tmp_path: Path) -> Shots:
    return Shots(tmp_path)

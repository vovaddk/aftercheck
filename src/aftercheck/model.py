"""What a snapshot stores on disk."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from aftercheck.errors import AftercheckError

SCHEMA = 1


class Stored(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sample(Stored):
    """One load of one page on one screen size."""

    viewport: str
    error: str = ""
    status: int = 0
    final_url: str = ""
    server_ms: float = 0
    cache: str = ""
    php_errors: list[str] = []
    js_errors: list[str] = []
    console: list[str] = []
    failed: list[str] = []
    failed_external: list[str] = []
    headings: list[str] = []
    buttons: list[str] = []
    menu: list[str] = []
    forms: list[str] = []
    broken_images: list[str] = []
    lines: list[str] = []
    title: str = ""
    description: str = ""
    canonical: str = ""
    robots: str = ""
    structured: list[str] = []
    overflow: int = 0
    boxes: dict[str, tuple[int, int, int, int]] = {}
    image: str = ""


class PageShot(Stored):
    url: str
    why: str
    samples: list[Sample] = []

    def on(self, viewport: str) -> list[Sample]:
        return [s for s in self.samples if s.viewport == viewport]

    @property
    def trouble(self) -> str:
        """Why this page cannot be judged, or nothing when at least one load of it worked."""
        # The "not found" page is asked for on purpose.
        if any(not s.error and (s.status < 400 or self.why.endswith("error404")) for s in self.samples):
            return ""
        return next((s.error or f"answers {s.status}" for s in self.samples), "was not loaded")


class ScenarioResult(Stored):
    name: str
    status: Literal["passed", "failed", "skipped"]
    message: str = ""


class Component(Stored):
    """An installed plugin or theme."""

    kind: Literal["plugin", "theme"]
    slug: str
    status: str
    version: str


class WpState(Stored):
    core: str
    components: list[Component] = []


class Snapshot(Stored):
    format: int = SCHEMA
    name: str
    created: str
    tool: str
    browser: str = ""
    settings: str
    site: str
    frozen_time: float
    pages: list[PageShot]
    endpoints: dict[str, int] = {}
    robots_blocks_all: bool = False
    scenarios: list[ScenarioResult] = []
    wp: WpState | None = None
    log_errors: list[str] | None = None  # new in debug.log while the snapshot was taken
    log_known: list[str] = []  # in debug.log before that
    caveats: list[str] = []

    def page(self, url: str) -> PageShot | None:
        return next((p for p in self.pages if p.url == url), None)

    @property
    def unusable(self) -> bool:
        return all(page.trouble or page.why.endswith("error404") for page in self.pages)

    def must_be_usable(self) -> None:
        """Two broken snapshots look the same. That must never end in "nothing broke"."""
        if self.unusable:
            reason = next((f"{page.url} {page.trouble}" for page in self.pages if page.trouble), "no pages")
            raise AftercheckError(f"no page of the site works in snapshot {self.name}: {reason}")

    def save(self, folder: Path) -> None:
        write_atomic(folder / "snapshot.json", self.model_dump_json(indent=1))


def load_snapshot(folder: Path) -> Snapshot:
    file = folder / "snapshot.json"
    try:
        snapshot = Snapshot.model_validate_json(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AftercheckError(f"there is no finished snapshot in {folder}") from None
    except ValidationError:
        raise AftercheckError(f"{file} is damaged or was written by another version of aftercheck") from None
    return snapshot


def write_atomic(path: Path, text: str) -> None:
    """Never leave a half-written file behind, whatever happens to this process."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    with partial.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    partial.replace(path)

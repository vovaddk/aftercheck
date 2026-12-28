"""Take a snapshot: every page, several times, on every screen size."""

from __future__ import annotations

import sys
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from aftercheck import __version__, images, scenarios
from aftercheck.capture import Camera, camera
from aftercheck.config import Config
from aftercheck.discover import choose_pages, fetch, http_client
from aftercheck.errors import AftercheckError
from aftercheck.model import PageShot, Sample, Snapshot
from aftercheck.phplog import in_log
from aftercheck.text import for_terminal
from aftercheck.wpcli import WordPress

ENDPOINTS = ("/wp-login.php", "/wp-sitemap.xml", "/wp-json/")
# These may differ between loads without a page counting as restless.
NOT_COMPARED = {"image", "server_ms", "cache", "boxes", "lines"}


def say(message: str) -> None:
    print(for_terminal(message), file=sys.stderr, flush=True)


@dataclass
class Photographer:
    """Takes snapshots with one set of settings."""

    config: Config
    wordpress: WordPress | None = None
    report: Callable[[str], None] = say

    def take(self, folder: Path, name: str, like: Snapshot | None = None) -> Snapshot:
        """Take a snapshot. With `like`, use the same pages and the same frozen time as before."""
        if (folder / "snapshot.json").exists():
            raise AftercheckError(f"{folder} already holds a snapshot")
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC)
        frozen = like.frozen_time if like else now.replace(microsecond=0).timestamp()
        log_start = self.wordpress.log_position() if self.wordpress else None
        known: list[str] = []
        if like:
            known = sorted({*like.log_known, *(like.log_errors or [])})
        elif self.wordpress and log_start:
            known = in_log(self.wordpress.log_before(log_start))
        with camera(self.config, frozen) as cam:
            if like:
                pages = [PageShot(url=page.url, why=page.why) for page in like.pages]
                caveats: list[str] = []
            else:
                self.report("choosing pages")
                found = choose_pages(self.config, cam, self._pause)
                pages = [PageShot(url=url, why=why) for url, why in found.pages]
                caveats = found.caveats
            snapshot = Snapshot(
                name=name,
                created=now.isoformat(timespec="seconds"),
                tool=__version__,
                browser=cam.version,
                settings=self.config.fingerprint(),
                site=self.config.site.url,
                frozen_time=frozen,
                pages=pages,
                log_known=known,
                caveats=caveats,
            )
            self._warm_up(snapshot)
            settings = self.config.noise
            # Round after round and not page after page: minutes pass between two loads of a page,
            # so things that change slowly are seen to change.
            for number in range(1, settings.samples + 1):
                self.report(f"{name}: load {number} of {settings.samples}, {len(pages)} pages")
                self._round(cam, folder, pages, number)
            restless = [page for page in pages if self._is_restless(folder, page)]
            for number in range(settings.samples + 1, settings.noisy_samples + 1):
                if restless:
                    self.report(
                        f"{name}: extra load {number}, {len(restless)} pages that change by themselves"
                    )
                    self._round(cam, folder, restless, number)
            if self.config.scenario:
                self.report(f"{name}: {len(self.config.scenario)} scenarios")
                snapshot.scenarios = scenarios.run_all(self.config, cam)
        self._finish(snapshot, log_start)
        if like is None:
            snapshot.must_be_usable()
        snapshot.save(folder)
        return snapshot

    def add_loads(self, folder: Path, snapshot: Snapshot, urls: set[str]) -> None:
        """Load some pages again, to see whether a finding is still there."""
        chosen = [page for page in snapshot.pages if page.url in urls]
        with camera(self.config, snapshot.frozen_time) as cam:
            first = max(len(page.samples) for page in snapshot.pages) + 1
            for number in range(first, first + self.config.noise.samples):
                self.report(f"{snapshot.name}: checking {len(chosen)} pages again")
                self._round(cam, folder, chosen, number)
        snapshot.save(folder)

    def _round(self, cam: Camera, folder: Path, pages: list[PageShot], number: int) -> None:
        for page in pages:
            for viewport in self.config.viewport:
                self._pause()
                file = folder / f"{hash_name(page.url):08x}-{viewport.name}-{number}.png"
                page.samples.append(cam.shoot(page.url, viewport, file))

    def _is_restless(self, folder: Path, page: PageShot) -> bool:
        for viewport in self.config.viewport:
            samples = page.on(viewport.name)
            facts = {sample.model_dump_json(exclude=NOT_COMPARED) for sample in samples}
            pictures = [folder / sample.image for sample in samples if sample.image]
            if len(facts) > 1 or (len(pictures) > 1 and images.differ(pictures)):
                return True
        return False

    def _pause(self) -> None:
        time.sleep(self.config.pages.delay_seconds)

    def _warm_up(self, snapshot: Snapshot) -> None:
        """Visit every page once, so empty caches after an update do not look like a slow site."""
        site = self.config.site.url
        with http_client(self.config) as client:
            for page in snapshot.pages:
                self._pause()
                fetch(client, page.url, site)
            for path in ENDPOINTS:
                snapshot.endpoints[path] = self._status(client, site + path)
            robots = fetch(client, f"{site}/robots.txt", site)
            if robots is not None and robots.status == 200:
                snapshot.robots_blocks_all = blocks_everything(robots.text)

    def _status(self, client: httpx.Client, url: str) -> int:
        """The status code. One slow answer is not enough to call the login page broken."""
        status = 0
        for _ in range(3):
            try:
                status = client.get(url).status_code
            except httpx.HTTPError:
                status = 0
            if 0 < status < 500:
                break
            self._pause()
        return status

    def _finish(self, snapshot: Snapshot, log_start: int | None) -> None:
        loads: list[Sample] = [sample for page in snapshot.pages for sample in page.samples]
        if caches := sorted({sample.cache for sample in loads if sample.cache}):
            snapshot.caveats.append(
                f"some pages came from a cache ({', '.join(caches)}), which can hide the effect of an update"
            )
        if skipped := [item.name for item in snapshot.scenarios if item.status == "skipped"]:
            snapshot.caveats.append(f"scenarios not run, because they change the site: {', '.join(skipped)}")
        if self.wordpress is None:
            snapshot.caveats.append("no [wp] in the settings: debug.log and versions were not read")
            return
        snapshot.wp = self.wordpress.state()
        if log_start is None:
            snapshot.caveats.append("WP_DEBUG_LOG is off, so PHP errors that are not shown were not seen")
        else:
            snapshot.log_errors = in_log(self.wordpress.log_since(log_start))


def hash_name(url: str) -> int:
    """A short, stable number for file names."""
    return zlib.crc32(url.encode())


def blocks_everything(robots: str) -> bool:
    """Does robots.txt keep every crawler out of the whole site?"""
    applies = False
    in_rules = False
    for raw in robots.splitlines():
        key, _, value = raw.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if in_rules:
                applies, in_rules = False, False
            applies = applies or value == "*"
        elif key in ("allow", "disallow"):
            in_rules = True
            if applies and key == "disallow" and value == "/":
                return True
    return False

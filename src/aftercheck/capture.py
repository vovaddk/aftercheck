"""Load pages in a real browser so that two loads of an unchanged page look the same."""

from __future__ import annotations

import base64
import contextlib
import time
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import (
    Browser,
    BrowserContext,
    ConsoleMessage,
    Page,
    Request,
    Response,
    Route,
    sync_playwright,
)
from playwright.sync_api import Error as PlaywrightError

from aftercheck import phplog
from aftercheck.config import Config, Viewport
from aftercheck.errors import AftercheckError
from aftercheck.model import Sample
from aftercheck.text import one_line, same_origin, stable_message, stable_url

MAX_HEIGHT = 12000
ALL_LOADED = "[...document.images].every((image) => image.complete) && document.fonts.status === 'loaded'"
# Resolves when the browser has really drawn a frame. Only then does a page learn what was scrolled
# into view. The usual requestAnimationFrame would not do: it belongs to the clock that we stopped.
FRAME_DRAWN = """
() => new Promise((done) => {
  const observer = new IntersectionObserver(() => { observer.disconnect(); done(); });
  observer.observe(document.documentElement);
})
"""
CACHE_HEADERS = {
    "x-cache", "x-cache-status", "cf-cache-status", "x-litespeed-cache", "x-proxy-cache",
    "x-fastcgi-cache", "x-nginx-cache", "x-varnish-cache", "x-kinsta-cache", "x-sucuri-cache",
    "x-srcache-fetch-status", "x-sg-cache", "x-proxy-cache-info",
}  # fmt: skip
PHONE_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/{version} Mobile Safari/537.36"
)
# Same "random" numbers on every load. crypto.getRandomValues stays untouched.
SEEDED_RANDOM = """
(() => {
  let state = 20260101;
  Math.random = () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
})();
"""
# The clock hands an error from a timer to us instead of the page. Give it back to the page, where
# it is reported like any other error and where the next timers still run.
ERRORS_IN_TIMERS = """
(() => {
  for (const name of ['setTimeout', 'setInterval', 'requestAnimationFrame', 'requestIdleCallback']) {
    const real = window[name];
    window[name] = (callback, ...rest) => {
      const run = typeof callback === 'function' ? callback : () => (0, eval)(String(callback));
      return real.call(window, function (...args) {
        try {
          return run.apply(this, args);
        } catch (error) {
          reportError(error);
        }
      }, ...rest);
    };
  }
})();
"""


def is_blocked(url: str, block: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == name or host.endswith("." + name) for name in block)


def cache_state(headers: dict[str, str]) -> str:
    """Say which cache answered, because a cached page hides the update."""
    for name, value in headers.items():
        if name in CACHE_HEADERS and "hit" in value.lower():
            return name
    return "age" if headers.get("age", "0") not in ("", "0") else ""


class Camera:
    """One browser. Every page load gets its own clean context: no cookies, no cache."""

    def __init__(self, browser: Browser, config: Config, frozen_time: float) -> None:
        self._browser = browser
        self._config = config
        self._time = frozen_time
        self._script = files("aftercheck").joinpath("page.js").read_text(encoding="utf-8")
        self._fix_times = files("aftercheck").joinpath("times.js").read_text(encoding="utf-8")

    @property
    def version(self) -> str:
        return self._browser.version

    @contextlib.contextmanager
    def context(self, viewport: Viewport, *, frozen: bool) -> Iterator[BrowserContext]:
        extra: dict[str, Any] = {}
        if viewport.mobile:
            extra["user_agent"] = PHONE_AGENT.format(version=self.version)
        if credentials := self._config.site.credentials():
            # Sent to this site only, never to the other hosts a page talks to.
            scheme, host, *_ = urlsplit(self._config.site.url)
            extra["http_credentials"] = {
                "username": credentials[0],
                "password": credentials[1],
                "origin": f"{scheme}://{host}",
            }
        context = self._browser.new_context(
            viewport={"width": viewport.width, "height": viewport.height},
            is_mobile=viewport.mobile,
            has_touch=viewport.mobile,
            reduced_motion="reduce",
            service_workers="block",
            locale="en-US",
            timezone_id="UTC",
            **extra,
        )
        try:
            context.set_default_timeout(self._config.network.timeout_seconds * 1000)
            context.add_init_script(SEEDED_RANDOM)
            if frozen and self._config.noise.freeze_time:
                # The clock of the page stands still and moves only when we move it, so a slider
                # has always made the same number of steps, however slow the server was.
                context.clock.install(time=self._time)
                context.clock.pause_at(self._time + 1)
                context.add_init_script(ERRORS_IN_TIMERS)
            yield context
        finally:
            context.close()

    def shoot(self, url: str, viewport: Viewport, image: Path) -> Sample:
        sample = Sample(viewport=viewport.name)
        with self.context(viewport, frozen=True) as context:
            watcher = _Watcher(self._config, sample)
            try:
                # Inside "try": a tab that crashes, for lack of memory for example, is one bad load.
                page = context.new_page()
                watcher.attach(page)
                response = page.goto(url, wait_until="load")
            except PlaywrightError as error:
                sample.error = one_line(error.message.split("\n")[0])
                return sample
            if response is None:
                sample.error = "the browser got no answer"
                return sample
            try:
                self._describe_response(response, sample)
                self._settle(page, watcher)
                self._photograph(page, viewport, image)
                sample.image = image.name
                self._read(page, viewport, sample)
            except PlaywrightError as error:
                sample.error = one_line(error.message.split("\n")[0])
            watcher.finish()
        return sample

    def template_of(self, url: str) -> str:
        """The template of a page, from the classes WordPress puts on <body>."""
        with self.context(self._config.viewport[0], frozen=False) as context:
            page = context.new_page()
            page.route("**/*", self._only_document)
            try:
                response = page.goto(url, wait_until="domcontentloaded")
                if response is None or response.status >= 400:
                    return ""
                return template_name(str(page.evaluate("document.body ? document.body.className : ''")))
            except PlaywrightError:
                return ""

    @staticmethod
    def _only_document(route: Route) -> None:
        if route.request.resource_type == "document":
            route.continue_()
        else:
            route.abort()

    def _describe_response(self, response: Response, sample: Sample) -> None:
        site = self._config.site.url
        sample.status = response.status
        sample.final_url = stable_url(response.url, site)
        timing = response.request.timing
        sample.server_ms = round(max(0.0, timing["responseStart"] - timing["requestStart"]), 1)
        headers = response.headers
        sample.cache = cache_state(headers)
        sample.robots = headers.get("x-robots-tag", "").lower()
        sample.php_errors = phplog.in_page(response.text())

    def _settle(self, page: Page, watcher: _Watcher) -> None:
        """Let scripts finish and lazy images appear, always in the same number of steps."""
        self._quiet(page, watcher, checks=3)
        height = min(int(page.evaluate("document.documentElement.scrollHeight")), MAX_HEIGHT)
        page.evaluate(
            "document.querySelectorAll('[loading=lazy]').forEach((el) => { el.loading = 'eager'; })"
        )
        view = (page.viewport_size or {"height": 900})["height"]
        steps = max(1, -(-height // view))
        for step in range(1, steps + 1):
            page.evaluate("(y) => window.scrollTo({ top: y, behavior: 'instant' })", step * view)
            page.evaluate(FRAME_DRAWN)
            self._advance(page, 50)
        page.evaluate("window.scrollTo({ top: 0, behavior: 'instant' })")
        page.evaluate(FRAME_DRAWN)
        for _ in range(4):
            self._advance(page, self._config.noise.settle_ms // 4)
            self._quiet(page, watcher)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if page.evaluate(ALL_LOADED):
                break
            time.sleep(0.05)

    def _advance(self, page: Page, milliseconds: int) -> None:
        if self._config.noise.freeze_time:
            page.clock.run_for(milliseconds)
        else:
            page.wait_for_timeout(milliseconds)

    @staticmethod
    def _quiet(page: Page, watcher: _Watcher, checks: int = 1) -> None:
        """Wait until nothing is being downloaded.

        Playwright's "networkidle" is reached once per page and says nothing about requests that
        start later, when the clock of the page moves on.
        """
        deadline = time.monotonic() + 5
        still = 0
        while still < checks and time.monotonic() < deadline:
            # Chats and counters never stop talking to their servers, hence the deadline.
            page.wait_for_timeout(25)
            still = 0 if watcher.loading else still + 1

    def _photograph(self, page: Page, viewport: Viewport, image: Path) -> None:
        noise = self._config.noise
        if noise.hide:
            page.add_style_tag(content=f"{', '.join(noise.hide)} {{ display: none !important; }}")
        if noise.freeze_time:
            page.evaluate(self._fix_times)
        height = int(page.evaluate("document.documentElement.scrollHeight"))
        options: dict[str, Any] = {"full_page": True}
        if height > MAX_HEIGHT:
            options["clip"] = {"x": 0, "y": 0, "width": viewport.width, "height": MAX_HEIGHT}
        page.screenshot(
            path=image,
            animations="disabled",
            caret="hide",
            scale="css",
            mask=[page.locator(selector) for selector in noise.mask],
            mask_color="#808080",
            **options,
        )

    def _read(self, page: Page, viewport: Viewport, sample: Sample) -> None:
        site = self._config.site.url
        found = page.evaluate(
            self._script, {"mask": ", ".join(self._config.noise.mask), "width": viewport.width}
        )
        found.pop("body_class")
        robots = found.pop("robots")
        sample.robots = ", ".join(part for part in (sample.robots, robots) if part)
        found["canonical"] = stable_url(found["canonical"], site) if found["canonical"] else ""
        found["broken_images"] = [stable_url(item, site) for item in found["broken_images"]]
        for name, value in (
            Sample.model_validate({"viewport": viewport.name, **found}).model_dump(include=set(found)).items()
        ):
            setattr(sample, name, value)


class _Watcher:
    """Collect errors and failed requests while a page loads."""

    def __init__(self, config: Config, sample: Sample) -> None:
        self._config = config
        self._sample = sample
        self._js: list[str] = []
        self._console: list[str] = []
        self._failed: list[str] = []
        self._external: list[str] = []
        self.loading: set[Request] = set()

    def attach(self, page: Page) -> None:
        if block := self._config.network.block:
            page.route(lambda url: is_blocked(url, block), lambda route: route.abort("blockedbyclient"))
        page.on("request", lambda request: self.loading.add(request))
        page.on("requestfinished", lambda request: self.loading.discard(request))
        page.on("requestfailed", lambda request: self.loading.discard(request))
        page.on("pageerror", lambda error: self._js.append(stable_message(str(error))))
        page.on("console", self._on_console)
        page.on("requestfailed", lambda request: self._on_failure(request, request.failure or "failed"))
        page.on("response", self._on_response)

    def _on_console(self, message: ConsoleMessage) -> None:
        # Failed downloads are reported with their address below.
        if message.type == "error" and not message.text.startswith("Failed to load resource"):
            self._console.append(stable_message(message.text))

    def _on_response(self, response: Response) -> None:
        if response.status >= 400 and not response.request.is_navigation_request():
            self._on_failure(response.request, str(response.status))

    def _on_failure(self, request: Request, reason: str) -> None:
        # The browser itself cancels requests, for example when the page moves on.
        if "ERR_ABORTED" in reason or is_blocked(request.url, self._config.network.block):
            return
        site = self._config.site.url
        target = self._failed if same_origin(request.url, site) else self._external
        target.append(f"{stable_url(request.url, site)} ({reason})")

    def finish(self) -> None:
        sample = self._sample
        sample.js_errors = sorted(set(self._js))
        sample.console = sorted(set(self._console))
        sample.failed = sorted(set(self._failed))
        sample.failed_external = sorted(set(self._external))


def template_name(body_class: str) -> str:
    """Pages with the same name are drawn by the same template."""
    names = set(body_class.split())
    for prefix in ("page-template-", "single-", "post-type-archive-", "tax-"):
        # page-template-default and single-format-* say nothing about the template.
        special = sorted(
            n
            for n in names
            if n.startswith(prefix)
            and n != "page-template-default"
            and not n.startswith(("single-format-", "page-template-templates"))
            and not n.rsplit("-", 1)[-1].isdigit()
        )
        if special:
            return special[0]
    for name in ("home", "blog", "error404", "search", "author", "date", "category", "tag", "archive"):
        if name in names:
            return name
    for name in ("page", "single", "attachment"):
        if name in names:
            return name
    return "other"


@contextlib.contextmanager
def camera(config: Config, frozen_time: float) -> Iterator[Camera]:
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except PlaywrightError as error:
            if "Executable doesn't exist" in error.message:
                raise AftercheckError(
                    "the browser is not installed. Run `playwright install --only-shell chromium`."
                ) from None
            raise AftercheckError(f"the browser does not start: {error.message}") from None
        try:
            yield Camera(browser, config, frozen_time)
        finally:
            browser.close()


def basic_auth(config: Config) -> dict[str, str]:
    credentials = config.site.credentials()
    if credentials is None:
        return {}
    token = base64.b64encode(":".join(credentials).encode()).decode()
    return {"Authorization": f"Basic {token}"}


def page_url(config: Config, path: str) -> str:
    # A site in a subfolder keeps its folder: "/contact/" belongs to it, not to the domain.
    return urljoin(config.site.url + "/", path.lstrip("/")) if path != "/" else config.site.url + "/"

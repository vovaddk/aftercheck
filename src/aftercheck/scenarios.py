"""Do what a visitor does: open, fill, click, and look at the result."""

from __future__ import annotations

from urllib.parse import parse_qs, urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Request, Route, expect

from aftercheck.capture import Camera, is_blocked, page_url
from aftercheck.config import Config, Scenario, Step
from aftercheck.model import ScenarioResult
from aftercheck.text import one_line, same_origin, stable_url

# WooCommerce changes the basket on plain links.
# WordPress lets a plain GET stand for another method.
WRITING_PARAMS = {"add-to-cart", "remove_item", "undo_item", "empty-cart", "_method"}
READING = ("GET", "HEAD", "OPTIONS")
MAX_REDIRECTS = 10
WAIT_MS = 10_000


class _Guard:
    """Stops requests a scenario is not allowed to make, whatever its steps say."""

    def __init__(self, config: Config, writes: bool) -> None:
        self._config = config
        self._writes = writes
        self.stopped: list[str] = []

    def __call__(self, route: Route) -> None:
        request = route.request
        if is_blocked(request.url, self._config.network.block):
            route.abort("blockedbyclient")
            return
        page = request.is_navigation_request() and self._is_main_frame(request)
        reason = self._refusal(request.method, request.url, page) or (
            f"{request.method} standing for another method"
            if not self._writes and "x-http-method-override" in request.headers
            else ""
        )
        if not reason and not self._writes and (page or request.resource_type in ("fetch", "xhr")):
            reason = self._refused_redirect(route, page)
        if reason:
            self.stopped.append(reason)
            route.abort("blockedbyclient")
        else:
            route.continue_()

    @staticmethod
    def _is_main_frame(request: Request) -> bool:
        # A form may need a frame of another site, such as a captcha or a card field.
        try:
            return request.frame.parent_frame is None
        except PlaywrightError:
            return True  # the first page of a new window has no frame yet

    def _refusal(self, method: str, url: str, page: bool) -> str:
        site = self._config.site.url
        if page and not same_origin(url, site):
            return f"leaving the site for {stable_url(url)}"
        changes = method not in READING or bool(
            WRITING_PARAMS & parse_qs(urlsplit(url).query, keep_blank_values=True).keys()
        )
        return f"{method} {stable_url(url, site)}" if changes and not self._writes else ""

    def _refused_redirect(self, route: Route, page: bool) -> str:
        """Walk along the redirects first: the browser follows them without asking us."""
        url = route.request.url
        for _ in range(MAX_REDIRECTS):
            try:
                answer = route.fetch(url=url, max_redirects=0)
            except PlaywrightError:
                return ""  # the browser will meet the same error and report it better
            location = answer.headers.get("location", "")
            if not 300 <= answer.status < 400 or not location:
                return ""
            url = urljoin(url, location)
            if reason := self._refusal("GET", url, page):
                return reason
            if not same_origin(url, self._config.site.url):
                return ""
        return "too many redirects"


def run_all(config: Config, camera: Camera) -> list[ScenarioResult]:
    return [run(config, camera, scenario) for scenario in config.scenario]


def run(config: Config, camera: Camera, scenario: Scenario) -> ScenarioResult:
    if scenario.writes and not config.safety.allow_writes:
        return ScenarioResult(
            name=scenario.name,
            status="skipped",
            message="it changes the site and safety.allow_writes is false",
        )
    result = _attempt(config, camera, scenario)
    if result.status == "failed" and not scenario.writes:
        # Reading twice is harmless. Sending a form twice is not, so those get one attempt.
        result = _attempt(config, camera, scenario)
    return result


def _attempt(config: Config, camera: Camera, scenario: Scenario) -> ScenarioResult:
    viewport = next((v for v in config.viewport if v.name == scenario.viewport), config.viewport[0])
    guard = _Guard(config, scenario.writes)
    with camera.context(viewport, frozen=False) as context:
        context.route("**/*", guard)
        page = context.new_page()
        for number, step in enumerate(scenario.steps, 1):
            try:
                _do(config, page, step)
            except (PlaywrightError, AssertionError) as error:
                reason = _reason(step, str(error))
                if guard.stopped:
                    reason += f" (not allowed: {', '.join(dict.fromkeys(guard.stopped))})"
                message = f"step {number}, {step.describe()}: {reason}"
                return ScenarioResult(name=scenario.name, status="failed", message=one_line(message, 500))
    return ScenarioResult(name=scenario.name, status="passed")


def _reason(step: Step, error: str) -> str:
    if step.action in ("see", "see_element"):
        return "did not appear"
    if step.action == "not_see":
        return "is still there"
    if "Timeout" in error:
        return "nothing to act on was found"
    return error.split("\n", maxsplit=1)[0]


def _do(config: Config, page: Page, step: Step) -> None:
    target = step.target
    match step.action:
        case "open":
            response = page.goto(page_url(config, target))
            if response is not None and response.status >= 400:
                raise AssertionError(f"the page answers {response.status}")
        case "fill":
            page.locator(target).first.fill(step.text(), timeout=WAIT_MS)
        case "select":
            page.locator(target).first.select_option(step.text(), timeout=WAIT_MS)
        case "click":
            page.locator(target).first.click(timeout=WAIT_MS)
        case "check":
            page.locator(target).first.check(timeout=WAIT_MS)
        case "press":
            page.keyboard.press(target)
        case "see":
            expect(page.get_by_text(target).filter(visible=True).first).to_be_visible(timeout=WAIT_MS)
        case "not_see":
            expect(page.get_by_text(target).filter(visible=True)).to_have_count(0, timeout=WAIT_MS)
        case "see_element":
            expect(page.locator(target).first).to_be_visible(timeout=WAIT_MS)
        case "at":
            page.wait_for_url(
                lambda url: urlsplit(url).path == urlsplit(page_url(config, target)).path, timeout=WAIT_MS
            )

from __future__ import annotations

import json
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from aftercheck.compare import Comparison
from aftercheck.model import Sample, ScenarioResult
from aftercheck.report import Report, Step
from aftercheck.rules import Verdict
from tests.conftest import Shots

EVIL = "</script><script>window.owned=1</script><img src=x onerror=window.owned=1>\"'>\x1b[31m"


def paint(colour: str) -> Callable[[Image.Image], None]:
    return lambda image: ImageDraw.Draw(image).rectangle((20, 40, 120, 90), fill=colour)


@pytest.fixture
def report(shots: Shots) -> Report:
    """Everything a hostile site can choose holds markup."""

    def samples(folder: str, colour: str, *headings: str) -> list[Sample]:
        return [
            Sample(
                viewport="desktop",
                image=shots.picture(folder, paint(colour)),
                headings=list(headings),
                title=EVIL + folder,
                js_errors=[EVIL] if folder == "after" else [],
            )
            for _ in range(2)
        ]

    before = shots.snapshot(
        "before",
        samples("before", "teal", f"h1 {EVIL}"),
        scenarios=[ScenarioResult(name=EVIL, status="passed")],
    )
    after = shots.snapshot(
        "after",
        samples("after", "crimson"),
        scenarios=[ScenarioResult(name=EVIL, status="failed", message=EVIL)],
        caveats=[EVIL],
    )
    result = Comparison(shots.config, shots.root / "before", before, shots.root / "after", after).run()
    made = Report("https://example.com", [Step(EVIL, result), Step("second", None, EVIL, Verdict.LOOK)])
    made.undo, made.undo_by_hand, made.backups, made.not_started = [EVIL], [EVIL], EVIL, [EVIL]
    return made


class Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts = 0
        self.handlers: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.scripts += tag == "script"
        self.handlers += [name for name, _ in attrs if name.startswith("on")]
        self.links += [value or "" for name, value in attrs if name in ("src", "href")]


def test_text_from_the_site_stays_text(report: Report, tmp_path: Path) -> None:
    page = report.write(tmp_path)
    tags = Tags()
    tags.feed(page.read_text(encoding="utf-8"))
    assert tags.scripts == 1  # ours
    assert tags.handlers == []
    # One file, nothing is loaded from anywhere.
    assert all(link.startswith(("data:image/webp;base64,", "#")) for link in tags.links)


def test_the_terminal_gets_no_escape_codes(report: Report) -> None:
    assert "\x1b" not in report.summary()


def test_the_json_says_the_same(report: Report, tmp_path: Path) -> None:
    report.write(tmp_path)
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert (data["verdict"], data["exit_code"]) == ("rollback", 20)
    assert data["culprit"] == EVIL
    assert {finding["rule"] for finding in data["steps"][0]["findings"]} >= {"js-error", "visual", "scenario"}


@pytest.mark.browser
def test_the_report_works_with_the_keyboard_and_runs_nothing_else(report: Report, tmp_path: Path) -> None:
    address = report.write(tmp_path).as_uri()
    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 800})
        page.on("console", lambda message: problems.append(message.text))
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.goto(address)
        assert page.evaluate("window.owned") is None
        assert problems == []
        # A phone does not have to scroll sideways.
        assert page.evaluate("document.documentElement.scrollWidth") == 390

        slider = page.locator("input[type=range]").first
        before = page.locator("img.before").first
        for _ in range(60):
            page.keyboard.press("Tab")
            if slider.evaluate("(el) => el === document.activeElement"):
                break
        else:
            pytest.fail("the slider cannot be reached with Tab")
        middle = before.evaluate("(el) => getComputedStyle(el).clipPath")
        page.keyboard.press("End")
        assert before.evaluate("(el) => getComputedStyle(el).clipPath") != middle
        assert slider.get_attribute("aria-valuetext") == "100% before, 0% after"
        page.keyboard.press("ArrowLeft")
        assert slider.input_value() == "99"
        assert "before the update" in (slider.get_attribute("aria-label") or "")

        page.keyboard.press("Tab")
        page.keyboard.press("Space")
        assert not page.locator(".region").first.is_visible()
        browser.close()

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image, ImageDraw

from aftercheck.compare import Comparison, Result
from aftercheck.errors import AftercheckError
from aftercheck.model import Component, PageShot, Sample, ScenarioResult, WpState
from aftercheck.rules import RULES, Severity, Verdict
from tests.conftest import Shots, settings

FORM = json.dumps({"to": "/contact/", "method": "post", "fields": ["email", "name", "phone"]})
SMALLER_FORM = json.dumps({"to": "/contact/", "method": "post", "fields": ["email", "name"]})


def many(times: int = 3, **facts: Any) -> list[Sample]:
    return [Sample(viewport="desktop", **facts) for _ in range(times)]


def compare(
    shots: Shots, before: list[Sample], after: list[Sample], old: Any = None, new: Any = None
) -> Result:
    first = shots.snapshot("before", before, **(old or {}))
    second = shots.snapshot("after", after, **(new or {}))
    return Comparison(shots.config, shots.root / "before", first, shots.root / "after", second).run()


def rules(result: Result) -> list[str]:
    return [finding.rule for finding in result.findings]


def test_the_same_site_is_ok(shots: Shots) -> None:
    facts: dict[str, Any] = {
        "headings": ["h1 Hello"],
        "forms": [FORM],
        "title": "Hello",
        "menu": ["Home → /"],
    }
    result = compare(shots, many(**facts), many(**facts))
    assert result.verdict is Verdict.OK
    assert result.findings == []


@pytest.mark.parametrize(
    ("before", "after", "rule"),
    [
        ({}, {"status": 500}, "status"),
        ({}, {"error": "net::ERR_CONNECTION_REFUSED"}, "unreachable"),
        ({}, {"final_url": "/elsewhere/"}, "redirect"),
        ({}, {"php_errors": ["Fatal error: x"]}, "php-fatal"),
        ({}, {"php_errors": ["Warning: x"]}, "php-warning"),
        ({}, {"js_errors": ["x is undefined"]}, "js-error"),
        ({}, {"failed": ["/a.js (404)"]}, "request-failed"),
        ({}, {"broken_images": ["/a.png"]}, "image-broken"),
        ({"forms": [FORM]}, {}, "form-gone"),
        ({"forms": [FORM]}, {"forms": [SMALLER_FORM]}, "form-changed"),
        ({"buttons": ["Buy"]}, {}, "button-gone"),
        ({"buttons": ["Buy", "Buy"]}, {"buttons": ["Buy"]}, "button-gone"),
        ({"menu": ["A → /a", "B → /b"]}, {}, "menu-gone"),
        ({"menu": ["A → /a", "B → /b"]}, {"menu": ["A → /a"]}, "menu-item-gone"),
        ({"headings": ["h1 Hello"]}, {}, "heading-gone"),
        ({"lines": ["a" * 60, "b" * 40]}, {"lines": ["a" * 60]}, "text-lost"),
        ({"lines": ["a" * 60, "b" * 10]}, {}, "page-empty"),
        ({"robots": "index, follow"}, {"robots": "noindex"}, "noindex"),
        ({"robots": ""}, {"robots": "googlebot: none"}, "noindex"),
        ({"title": "A"}, {"title": "B"}, "title"),
        ({"description": "A"}, {}, "description"),
        ({"canonical": "/a"}, {"canonical": "/b"}, "canonical"),
        ({"structured": ["Product"]}, {}, "structured-data"),
        ({"structured": []}, {"structured": ["broken JSON"]}, "structured-data"),
        ({}, {"overflow": 120}, "overflow"),
        ({"server_ms": 200}, {"server_ms": 900}, "slow"),
    ],
)
def test_one_change_gives_one_finding(
    shots: Shots, before: dict[str, Any], after: dict[str, Any], rule: str
) -> None:
    result = compare(shots, many(**before), many(**after))
    assert rules(result) == [rule]
    assert result.findings[0].severity is RULES[rule][0]


@pytest.mark.parametrize(
    ("name", "values"),
    [
        ("headings", [["h2 A"], ["h2 B"], ["h2 A"]]),
        ("buttons", [["Slide 1"], [], ["Slide 1"]]),
        ("js_errors", [[], ["advert failed"], []]),
        ("title", ["(1) Chat", "Chat", "Chat"]),
        ("menu", [["A → /a"], ["B → /b"], ["C → /c"]]),
        ("lines", [["one long line of text"], ["another long line"], ["one long line of text"]]),
    ],
)
def test_what_changes_by_itself_is_left_out(shots: Shots, name: str, values: list[Any]) -> None:
    before = [Sample(viewport="desktop", **{name: value}) for value in values]
    after = [Sample(viewport="desktop", **{name: value}) for value in reversed(values[1:])]
    assert compare(shots, before, after).verdict is Verdict.OK


def test_a_fatal_error_on_some_loads_is_worth_a_look(shots: Shots) -> None:
    after = [*many(2), *many(1, php_errors=["Fatal error: x"])]
    result = compare(shots, many(), after)
    assert rules(result) == ["intermittent"]
    assert result.verdict is Verdict.LOOK


def test_what_is_missing_on_most_loads_is_worth_a_look(shots: Shots) -> None:
    fine: dict[str, Any] = {"forms": [FORM], "menu": ["A → /a", "B → /b"]}
    after = [*many(5, js_errors=["x is undefined"]), *many(1, **fine)]
    result = compare(shots, many(3, **fine), after)
    assert set(rules(result)) == {"intermittent"}
    assert len(result.findings) == 4


def test_a_page_that_failed_sometimes_and_now_always(shots: Shots) -> None:
    before = [*many(2), *many(1, status=500)]
    assert "status" in rules(compare(shots, before, many(status=500)))


@pytest.mark.parametrize("fault", [{"status": 401}, {"error": "net::ERR_CERT_AUTHORITY_INVALID"}])
def test_two_dead_sites_are_not_ok(shots: Shots, fault: dict[str, Any]) -> None:
    with pytest.raises(AftercheckError, match="no page of the site works"):
        compare(shots, many(**fault), many(**fault))


def test_a_cached_page_is_worth_a_look(shots: Shots) -> None:
    assert rules(compare(shots, many(), many(cache="x-cache"))) == ["cached"]
    assert rules(compare(shots, many(), [*many(2, cache="x-cache"), *many(1)])) == []


def test_a_missing_page_or_scenario_is_mentioned(shots: Shots) -> None:
    first = shots.snapshot("before", many(), scenarios=[ScenarioResult(name="Send", status="passed")])
    first.pages.append(PageShot(url="https://example.com/shop/", why="test", samples=many()))
    second = shots.snapshot("after", many())
    result = Comparison(shots.config, shots.root / "before", first, shots.root / "after", second).run()
    text = " ".join(result.caveats)
    assert "/shop/ is missing" in text
    assert "“Send” is missing" in text


def test_a_fatal_error_that_was_in_the_log_before_is_only_worth_a_look(shots: Shots) -> None:
    old: dict[str, Any] = {"log_errors": [], "log_known": ["Fatal error: old"]}
    result = compare(shots, many(), many(), old, {"log_errors": ["Fatal error: old"]})
    assert rules(result) == ["intermittent"]


def test_an_old_warning_that_comes_and_goes_is_no_news(shots: Shots) -> None:
    old: dict[str, Any] = {"log_errors": [], "log_known": ["Warning: old"]}
    assert rules(compare(shots, many(), many(), old, {"log_errors": ["Warning: old"]})) == []


@pytest.mark.parametrize("fault", [{"status": 503}, {"error": "timeout"}, {"php_errors": ["Warning: x"]}])
def test_one_bad_load_is_an_accident_after_the_second_look(shots: Shots, fault: dict[str, Any]) -> None:
    assert rules(compare(shots, many(3), [*many(2), *many(1, **fault)])) == ["intermittent"]
    result = compare(shots, many(3), [*many(8), *many(1, **fault)])
    assert rules(result) == []
    assert "1 of 9 loads" in " ".join(result.caveats)
    assert rules(compare(shots, many(3), [*many(7), *many(2, **fault)])) == ["intermittent"]


def test_one_error_page_does_not_hide_what_the_others_lost(shots: Shots) -> None:
    result = compare(shots, many(3, forms=[FORM]), [*many(5), *many(1, status=503)])
    assert set(rules(result)) == {"form-gone", "intermittent"}


def test_an_error_page_is_one_finding_and_not_twenty(shots: Shots) -> None:
    before = many(headings=["h1 A"], buttons=["Buy"], forms=[FORM], lines=["text"], title="A")
    assert rules(compare(shots, before, many(status=500))) == ["status"]


def test_what_was_broken_before_is_not_blamed_on_the_update(shots: Shots) -> None:
    facts: dict[str, Any] = {"js_errors": ["old mistake"], "php_errors": ["Warning: old"]}
    failed = {"scenarios": [ScenarioResult(name="Send", status="failed", message="step 1")]}
    log = {"log_errors": ["Warning: in the log"]}
    result = compare(shots, many(**facts), many(**facts), failed | log, failed | log)
    assert result.verdict is Verdict.OK
    assert len(result.already_broken) == 4


def test_debug_log_scenarios_versions_and_endpoints(shots: Shots) -> None:
    def plugin(status: str) -> WpState:
        return WpState(
            core="7.0", components=[Component(kind="plugin", slug="shop", status=status, version="1")]
        )

    old: dict[str, Any] = {
        "log_errors": [],
        "scenarios": [ScenarioResult(name="Send", status="passed")],
        "wp": plugin("active"),
        "endpoints": {"/wp-login.php": 200, "/wp-json/": 200},
    }
    new: dict[str, Any] = {
        "log_errors": ["Fatal error: x", "Deprecated: y"],
        "scenarios": [ScenarioResult(name="Send", status="failed", message="step 2")],
        "wp": plugin("inactive"),
        "endpoints": {"/wp-login.php": 500, "/wp-json/": 404},
        "robots_blocks_all": True,
    }
    result = compare(shots, many(), many(), old, new)
    assert set(rules(result)) == {
        "php-fatal", "php-notice", "scenario", "plugin-inactive", "login", "endpoint", "robots-txt",
    }  # fmt: skip


def test_severity_can_be_changed(shots: Shots) -> None:
    shots.config = settings(severity={"title": "rollback", "description": "ignore"})
    result = compare(shots, many(title="A", description="A"), many(title="B", description="B"))
    assert [(f.rule, f.severity) for f in result.findings] == [("title", Severity.ROLLBACK)]


def test_notes_alone_are_ok(shots: Shots) -> None:
    result = compare(shots, many(), many(console=["deprecated API"]))
    assert rules(result) == ["console-error"]
    assert result.verdict is Verdict.OK


def test_a_picture_finding_says_what_moved(shots: Shots) -> None:
    def square(x: int) -> Callable[[Image.Image], None]:
        return lambda image: ImageDraw.Draw(image).rectangle((x, 40, x + 40, 80), fill="black")

    before = [
        Sample(viewport="desktop", image=shots.picture("before", square(0)), boxes={"main": (0, 40, 40, 40)})
        for _ in range(3)
    ]
    after = [
        Sample(viewport="desktop", image=shots.picture("after", square(80)), boxes={"main": (80, 40, 40, 40)})
        for _ in range(3)
    ]
    result = compare(shots, before, after)
    assert rules(result) == ["visual"]
    assert "<main> moved sideways from 0 to 80 px" in result.findings[0].details[0]


def test_slower_but_not_by_much_is_fine(shots: Shots) -> None:
    assert compare(shots, many(server_ms=100), many(server_ms=300)).verdict is Verdict.OK


def test_slow_on_some_loads_is_noise(shots: Shots) -> None:
    after = [*many(2, server_ms=2000), *many(1, server_ms=90)]
    assert compare(shots, many(server_ms=100), after).verdict is Verdict.OK


def test_snapshots_taken_in_different_ways_are_not_compared(shots: Shots) -> None:
    first = shots.snapshot("before", many())
    second = shots.snapshot("after", many())
    second.settings = "other"
    with pytest.raises(AftercheckError, match="changed since the first snapshot"):
        Comparison(shots.config, shots.root, first, shots.root, second)


def test_nothing_to_compare_is_an_error_and_not_ok(shots: Shots) -> None:
    with pytest.raises(AftercheckError, match="nothing to compare"):
        compare(shots, many(), [])

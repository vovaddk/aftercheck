"""Real Chromium against a tiny local server."""

from __future__ import annotations

import gzip
import itertools
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from aftercheck import images, scenarios
from aftercheck.capture import Camera, camera
from aftercheck.config import Config
from aftercheck.discover import choose_pages, parse_sitemap
from aftercheck.model import Sample, Snapshot, load_snapshot
from aftercheck.runs import checked
from aftercheck.snapshot import Photographer
from tests.conftest import Reply, Web, settings

pytestmark = pytest.mark.browser
FROZEN = 1_767_225_600.0


@pytest.fixture
def cam(web: Web) -> Iterator[Camera]:
    with camera(settings(web.url), FROZEN) as opened:
        yield opened


def shoot(cam: Camera, web: Web, path: str, file: Path) -> Sample:
    return cam.shoot(web.url + path, settings(web.url).viewport[0], file)


def with_camera(config: Config, web: Web, path: str, file: Path) -> Sample:
    with camera(config, FROZEN) as cam:
        return cam.shoot(web.url + path, config.viewport[0], file)


def test_time_random_order_and_sliders_stand_still(cam: Camera, web: Web, tmp_path: Path) -> None:
    web.pages["/"] = """<h1 id=t></h1><p id=r></p><p id=s>0</p><div id=box></div>
    <style>#box { width: 40px; height: 40px; background: teal; animation: go 1s infinite alternate }
    @keyframes go { to { transform: translateX(300px) } }</style>
    <script>t.textContent = new Date().toISOString(); r.textContent = Math.random();
    setInterval(() => { s.textContent = +s.textContent + 1 }, 70);
    (function draw() { document.title = Math.round(performance.now()); requestAnimationFrame(draw) })()
    </script>"""
    samples = []
    for number in range(3):
        samples.append(shoot(cam, web, "/", tmp_path / f"{number}.png"))
        time.sleep(0.13 * number)
    assert not images.differ([tmp_path / sample.image for sample in samples])
    assert samples[0].headings == samples[1].headings == samples[2].headings
    assert "2026-01-01T00:00:0" in samples[0].headings[0]


@pytest.mark.parametrize(
    ("language", "texts"),
    [
        ("en-GB", ("Fresh at 10:18:59, on 31 December 2026", "Fresh at 9:21:00, on 1 January 2027")),
        ("en-US", ("Dec 31, 2026 at 9:59 a.m. 59 minutes ago", "Jan 1, 2027 at 10:00 p.m. 1 hour ago")),
        ("uk", ("31 грудня 2026, 5 хвилин тому", "1 січня 2027, 22 години тому")),
        ("de-DE", ("am 31. Dezember 2026, vor 1 Minute", "am 1. Januar 2027, vor 3 Tagen")),
        ("nonsense!", ("2026-12-31 or 31.12.2026", "2027-01-01 or 1.1.2027")),
    ],
)
def test_time_printed_by_the_server_is_not_a_change(
    cam: Camera, web: Web, tmp_path: Path, language: str, texts: tuple[str, str]
) -> None:
    page = "<html lang='{}'><meta charset=utf-8><h2>{}</h2><p>Bread for 12 people, call 555-01-23"
    samples = []
    for number, text in enumerate(texts):
        web.pages["/"] = page.format(language, text)
        samples.append(shoot(cam, web, "/", tmp_path / f"{number}.png"))
    assert samples[0].headings == samples[1].headings
    assert "Bread for 12 people, call 555-01-23" in samples[0].lines
    assert not images.differ([tmp_path / "0.png", tmp_path / "1.png"])


def test_what_is_read_from_a_page(cam: Camera, web: Web, tmp_path: Path) -> None:
    web.pages["/"] = """<html><head><title> My  page </title>
    <meta name=description content="About it"><meta name=robots content="NOINDEX, follow">
    <link rel=canonical href="/?utm=1&ver=3">
    <script type="application/ld+json">
    {"@graph": [{"@type": "Product"}, {"@type": ["Offer", "Thing"]}]}</script>
    <script type="application/ld+json">{"@type": </script></head>
    <body class="home page"><nav><a href="/a/">A</a></nav><h1>Hello</h1><h2 hidden>secret</h2>
    <form action="/send" method=post><input name=email><input name=_wpnonce value=1 type=hidden></form>
    <button>Buy <b>now</b></button><p>Some text</p></body></html>"""
    sample = shoot(cam, web, "/", tmp_path / "a.png")
    assert sample.error == ""
    assert (sample.title, sample.description) == ("My page", "About it")
    assert "noindex" in sample.robots
    assert sample.headings == ["h1 Hello"]
    assert sample.menu == ["A → /a/"]
    assert "Buy now" in sample.buttons
    assert "email" in sample.forms[0]
    assert "_wpnonce" not in sample.forms[0]
    assert sorted(sample.structured) == ["Offer+Thing", "Product", "broken JSON"]


def test_errors_and_failed_requests_are_collected(cam: Camera, web: Web, tmp_path: Path) -> None:
    web.pages["/"] = """<img src="/gone.png"><script src="/gone.js"></script>
    <script>console.error("bad thing"); setTimeout(() => { nothing.here() }, 200)</script>"""
    sample = shoot(cam, web, "/", tmp_path / "a.png")
    assert any("nothing is not defined" in error for error in sample.js_errors)
    assert sample.console == ["bad thing"]
    assert sample.failed == ["/gone.js (404)", "/gone.png (404)"]
    assert sample.broken_images == ["/gone.png"]


def test_redirects_status_and_server_time(cam: Camera, web: Web, tmp_path: Path) -> None:
    def slow() -> Reply:
        time.sleep(0.4)
        return 500, {}, "<h1>Oops</h1>"

    web.pages["/old/"] = lambda: (301, {"Location": "/new/"}, "")
    web.pages["/new/"] = slow
    sample = shoot(cam, web, "/old/", tmp_path / "a.png")
    assert (sample.status, sample.final_url) == (500, "/new/")
    assert sample.server_ms >= 390


def test_a_dead_site_is_an_error_in_the_sample(cam: Camera, tmp_path: Path) -> None:
    sample = shoot(cam, Web("http://127.0.0.1:9"), "/", tmp_path / "a.png")
    assert "ERR_" in sample.error


def test_lazy_images_and_images_shown_on_scroll_are_loaded(cam: Camera, web: Web, tmp_path: Path) -> None:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='50' height='50'><rect width='50' height='50'/></svg>"
    )
    web.pages["/i.svg"] = lambda: (200, {"Content-Type": "image/svg+xml"}, svg)
    web.pages["/"] = """<div style="height:5000px"></div>
    <img loading=lazy width=50 height=50 src="/i.svg?1">
    <img id=late width=50 height=50><script>
    new IntersectionObserver((all, o) => { if (all[0].isIntersecting) {
    late.src = "/i.svg?2"; o.disconnect() } }).observe(late)</script>"""
    shoot(cam, web, "/", tmp_path / "a.png")
    asked = [path for _, path in web.requests]
    assert "/i.svg?1" in asked
    assert "/i.svg?2" in asked


def test_masks_and_hidden_parts(web: Web, tmp_path: Path) -> None:
    counter = itertools.count()
    web.pages["/"] = lambda: (
        200,
        {},
        f"<div class=ad style='width:200px;height:90px'>advert {next(counter)}</div>"
        f"<div class=cookie><h2>Cookies {next(counter)}</h2></div><p>Text</p>",
    )
    config = settings(web.url, noise={"mask": [".ad"], "hide": [".cookie"]})
    samples = [with_camera(config, web, "/", tmp_path / f"{n}.png") for n in range(2)]
    assert not images.differ([tmp_path / sample.image for sample in samples])


def test_blocked_hosts_are_not_asked_and_not_reported(web: Web, tmp_path: Path) -> None:
    web.pages["/"] = "<script src='http://ads.invalid/a.js'></script><p>Text</p>"
    config = settings(web.url, network={"block": ["ads.invalid"]})
    sample = with_camera(config, web, "/", tmp_path / "a.png")
    assert sample.failed_external == []


# Whole checks


def noisy_page(extra: str = "") -> str:
    noise = next(noisy_page.counter)  # type: ignore[attr-defined]
    return (
        f"<title>Shop</title><h1>Shop</h1><p>Visitor number {noise * 7919 % 9973}</p>"
        f"<div style='width:200px;height:60px;background:hsl({noise * 67 % 360} 80% 50%)'></div>{extra}"
    )


noisy_page.counter = itertools.count(1)  # type: ignore[attr-defined]


def check(web: Web, config: Config, folder: Path, old: Snapshot, name: str) -> list[str]:
    photographer = Photographer(config, report=lambda _: None)
    result, _ = checked(
        config, photographer, old_folder=folder / "before", old=old, folder=folder / name, name=name
    )
    return [finding.rule for finding in result.findings]


def test_a_noisy_page_is_quiet_until_something_breaks(web: Web, tmp_path: Path) -> None:
    form = "<form action=/send method=post><input name=email><button>Send</button></form>"
    config = settings(
        web.url, pages={"paths": ["/"], "sitemap": False, "templates": False, "delay_seconds": 0}
    )
    web.pages["/"] = lambda: (200, {}, noisy_page(form))
    Photographer(config, report=lambda _: None).take(tmp_path / "before", "before")
    old = load_snapshot(tmp_path / "before")
    assert len(old.pages[0].samples) == config.noise.noisy_samples
    assert check(web, config, tmp_path, old, "same") == []
    web.pages["/"] = lambda: (200, {}, noisy_page())
    assert {"form-gone", "button-gone"} <= set(check(web, config, tmp_path, old, "broken"))


def test_a_snapshot_is_never_overwritten(web: Web, tmp_path: Path) -> None:
    config = settings(web.url, pages={"sitemap": False, "templates": False, "delay_seconds": 0})
    web.pages["/"] = "<h1>A</h1>"
    photographer = Photographer(config, report=lambda _: None)
    photographer.take(tmp_path / "a", "a")
    with pytest.raises(Exception, match="already holds a snapshot"):
        photographer.take(tmp_path / "a", "a")


# Choosing pages


def test_one_page_of_every_template_is_chosen(web: Web) -> None:
    def urls(*paths: str) -> str:
        return "".join(f"<url><loc>{web.url}{path}</loc></url>" for path in paths)

    web.pages |= {
        "/": '<body class="home page">',
        "/robots.txt": f"Sitemap: {web.url}/map.xml\n",
        "/map.xml": f"<sitemapindex><sitemap><loc>{web.url}/posts.xml</loc></sitemap>"
        f"<sitemap><loc>{web.url}/pages.xml</loc></sitemap></sitemapindex>",
        "/posts.xml": f"<urlset>{urls('/p1/', '/p2/')}<url><loc>https://evil.example/</loc></url></urlset>",
        "/pages.xml": f"<urlset>{urls('/about/', '/shop/')}</urlset>",
        "/p1/": '<body class="single single-post postid-1">',
        "/p2/": '<body class="single single-post postid-2">',
        "/about/": '<body class="page page-template-default">',
        "/shop/": '<body class="page page-template-shop">',
    }
    config = settings(web.url)
    with camera(config, FROZEN) as cam:
        found = choose_pages(config, cam, lambda: None)
    assert [url.removeprefix(web.url) for url, _ in found.pages] == [
        "/", "/p1/", "/about/", "/shop/", "/aftercheck-page-that-does-not-exist/",
    ]  # fmt: skip


def test_a_sitemap_cannot_expand_entities() -> None:
    bomb = b'<!DOCTYPE a [<!ENTITY x "xxxx"><!ENTITY y "&x;&x;">]><urlset><url><loc>&y;</loc></url></urlset>'
    assert parse_sitemap(bomb) == ("", [])
    assert parse_sitemap(b"<html>not a sitemap") == ("", [])
    packed = gzip.compress(b"<urlset><url><loc>https://x.com/</loc></url></urlset>")
    assert parse_sitemap(packed) == ("urlset", ["https://x.com/"])
    assert parse_sitemap(packed[:20] + b"damaged") == ("", [])
    assert parse_sitemap(gzip.compress(b" " * 50_000_000)) == ("", [])


# Scenarios

SHOP = """<form action="/send" method=post><input name=email><button>Send</button></form>
<a id=empty href="/?empty-cart">Empty</a><a id=rest href="/?_method=DELETE">Delete</a>
<a id=hop href="/hop">Hop</a><a id=hop-away href="/hop-away">Hop away</a>
<a id=basket href="/?add-to-cart=7">Add</a><a id=away href="http://other.invalid/">Away</a>
<button id=js onclick="fetch('/ajax', {method: 'POST'}).then(() => { out.textContent = 'Saved' })">Js</button>
<p id=out></p><p style="display:none">Hidden words</p>"""


def play(
    web: Web, steps: list[dict[str, str]], *, writes: bool = False, allow: bool = False
) -> tuple[str, str]:
    config = settings(
        web.url,
        scenario=[{"name": "Test", "writes": writes, "steps": steps}],
        safety={"allow_writes": allow},
    )
    with camera(config, FROZEN) as cam:
        result = scenarios.run_all(config, cam)[0]
    return result.status, result.message


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scenarios, "WAIT_MS", 1500)


def test_a_scenario_that_may_write_sends_the_form_once(web: Web) -> None:
    web.pages |= {"/": SHOP, "/send": "<h1>Thank you</h1>"}
    steps = [{"open": "/"}, {"fill": "[name=email]", "with": "a@b.c"}, {"click": "form button"}]
    result = play(web, [*steps, {"see": "Thank you"}, {"at": "/send"}], writes=True, allow=True)
    assert result == ("passed", "")
    assert web.requests.count(("POST", "/send")) == 1


def test_without_permission_a_writing_scenario_does_not_start(web: Web) -> None:
    web.pages["/"] = SHOP
    status, message = play(web, [{"open": "/"}, {"click": "form button"}], writes=True)
    assert status == "skipped"
    assert "allow_writes" in message
    assert web.requests == []


@pytest.mark.usefixtures("fast")
@pytest.mark.parametrize(
    ("selector", "stopped"),
    [
        ("form button", "POST /send"),
        ("#basket", "GET /?add-to-cart=7"),
        ("#js", "POST /ajax"),
        ("#away", "leaving the site"),
        ("#empty", "GET /?empty-cart"),
        ("#rest", "GET /?_method=DELETE"),
        ("#hop", "GET /?add-to-cart=9"),
        ("#hop-away", "leaving the site"),
    ],
)
def test_a_reading_scenario_cannot_write(web: Web, selector: str, stopped: str) -> None:
    web.pages |= {
        "/": SHOP,
        "/send": "Thank you",
        "/ajax": "ok",
        "/hop": lambda: (302, {"Location": "/hop-2"}, ""),
        "/hop-2": lambda: (302, {"Location": "/?add-to-cart=9"}, ""),
        "/hop-away": lambda: (302, {"Location": "http://other.invalid/"}, ""),
    }
    status, message = play(web, [{"open": "/"}, {"click": selector}, {"see": "Saved"}], allow=True)
    assert status == "failed"
    assert stopped in message
    assert {request for request in web.requests if request[0] == "POST" or "?" in request[1]} == set()


@pytest.mark.usefixtures("fast")
def test_a_frame_of_another_site_may_load(web: Web) -> None:
    frame = web.url.replace("127.0.0.1", "localhost") + "/captcha"
    web.pages |= {"/": f"<h1>Contact</h1><iframe src='{frame}'></iframe>", "/captcha": "<p>I am a person"}
    assert play(web, [{"open": "/"}, {"see": "Contact"}]) == ("passed", "")
    assert ("GET", "/captcha") in web.requests


def test_why_a_scenario_failed(web: Web) -> None:
    web.pages["/"] = SHOP
    assert "did not appear" in play(web, [{"open": "/"}, {"see": "Hidden words"}])[1]
    assert "nothing to act on" in play(web, [{"open": "/"}, {"click": "#none"}])[1]
    assert "answers 404" in play(web, [{"open": "/none/"}])[1]
    assert play(web, [{"open": "/"}, {"not_see": "Fatal"}, {"see_element": "form"}])[0] == "passed"

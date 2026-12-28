"""Everything together on a real WordPress with a real database and the real updater.

Run with `pytest -m wordpress`. On a computer without PHP or a database these tests are skipped.
In CI they fail instead: a check that silently does nothing is worse than none.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from aftercheck.cli import main
from aftercheck.runs import Workspace
from demo.releases import BASE_VERSION
from demo.site import OLD_WP_VERSION, WP_VERSION, DemoError, DemoSite, running_site

pytestmark = [pytest.mark.wordpress, pytest.mark.browser, pytest.mark.timeout(1200)]


class Shop:
    def __init__(self, site: DemoSite) -> None:
        self.site = site
        self.space = Workspace(site.root / ".aftercheck")

    def settings(self) -> Path:
        """Two pages on one screen size: the full settings are measured by demo/benchmark.py."""
        file = self.site.config('[[viewport]]\nname = "desktop"\nwidth = 1000\nheight = 800')
        text = file.read_text(encoding="utf-8")
        text = text.replace("delay_seconds = 0", "delay_seconds = 0\nsitemap = false\ntemplates = false")
        text = text.replace("[noise]", "[noise]\nsamples = 2\nnoisy_samples = 4")
        file.write_text(text, encoding="utf-8")
        return file

    def run(self, *arguments: str) -> int:
        return main(["-c", str(self.settings()), *arguments])

    def report(self) -> dict[str, Any]:
        folder, _ = self.space.run()
        report: dict[str, Any] = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        return report

    def version(self, kind: str) -> str:
        slug = {"plugin": "halfmoon-orders", "theme": "halfmoon"}[kind]
        return self.site.wp(kind, "get", slug, "--field=version", "--skip-plugins", "--skip-themes")

    def get(self, path: str) -> httpx.Response:
        return httpx.get(self.site.url + path, timeout=30)


def start(root: Path, wp_version: str) -> Iterator[Shop]:
    try:
        with running_site(root, wp_version) as site, pytest.MonkeyPatch.context() as patch:
            for name in ("PHP_INI_SCAN_DIR", "PATH", "WP_CLI_CACHE_DIR", "WP_CLI_DISABLE_AUTO_CHECK_UPDATE"):
                patch.setenv(name, site.env[name])
            yield Shop(site)
    except (DemoError, FileNotFoundError) as error:
        if os.environ.get("CI"):
            pytest.fail(f"there is no WordPress to test with: {error}")
        pytest.skip(str(error))


@pytest.fixture(scope="module")
def running(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Shop]:
    yield from start(tmp_path_factory.mktemp("site"), WP_VERSION)


@pytest.fixture
def shop(running: Shop) -> Iterator[Shop]:
    yield running
    running.site.offer({})
    for kind in ("plugin", "theme"):
        running.site.set_version(kind, BASE_VERSION)
    for flag in ("pause", "paused"):
        (running.site.root / "releases" / flag).unlink(missing_ok=True)
    shutil.rmtree(running.space.root, ignore_errors=True)


def test_the_broken_one_of_two_updates_is_found_and_undone(shop: Shop) -> None:
    shop.site.offer({"plugin": "1.0.1", "theme": "1.2.0"})
    assert shop.run("update", "--yes") == 20
    report = shop.report()
    assert [step["verdict"] for step in report["steps"]] == ["ok", "rollback"]
    assert report["culprit"] == "theme halfmoon 1.0.0 → 1.2.0"
    assert "menu-gone" in {finding["rule"] for finding in report["steps"][1]["findings"]}
    assert "<nav" in shop.get("/").text

    shop.site.wp("option", "update", "blogdescription", "Written after the update")
    assert shop.run("rollback", "--yes") == 0
    assert shop.site.wp("option", "get", "blogdescription") == "Written after the update"
    assert (shop.version("plugin"), shop.version("theme")) == ("1.0.1", "1.0.0")
    assert "/contact/" in shop.get("/").text.split("<nav", 1)[1].split("</nav>", 1)[0]


def test_a_site_that_shows_only_an_error_can_still_be_rolled_back(shop: Shop) -> None:
    shop.site.offer({"plugin": "1.1.0"})
    assert shop.run("update", "--yes") == 20
    assert shop.get("/").status_code == 500
    rules = {finding["rule"] for finding in shop.report()["steps"][0]["findings"]}
    assert {"status", "php-fatal", "login"} <= rules
    assert shop.run("rollback", "--yes") == 0
    assert shop.get("/").status_code == 200


def test_the_database_goes_back_when_asked(shop: Shop) -> None:
    shop.site.offer({"plugin": "1.2.0"})
    assert shop.run("update", "--yes") == 20
    shop.site.wp("option", "update", "blogname", "Changed after the update")
    assert shop.run("rollback", "--with-database", "--yes") == 0
    assert shop.site.wp("option", "get", "blogname") == "Halfmoon Bakery"


def test_an_update_killed_halfway_is_recovered(shop: Shop) -> None:
    releases = shop.site.root / "releases"
    shop.site.offer({"plugin": "1.0.1"})
    (releases / "pause").touch()
    process = subprocess.Popen(
        [sys.executable, "-m", "aftercheck", "-c", str(shop.settings()), "update", "--yes"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 600
        while not (releases / "paused").exists():
            assert process.poll() is None, "aftercheck ended before the update began"
            assert time.monotonic() < deadline
            time.sleep(0.2)
    finally:
        # Kill the update first, or it would go on by itself; aftercheck must not notice that.
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],  # noqa: S607
                check=False,
                capture_output=True,
            )
        else:
            process.send_signal(signal.SIGSTOP)
            subprocess.run(["pkill", "-KILL", "-P", str(process.pid)], check=False)  # noqa: S607
            process.kill()
        process.wait(60)
    (releases / "pause").unlink()
    lock = shop.space.root / "lock"
    lock.unlink(missing_ok=True)  # as the error message tells people to do

    plugin = shop.site.path / "wp-content" / "plugins" / "halfmoon-orders"
    assert not (plugin / "halfmoon-orders.php").exists()
    assert shop.run("update", "--yes") == 1
    assert shop.run("recover", "--yes") == 0
    assert shop.version("plugin") == "1.0.0"
    assert not (shop.site.path / ".maintenance").exists()
    page = shop.get("/contact/")
    assert page.status_code == 200
    assert "<form" in page.text


@pytest.fixture(scope="module")
def old_wordpress(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Shop]:
    yield from start(tmp_path_factory.mktemp("old"), OLD_WP_VERSION)


@pytest.mark.network
def test_wordpress_itself_goes_forward_and_back(old_wordpress: Shop) -> None:
    """Downloads two releases from wordpress.org, the way WP-CLI does it."""
    old_wordpress.site.offer({"core": WP_VERSION})
    code = old_wordpress.run("update", "--yes")
    report = old_wordpress.report()
    assert code in (0, 10), report  # a new WordPress may look a little different, and that is fine
    assert old_wordpress.site.wp("core", "version") == WP_VERSION
    assert old_wordpress.run("rollback", "--item", "core", "--yes") == 0
    assert old_wordpress.site.wp("core", "version") == OLD_WP_VERSION
    assert old_wordpress.get("/contact/").status_code == 200

"""Updating, recovering and rolling back.

WP-CLI and the browser have stand-ins here, because what matters is the order of the steps and what
is left on the disk. tests/test_wordpress.py does the same with the real ones.
"""

from __future__ import annotations

import contextlib
import json
import shlex
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from aftercheck import snapshot
from aftercheck.cli import main
from aftercheck.config import Viewport
from aftercheck.errors import AftercheckError
from aftercheck.hosts import LocalHost
from aftercheck.model import Sample
from aftercheck.runs import Journal, Workspace
from aftercheck.wpcli import WordPress
from tests.conftest import Reply, Web

FORM = "<form action=/send method=post><input name=email></form>"


class PlainCamera:
    """Sees a status code and whether there is a form."""

    version = "none"

    def __init__(self, *_: object) -> None:
        pass

    def shoot(self, url: str, viewport: Viewport, image: Path) -> Sample:
        try:
            answer = httpx.get(url)
        except httpx.HTTPError as error:
            return Sample(viewport=viewport.name, error=str(error))
        has_form = "<form" in answer.text
        Image.new("RGB", (64, 64), "white" if has_form else "silver").save(image)
        form = json.dumps({"to": "/send", "method": "post", "fields": ["email"]})
        return Sample(
            viewport=viewport.name,
            status=answer.status_code,
            final_url="/",
            forms=[form] if has_form else [],
            image=image.name,
        )


@pytest.fixture(autouse=True)
def no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.contextmanager
    def camera(*_: object) -> Iterator[PlainCamera]:
        yield PlainCamera()

    monkeypatch.setattr(snapshot, "camera", camera)


@dataclass
class Site:
    root: Path
    web: Web
    fake: dict[str, Any] = field(default_factory=lambda: {"offers": {}, "modes": {}})
    #: Versions that take the form off the page.
    broken: set[str] = field(default_factory=set)
    #: For so many seconds after an update PHP goes on with the old code.
    code_cache: float = 0
    compiled: dict[str, str] = field(default_factory=dict)

    @property
    def space(self) -> Workspace:
        return Workspace(self.root / ".aftercheck")

    def plugin(self, name: str) -> Path:
        return self.root / "www" / "wp-content" / "plugins" / name

    def version(self, name: str) -> str:
        file = self.plugin(name) / "version.txt"
        return file.read_text() if file.exists() else ""

    def running(self, name: str) -> str:
        """The version visitors get, which is not always the one on the disk."""
        changed = (self.plugin(name) / "version.txt").stat().st_mtime
        if name not in self.compiled or time.time() - changed > self.code_cache:
            self.compiled[name] = self.version(name)
        return self.compiled[name]

    def page(self) -> Reply:
        if (self.root / "www" / ".maintenance").exists():
            return 503, {}, "<h1>Briefly unavailable for scheduled maintenance.</h1>"
        fine = not {f"{n}-{self.running(n)}" for n in ("one", "two")} & self.broken
        return 200, {}, f"<title>Shop</title><h1>Shop</h1>{FORM if fine else ''}"

    def run(self, *arguments: str, extra: str = "", wait: float = 0) -> int:
        (self.root / "www" / "fake.json").write_text(json.dumps(self.fake))
        settings = f"""
            [site]
            url = "{self.web.url}"
            [pages]
            sitemap = false
            templates = false
            delay_seconds = 0
            [[viewport]]
            name = "desktop"
            width = 600
            height = 400
            [noise]
            samples = 2
            settle_ms = 40
            [wp]
            command = {json.dumps([sys.executable, "-I", "-S", str(Path(__file__).with_name("fake_wp.py"))])}
            path = {json.dumps(str(self.root / "www"))}
            code_cache_seconds = {wait}
            {extra}
        """
        (self.root / "aftercheck.toml").write_text(settings, encoding="utf-8")
        return main(["-c", str(self.root / "aftercheck.toml"), *arguments])

    def journal(self) -> Journal:
        return self.space.run()[1]


@pytest.fixture
def site(tmp_path: Path, web: Web) -> Site:
    made = Site(tmp_path, web)
    for name in ("one", "two", "three"):
        made.plugin(name).mkdir(parents=True)
        (made.plugin(name) / "version.txt").write_text("1.0")
        (made.plugin(name) / "old-file.php").write_text("old")
    web.pages["/"] = made.page
    (tmp_path / "www" / "wp-content" / "themes").mkdir()
    (tmp_path / "www" / "core.txt").write_text("7.0")
    (tmp_path / "www" / "tables.txt").write_text("wp_options,wp_posts")
    return made


Capture = pytest.CaptureFixture[str]


def test_without_yes_only_the_plan_is_shown(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0"}
    assert site.run("update") == 0
    assert "plugin:one" in capsys.readouterr().out
    assert site.version("one") == "1.0"
    assert not site.space.runs.exists()


def test_the_update_that_broke_the_site_is_named_and_the_rest_waits(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0", "two": "2.0", "three": "2.0"}
    site.broken = {"two-2.0"}
    assert site.run("update", "--yes") == 20
    out = capsys.readouterr().out
    assert "[ok] plugin one 1.0 → 2.0" in out.replace("->", "→")
    assert "[rollback] plugin two" in out
    assert "Not started: plugin three" not in out  # alphabetical order: one, three, two
    folder, journal = site.space.run()
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert report["culprit"] == "plugin two 1.0 → 2.0"
    # The command names the settings file, because this one is not where aftercheck looks by itself.
    settings = shlex.quote(str(site.root / "aftercheck.toml"))
    assert report["undo"] == [f"aftercheck -c {settings} rollback {journal.run} --item plugin:two --yes"]

    # And back.
    assert site.run("rollback") == 0
    assert site.version("two") == "2.0"
    assert site.run("rollback", "--yes") == 0
    assert (site.version("one"), site.version("two")) == ("2.0", "1.0")
    assert (site.plugin("two") / "old-file.php").read_text() == "old"
    assert site.run("rollback", "--yes") == 1  # it is back already
    assert not (site.root / "www" / "imported.sql").exists()


def test_a_broken_update_is_not_hidden_by_the_code_cache_of_php(site: Site) -> None:
    site.fake["offers"] = {"one": "2.0"}
    site.broken = {"one-2.0"}
    site.code_cache = 2
    assert site.run("update", "--yes", wait=2.2) == 20


def test_the_run_stops_at_the_culprit(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0", "two": "2.0"}
    site.broken = {"one-2.0"}
    assert site.run("update", "--yes") == 20
    assert "Not started: plugin two" in capsys.readouterr().out
    assert site.version("two") == "1.0"
    assert site.journal().state == "stopped"


def test_the_database_comes_back_only_when_asked(site: Site) -> None:
    site.fake["offers"] = {"one": "2.0"}
    site.broken = {"one-2.0"}
    assert site.run("update", "--yes") == 20
    assert site.run("rollback", "--with-database", "--yes") == 0
    assert (site.root / "www" / "imported.sql").read_text() == Path(site.journal().database).read_text()


def test_a_table_added_by_the_update_does_not_stop_the_way_back(site: Site) -> None:
    site.fake |= {"offers": {"one": "2.0"}, "modes": {"one": "table"}}
    assert site.run("update", "--yes") == 0
    assert site.run("rollback", "--with-database", "--yes") == 0
    assert site.version("one") == "1.0"


def test_the_old_database_takes_all_updates_back_with_it(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0", "two": "2.0"}
    site.broken = {"two-2.0"}
    assert site.run("update", "--yes") == 20
    assert site.run("rollback", "--with-database", "--item", "plugin:two", "--yes") == 1
    assert "cannot be used with --item" in capsys.readouterr().err
    assert site.run("rollback", "--with-database", "--yes") == 0
    assert (site.version("one"), site.version("two")) == ("1.0", "1.0")


def test_a_rollback_that_dies_goes_on_where_it_stopped(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0"}
    site.broken = {"one-2.0"}
    assert site.run("update", "--yes") == 20
    site.fake |= {"offers": {}, "import_fails": True}
    assert site.run("rollback", "--with-database", "--yes") == 1
    err = capsys.readouterr().err
    assert "gone away" in err
    first = site.journal().copies
    assert first[0] in err  # where the newer data is
    assert site.run("update") == 1
    assert "did not finish" in capsys.readouterr().err
    assert site.run("recover", "--yes") == 1
    site.fake["import_fails"] = False
    assert site.run("rollback", "--yes") == 0  # no need to repeat the options
    assert (site.root / "www" / "imported.sql").exists()
    # Orders may have come in since the first attempt, so there is one more copy and the old one stays.
    assert site.journal().copies[:1] == first
    assert len(set(site.journal().copies)) == 2
    assert all(Path(copy).stat().st_size for copy in site.journal().copies)
    assert site.space.unfinished() is None


def test_a_database_that_is_back_is_not_put_back_twice(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.fake["offers"] = {"one": "2.0"}
    assert site.run("update", "--yes") == 0

    def stopped(_: object) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(WordPress, "leave_maintenance", stopped)
        assert site.run("rollback", "--with-database", "--yes") == 1
    imported = site.root / "www" / "imported.sql"
    imported.unlink()
    assert site.run("rollback", "--yes") == 0
    assert not imported.exists()  # orders made in the meantime are still there


def test_a_rollback_that_cannot_work_can_be_given_up(site: Site, capsys: Capture) -> None:
    site.fake |= {"offers": {"one": "2.0"}, "import_fails": True}
    assert site.run("update", "--yes") == 0
    assert site.run("rollback", "--with-database", "--yes") == 1
    assert site.run("recover", "--give-up") == 0
    assert site.journal().copies[0] in capsys.readouterr().out
    assert site.space.unfinished() is None


def test_an_old_database_does_not_come_back_under_newer_updates(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0"}
    assert site.run("update", "--yes") == 0
    first = site.journal().run
    time.sleep(1.1)  # runs are named after the second they started in
    site.fake["offers"] = {"one": "2.0", "two": "2.0"}
    assert site.run("update", "--yes") == 0
    second = site.journal().run
    assert site.run("rollback", first, "--with-database", "--yes") == 1
    assert f"rollback {second} --with-database" in capsys.readouterr().err
    assert site.run("rollback", second, "--with-database", "--yes") == 0
    assert site.run("rollback", first, "--with-database", "--yes") == 0
    assert (site.version("one"), site.version("two")) == ("1.0", "1.0")


def test_a_locked_file_ends_with_advice_and_not_a_traceback(
    site: Site, capsys: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.fake["offers"] = {"one": "2.0"}
    site.broken = {"one-2.0"}
    assert site.run("update", "--yes") == 20

    def locked(*_: object) -> None:
        raise PermissionError("the file is used by another process")

    with monkeypatch.context() as patch:
        patch.setattr(LocalHost, "restore", locked)
        assert site.run("rollback", "--yes") == 1
    err = capsys.readouterr().err
    assert "used by another process" in err
    assert f"rollback {site.journal().run} --yes` goes on" in err
    assert site.run("rollback", "--yes") == 0
    assert site.version("one") == "1.0"


def test_a_dead_site_ends_the_run_with_a_report(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0", "two": "2.0"}
    site.web.pages["/"] = lambda: (500 if site.version("one") == "2.0" else 200, {}, FORM)
    assert site.run("update", "--yes", "--keep-going") == 20
    out = capsys.readouterr().out
    assert "[rollback] plugin one" in out
    assert "Not started: plugin two" in out
    assert site.space.unfinished() is None


def test_half_a_new_wordpress_is_looked_at_too(site: Site) -> None:
    site.fake |= {"offers": {"core": "7.1"}, "core_half": True}
    half = site.root / "www" / "half.txt"
    site.web.pages["/"] = lambda: (500 if half.exists() else 200, {}, FORM)
    assert site.run("update", "--yes") == 20
    assert "7.0 is still installed" in site.journal().items[0].message


def test_a_wordpress_that_does_not_start_can_be_taken_back(site: Site) -> None:
    site.fake |= {"offers": {"core": "7.1"}, "core_dead": True}
    assert site.run("update", "--yes") == 1  # it cannot even be asked for its plugins
    assert (site.root / "www" / "core.txt").read_text() == "7.1"
    assert site.run("recover", "--yes") == 0
    assert (site.root / "www" / "core.txt").read_text() == "7.0"


def test_a_parent_theme_goes_back_without_switching_the_site_to_it(site: Site) -> None:
    parent = site.root / "www" / "wp-content" / "themes" / "parent"
    parent.mkdir()
    (parent / "version.txt").write_text("1.0")
    site.fake |= {"offers": {"parent": "2.0"}, "status": {"parent": "parent"}}
    assert site.run("update", "--yes") == 0
    assert site.run("rollback", "--item", "theme:parent", "--yes") == 0
    assert (parent / "version.txt").read_text() == "1.0"
    assert "activate" not in (site.root / "www" / "calls.log").read_text()


def test_another_spelling_of_the_version_is_not_a_broken_update(site: Site) -> None:
    site.fake["offers"] = {"one": "2.0.0"}  # the plugin itself says "2"
    assert site.run("update", "--yes") == 0
    assert site.journal().items[0].new == "2"


def test_a_complaint_of_wp_cli_is_passed_on(site: Site, capsys: Capture) -> None:
    site.fake |= {"offers": {"one": "2.0"}, "modes": {"one": "complain"}}
    assert site.run("update", "--yes") == 10
    assert "could not copy one file" in capsys.readouterr().out


def test_a_plugin_that_cannot_be_saved_is_left_alone(
    site: Site, capsys: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(LocalHost, "is_link", lambda _, path: path.endswith("one"))
    site.fake["offers"] = {"one": "2.0", "two": "2.0"}
    assert site.run("update", "--yes") == 10
    assert "update it by hand" in capsys.readouterr().out
    assert (site.version("one"), site.version("two")) == ("1.0", "2.0")


def test_a_multisite_is_refused(site: Site, capsys: Capture) -> None:
    site.fake |= {"offers": {"one": "2.0"}, "about": {"multisite": True}}
    assert site.run("update", "--yes") == 1
    assert "multisite" in capsys.readouterr().err
    assert site.version("one") == "1.0"


def test_nothing_is_updated_when_no_page_works(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0"}
    site.web.pages["/"] = lambda: (401, {}, "<h1>Who are you?</h1>")
    assert site.run("update", "--yes") == 1
    assert "no page of the site works" in capsys.readouterr().err
    assert site.version("one") == "1.0"


def test_an_update_that_does_not_happen_is_not_called_ok(site: Site, capsys: Capture) -> None:
    site.fake |= {"offers": {"one": "2.0", "two": "2.0"}, "modes": {"one": "refuse"}}
    assert site.run("update", "--yes") == 10
    out = capsys.readouterr().out
    assert "could not download the package" in out
    assert "[look] plugin one" in out
    assert "[ok] plugin two" in out


def test_half_an_update_is_a_reason_to_roll_back(site: Site) -> None:
    site.fake |= {"offers": {"one": "2.0"}, "modes": {"one": "half"}}
    assert site.run("update", "--yes") == 20
    assert not (site.root / "www" / ".maintenance").exists()
    assert site.run("rollback", "--yes") == 0
    assert site.version("one") == "1.0"


def test_an_interrupted_update_is_recovered(site: Site, capsys: Capture) -> None:
    site.fake |= {"offers": {"one": "2.0"}, "modes": {"one": "hang"}}
    assert site.run("update", "--yes", extra="timeout_seconds = 5") == 1
    assert "aftercheck recover" in capsys.readouterr().err
    assert site.version("one") == ""  # the old files are gone, the new ones never came
    assert (site.root / "www" / ".maintenance").exists()

    assert site.run("update", "--yes") == 1  # not on top of a broken site
    assert "was interrupted" in capsys.readouterr().err
    assert site.run("rollback", "--yes") == 1
    assert site.run("recover") == 0
    assert site.version("one") == ""
    assert site.run("recover", "--yes") == 0
    assert site.version("one") == "1.0"
    assert (site.plugin("one") / "old-file.php").exists()
    assert not (site.root / "www" / ".maintenance").exists()
    assert site.run("recover") == 0
    assert "No run was interrupted" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ({"cut": True}, "is cut off"),
        ({"dumped": ["wp_options"]}, "has no table wp_posts"),
    ],
)
def test_no_update_without_a_complete_copy_of_the_database(
    site: Site, capsys: Capture, fault: dict[str, Any], message: str
) -> None:
    site.fake |= {"offers": {"one": "2.0"}, **fault}
    assert site.run("update", "--yes") == 1
    assert message in capsys.readouterr().err
    assert site.version("one") == "1.0"
    # Nothing was started, so there is nothing to recover from.
    assert site.space.unfinished() is None


def test_backups_never_go_into_the_website(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0"}
    inside = json.dumps(str(site.root / "www" / "backups"))
    assert site.run("update", "--yes", extra=f"backup_dir = {inside}") == 1
    assert "inside the website" in capsys.readouterr().err
    assert not (site.root / "www" / "backups").exists()


def test_a_wordpress_in_its_own_folder_does_not_hide_the_web_root(site: Site, capsys: Capture) -> None:
    # example.com is served from "www", WordPress is in "www/wp"; backups next to it can be downloaded.
    about = {"home": "http://x.test", "address": "http://x.test/wp", "root": str(site.root / "www" / "wp")}
    site.fake |= {"offers": {"one": "2.0"}, "about": about}
    inside = json.dumps(str(site.root / "www" / "backups"))
    assert site.run("update", "--yes", extra=f"backup_dir = {inside}") == 1
    assert "inside the website" in capsys.readouterr().err


def test_two_runs_at_once_are_refused(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0"}
    with site.space.lock():
        assert site.run("update", "--yes") == 1
    assert "another aftercheck" in capsys.readouterr().err
    assert not (site.root / ".aftercheck" / "lock").exists()


def test_only_some_updates(site: Site, capsys: Capture) -> None:
    site.fake["offers"] = {"one": "2.0", "two": "2.0"}
    assert site.run("update", "--only", "plugin:two", "--yes") == 0
    assert (site.version("one"), site.version("two")) == ("1.0", "2.0")
    assert site.run("update", "--only", "plugin:nine") == 1
    assert "plugin:nine" in capsys.readouterr().err


def test_a_check_by_hand(site: Site, capsys: Capture) -> None:
    assert site.run("snap") == 0
    (site.plugin("one") / "version.txt").write_text("2.0")
    site.broken = {"one-2.0"}
    assert site.run("check") == 20
    out = capsys.readouterr().out
    assert "ROLL IT BACK" in out
    # The same pictures give the same answer, without the site.
    site.web.pages.clear()
    assert site.run("compare", "before", "after") == 20


def test_commands_that_need_wp_cli_say_so(tmp_path: Path, capsys: Capture) -> None:
    file = tmp_path / "aftercheck.toml"
    assert main(["-c", str(file), "init", "https://example.com"]) == 0
    assert main(["-c", str(file), "init", "https://example.com"]) == 1
    assert main(["-c", str(file), "update"]) == 1
    err = capsys.readouterr().err
    assert "already exists" in err
    assert "needs [wp]" in err


def test_a_damaged_journal_is_named(tmp_path: Path) -> None:
    space = Workspace(tmp_path)
    folder = space.new_run()
    (folder / "journal.json").write_text("{")
    with pytest.raises(AftercheckError, match="is damaged"):
        space.run()


def test_snapshot_names_cannot_leave_the_folder(tmp_path: Path) -> None:
    refused: Callable[[str], object] = Workspace(tmp_path).snapshot
    for name in ("../x", "a/b", "C:\\x", "", ".hidden"):
        with pytest.raises(AftercheckError, match="not a good name"):
            refused(name)

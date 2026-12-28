from __future__ import annotations

from collections.abc import Sequence

import pytest

from aftercheck.capture import cache_state, is_blocked, template_name
from aftercheck.config import Wp
from aftercheck.errors import AftercheckError
from aftercheck.hosts import Done, LocalHost
from aftercheck.rules import RULES
from aftercheck.snapshot import blocks_everything
from aftercheck.wpcli import Update, WordPress, parse_rows, version_key


class Recorder(LocalHost):
    """Answers with prepared text and remembers what was asked."""

    def __init__(self, *answers: Done) -> None:
        self.answers = list(answers)
        self.asked: list[list[str]] = []

    def run(self, argv: Sequence[str], timeout: float) -> Done:
        self.asked.append(list(argv))
        return self.answers.pop(0)


def test_php_warnings_before_the_json_do_not_matter() -> None:
    assert parse_rows('Warning: [old] thing\n[{"name": "a"}]\n') == [{"name": "a"}]
    assert parse_rows("\n") == []
    with pytest.raises(AftercheckError, match="did not answer with JSON"):
        parse_rows("Error: no database")


def test_versions_are_numbers() -> None:
    assert max(["6.9", "6.10.1", "6.10"], key=version_key) == "6.10.1"


def test_what_is_updated_and_in_which_order() -> None:
    host = Recorder(
        Done(
            0,
            '[{"name":"a","status":"active","version":"1","update":"available","update_version":"2"},'
            '{"name":"b","status":"inactive","version":"1","update":"none","update_version":""}]',
            "",
        ),
        Done(
            0, '[{"name":"t","status":"parent","version":"1","update":"available","update_version":"3"}]', ""
        ),
        Done(0, '[{"version":"7.0.1"},{"version":"7.1"}]', ""),
        Done(0, "7.0\n", ""),
    )
    found = WordPress(Wp(path="/srv/www"), host).updates()
    assert found == [
        Update("plugin", "a", "1", "2", "active"),
        Update("theme", "t", "1", "3", "parent"),
        Update("core", "wordpress", "7.0", "7.1"),
    ]
    assert all(call[:2] == ["wp", "--path=/srv/www"] for call in host.asked)


def test_core_is_updated_to_the_announced_version_together_with_its_tables() -> None:
    host = Recorder(Done(0, "", ""), Done(0, "", ""))
    WordPress(Wp(), host).update(Update("core", "wordpress", "7.0", "7.1"))
    assert host.asked[0][-3:] == ["core", "update", "--version=7.1"]
    assert "update-db" in host.asked[1]


def test_a_rotated_log_is_read_from_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    host = Recorder(Done(0, "/x/debug.log\n", ""))
    monkeypatch.setattr(host, "size", lambda _: 5)
    monkeypatch.setattr(host, "read_from", lambda _, offset, limit: f"from {offset}".encode())
    assert WordPress(Wp(), host).log_since(900) == "from 0"


@pytest.mark.parametrize(
    ("classes", "name"),
    [
        ("home page-template-default page page-id-2", "home"),
        ("page-template page-template-landing page page-id-9", "page-template-landing"),
        ("single single-product postid-7", "single-product"),
        ("single single-post postid-7 single-format-standard", "single-post"),
        ("archive category category-news category-3", "category"),
        ("error404", "error404"),
        ("", "other"),
    ],
)
def test_templates(classes: str, name: str) -> None:
    assert template_name(classes) == name


def test_robots_txt() -> None:
    assert blocks_everything("User-agent: *\nDisallow: /\n")
    assert blocks_everything("user-agent: a\nUser-agent: *\nDisallow: / # all")
    assert not blocks_everything("User-agent: *\nDisallow: /wp-admin/\n")
    assert not blocks_everything("User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nDisallow:\n")


def test_caches_and_blocked_hosts() -> None:
    assert cache_state({"x-cache": "HIT from a"}) == "x-cache"
    assert cache_state({"age": "17"}) == "age"
    assert cache_state({"x-cache": "MISS", "age": "0"}) == ""
    assert is_blocked("https://www.ads.com/x", ["ads.com"])
    assert not is_blocked("https://notads.com/x", ["ads.com"])


def test_every_rule_is_explained() -> None:
    assert all(len(text) > 10 for _, text in RULES.values())

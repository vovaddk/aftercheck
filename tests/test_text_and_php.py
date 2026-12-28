from __future__ import annotations

import pytest

from aftercheck.phplog import in_log, in_page, level
from aftercheck.text import for_terminal, same_origin, stable_message, stable_url


def test_versions_and_nonces_do_not_make_an_address_different() -> None:
    assert stable_url("https://x.com/a.css?ver=1.2", "https://x.com") == "/a.css"
    assert stable_url("https://x.com/?p=7&_wpnonce=abc", "https://x.com") == "/?p=7"
    assert stable_url("https://cdn.com/a.js?v=2", "https://x.com") == "https://cdn.com/a.js"


def test_origin_knows_default_ports() -> None:
    assert same_origin("https://X.com/a", "https://x.com:443/b")
    assert not same_origin("https://x.com", "http://x.com")
    assert not same_origin("https://x.com", "https://x.com.evil.com")


def test_nonsense_in_an_address_stops_nothing() -> None:
    for nonsense in ("http://[", "https://x.com:99999/", "http://x.com:port/"):
        assert isinstance(stable_url(nonsense, "https://x.com"), str)
        assert not same_origin(nonsense, "https://x.com")


def test_line_numbers_do_not_make_a_message_different() -> None:
    first = stable_message("TypeError: x is undefined at https://x.com/a.js?ver=1:10:22")
    assert first == stable_message("TypeError: x is undefined at https://x.com/a.js?ver=2:14:3")


def test_escape_codes_from_a_page_do_not_reach_the_terminal() -> None:
    assert "\x1b" not in for_terminal("title \x1b]0;owned\x07 \x1b[31mred")


PAGE = """<br />
<b>Warning</b>:  Undefined variable $a in <b>/srv/www/wp-content/plugins/shop/shop.php</b> on line <b>12</b><br />
"""


def test_an_error_on_a_page_is_found_without_the_server_path() -> None:
    assert in_page(PAGE) == ["Warning: Undefined variable $a in wp-content/plugins/shop/shop.php"]


def test_the_page_wordpress_shows_after_a_fatal_error_is_recognised() -> None:
    body = '<body id="error-page"><div class="wp-die-message"><p>There has been a critical error.</p></div>'
    assert in_page(body) == ["Fatal error: There has been a critical error."]


def test_an_article_about_errors_is_not_an_error() -> None:
    assert in_page("<p>Warning: this in no way replaces advice. Notice: we moved in 2020.</p>") == []


LOG = r"""[27-Dec-2026 08:20:32 UTC] PHP Fatal error:  Uncaught Error: Call to undefined function a() in C:\www\wp-content\plugins\shop\shop.php:57
Stack trace:
#0 C:\www\wp-settings.php(545): include_once()
#1 {main}
  thrown in C:\www\wp-content\plugins\shop\shop.php on line 57
[27-Dec-2026 08:20:33 UTC] PHP Warning:  Undefined variable $b in /srv/www/wp-content/themes/t/header.php on line 4
[27-Dec-2026 08:20:34 UTC] PHP Warning:  Undefined variable $b in /srv/www/wp-content/themes/t/header.php on line 9
[27-Dec-2026 08:20:35 UTC] WordPress database error Table 'x.y' doesn't exist for query SELECT 1 made by require('x.php')
[27-Dec-2026 08:20:36 UTC] PHP Deprecated:  old() is deprecated in phar:///opt/wp-cli.phar/vendor/wp-cli/a.php on line 1
[27-Dec-2026 08:20:37 UTC] something a developer wrote down
"""


def test_the_log_is_reduced_to_different_errors() -> None:
    assert in_log(LOG) == [
        "Database error: Table 'x.y' doesn't exist for query SELECT 1",
        "Fatal error: Uncaught Error: Call to undefined function a() in wp-content/plugins/shop/shop.php",
        "Warning: Undefined variable $b in wp-content/themes/t/header.php",
    ]


@pytest.mark.parametrize(
    ("error", "rule"),
    [
        ("Fatal error: x", "php-fatal"),
        ("Parse error: x", "php-fatal"),
        ("Warning: a fatal mistake", "php-warning"),
        ("Database error: x", "php-warning"),
        ("Deprecated: x", "php-notice"),
    ],
)
def test_levels(error: str, rule: str) -> None:
    assert level(error) == rule

"""Everything aftercheck can find, and how bad it is unless the settings say otherwise."""

from __future__ import annotations

from enum import StrEnum


class Severity(StrEnum):
    NOTE = "note"
    LOOK = "look"
    ROLLBACK = "rollback"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)


class Verdict(StrEnum):
    OK = "ok"
    LOOK = "look"
    ROLLBACK = "rollback"

    @property
    def exit_code(self) -> int:
        # 1 is an error in aftercheck itself and 2 a wrong command line, so neither can be mistaken
        # for a verdict in CI.
        return {"ok": 0, "look": 10, "rollback": 20}[self.value]


NOTE, LOOK, ROLLBACK = Severity.NOTE, Severity.LOOK, Severity.ROLLBACK

RULES: dict[str, tuple[Severity, str]] = {
    "unreachable": (ROLLBACK, "a page no longer answers"),
    "status": (ROLLBACK, "a page that worked now returns an error code"),
    "status-changed": (LOOK, "the status code changed in another way"),
    "redirect": (LOOK, "a page now leads to another address"),
    "login": (ROLLBACK, "the login page no longer works"),
    "endpoint": (LOOK, "the sitemap or the REST API no longer works"),
    "php-fatal": (ROLLBACK, "a new fatal PHP error on a page or in debug.log"),
    "php-warning": (LOOK, "a new PHP warning or database error"),
    "php-notice": (NOTE, "a new PHP notice or deprecation"),
    "js-error": (LOOK, "a new uncaught JavaScript error"),
    "console-error": (NOTE, "a new message in the browser console"),
    "request-failed": (LOOK, "a file of the site no longer loads"),
    "request-failed-external": (NOTE, "a file from another site no longer loads"),
    "image-broken": (LOOK, "an image no longer shows"),
    "form-gone": (ROLLBACK, "a form is no longer visible"),
    "form-changed": (LOOK, "a form lost or gained fields"),
    "button-gone": (LOOK, "a button is no longer visible"),
    "menu-gone": (ROLLBACK, "the whole menu is no longer visible"),
    "menu-item-gone": (LOOK, "a menu item is no longer visible"),
    "heading-gone": (LOOK, "a heading is no longer visible"),
    "text-lost": (LOOK, "30% or more of the text is gone"),
    "page-empty": (ROLLBACK, "70% or more of the text is gone"),
    "noindex": (ROLLBACK, "search engines are now told to drop the page"),
    "robots-txt": (ROLLBACK, "robots.txt now blocks the whole site"),
    "title": (LOOK, "the page title changed"),
    "description": (LOOK, "the meta description changed"),
    "canonical": (LOOK, "the canonical address changed"),
    "structured-data": (LOOK, "structured data disappeared or is broken"),
    "overflow": (LOOK, "the page is now wider than the screen"),
    "visual": (LOOK, "the page looks different"),
    "slow": (LOOK, "the server answers much slower"),
    "scenario": (ROLLBACK, "a scenario that worked now fails"),
    "plugin-inactive": (ROLLBACK, "a plugin or theme is no longer active"),
    "cached": (LOOK, "a page came from a cache, so the update may be hidden"),
    "intermittent": (LOOK, "a problem that shows up only on some loads"),
}

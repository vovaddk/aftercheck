"""Compare two snapshots and decide.

The rule is the same for everything that is counted: a heading, a button or an error has gone or
appeared only when the ranges of its counts before and after do not overlap. What comes and goes
by itself has overlapping ranges and is left out.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from aftercheck import images
from aftercheck.config import Config
from aftercheck.errors import AftercheckError
from aftercheck.images import VisualDiff
from aftercheck.model import PageShot, Sample, Snapshot, WpState
from aftercheck.phplog import level
from aftercheck.rules import RULES, Severity, Verdict
from aftercheck.text import one_line, stable_url

MIN_OVERFLOW = 4
# Something wrong on fewer loads than this happens to healthy sites too.
RARE = 1 / 6
TEXT_LOST = 0.3
TEXT_GONE = 0.7


@dataclass(frozen=True)
class Place:
    page: str
    viewport: str = ""


@dataclass
class Finding:
    rule: str
    severity: Severity
    title: str
    places: list[Place] = field(default_factory=list)
    details: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Picture:
    page: str
    viewport: str
    before: Path
    after: Path
    diff: VisualDiff


@dataclass
class Result:
    before: Snapshot
    after: Snapshot
    findings: list[Finding]
    pictures: list[Picture]
    already_broken: list[str]
    caveats: list[str]
    compared: int

    @property
    def verdict(self) -> Verdict:
        worst = max((f.severity.rank for f in self.findings), default=0)
        return [Verdict.OK, Verdict.LOOK, Verdict.ROLLBACK][worst]


def spread(samples: list[Sample], read: Callable[[Sample], Iterable[str]]) -> dict[str, tuple[int, int]]:
    """Smallest and largest count of every item over all loads."""
    counts = [Counter(read(sample)) for sample in samples]
    return {
        item: (min(c[item] for c in counts), max(c[item] for c in counts)) for item in set().union(*counts)
    }


def gone(old: dict[str, tuple[int, int]], new: dict[str, tuple[int, int]]) -> list[str]:
    return sorted(item for item, (least, _) in old.items() if new.get(item, (0, 0))[1] < least)


def on_most(samples: list[Sample], holds: Callable[[Sample], bool]) -> str:
    """Something that holds on four of five loads or more, but not on all of them."""
    times = sum(holds(sample) for sample in samples)
    return f"on {times} of {len(samples)} loads" if 0.8 * len(samples) <= times < len(samples) else ""


def constant(samples: list[Sample], read: Callable[[Sample], str]) -> str | None:
    """The value when every load agrees on it."""
    values = {read(sample) for sample in samples}
    return values.pop() if len(values) == 1 else None


class Comparison:
    def __init__(self, config: Config, before: Path, old: Snapshot, after: Path, new: Snapshot) -> None:
        if old.settings != new.settings:
            raise AftercheckError(
                "the site address, screen sizes or [noise] changed since the first snapshot; take a new one"
            )
        self._config = config
        self._folders = before, after
        self._old, self._new = old, new
        self._findings: dict[tuple[str, str], Finding] = {}
        self._pictures: list[Picture] = []
        self._already: dict[str, None] = {}
        self._caveats = dict.fromkeys([*old.caveats, *new.caveats])

    def run(self) -> Result:
        self._old.must_be_usable()
        compared = 0
        for old in self._old.pages:
            new = self._new.page(old.url)
            if new is None:
                self._caveats[f"{old.url} is missing from the second snapshot, so it was not compared"] = None
            elif old.trouble:
                self._caveats[
                    f"{old.url} did not work before either ({old.trouble}), so it was not judged"
                ] = None
            for viewport in self._config.viewport:
                first = old.on(viewport.name)
                second = new.on(viewport.name) if new else []
                if first and second:
                    compared += not old.trouble
                    self._page(Place(stable_url(old.url, self._old.site), viewport.name), old, first, second)
        if compared == 0:
            raise AftercheckError("the snapshots have no page in common, so there is nothing to compare")
        self._site()
        self._scenarios()
        self._log()
        self._versions()
        findings = sorted(self._findings.values(), key=lambda f: (-f.severity.rank, -len(f.places), f.rule))
        return Result(
            self._old, self._new, findings, self._pictures, list(self._already), list(self._caveats), compared
        )

    def _add(self, rule: str, title: str, place: Place | None = None, detail: str = "") -> None:
        severity = self._config.severity.get(rule, RULES[rule][0])
        if severity == "ignore":
            return
        finding = self._findings.setdefault((rule, title), Finding(rule, Severity(severity), title))
        if place and place not in finding.places:
            finding.places.append(place)
        if detail and detail not in finding.details and len(finding.details) < 12:
            finding.details.append(detail)

    def _sometimes(self, title: str, place: Place, times: int, loads: int) -> None:
        """One bad load is suspicious among the first few, and an accident after the second look."""
        detail = f"{times} of {loads} loads"
        if times / loads >= RARE:
            self._add("intermittent", title, place, detail)
        else:
            self._caveats[f"{place.page} on {place.viewport}: {title}, but only on {detail}"] = None

    # One page on one screen size

    def _page(self, place: Place, page: PageShot, old: list[Sample], new: list[Sample]) -> None:
        good_old = [sample for sample in old if not sample.error]
        good_new = [sample for sample in new if not sample.error]
        if not good_old:
            self._already[f"{place.page} did not load: {old[0].error}"] = None
            return
        if not good_new:
            self._add("unreachable", "The page does not load any more", place, new[0].error)
            return
        if len(good_new) < len(new) and len(good_old) == len(old):
            bad = len(new) - len(good_new)
            self._sometimes("The page does not load every time", place, bad, len(new))
        broken_before = min(sample.status for sample in good_old) >= 400 and not page.why.endswith("error404")
        if broken_before:
            self._already[f"{place.page} answers {good_old[0].status}"] = None
        if all(sample.cache for sample in good_new):
            self._add(
                "cached",
                "The page came from a cache, so the effect of the update may be hidden",
                place,
                f"says the header {good_new[0].cache}; clear the cache and check again",
            )
        self._address(place, good_old, good_new)
        self._php(place, good_old, good_new)
        if self._error_page(good_old, good_new):
            # Every heading and button is missing from an error page. Saying so adds nothing.
            self._picture(place, good_old, good_new)
            return
        self._scripts(place, good_old, good_new)
        self._content(place, good_old, good_new)
        self._head(place, good_old, good_new)
        self._speed(place, good_old, good_new)
        self._picture(place, good_old, good_new)

    @staticmethod
    def _error_page(old: list[Sample], new: list[Sample]) -> bool:
        return min(s.status for s in new) >= 400 and constant(old, lambda s: str(s.status)) != constant(
            new, lambda s: str(s.status)
        )

    def _address(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        was, now = constant(old, lambda s: str(s.status)), constant(new, lambda s: str(s.status))
        if was and now and was != now:
            rule = "status" if int(was) < 400 <= int(now) else "status-changed"
            self._add(rule, f"The page answers {now} instead of {was}", place)
        elif was and now is None and int(was) < 400:
            bad = [s.status for s in new if s.status >= 400]
            if bad:
                self._sometimes(f"The page sometimes answers {bad[0]}", place, len(bad), len(new))
        elif was is None and min(s.status for s in new) >= 400 and min(s.status for s in old) < 400:
            self._add(
                "status", f"The page always answers {new[0].status}, before it did so only sometimes", place
            )
        was, now = constant(old, lambda s: s.final_url), constant(new, lambda s: s.final_url)
        if was is not None and now is not None and was != now:
            self._add("redirect", f"The page now leads to {now}", place, f"before: {was}")

    def _php(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        before = spread(old, lambda s: s.php_errors)
        for error, (least, _) in spread(new, lambda s: s.php_errors).items():
            if error in before:
                continue
            if least == 0 and level(error) != "php-notice":
                self._sometimes(error, place, sum(error in s.php_errors for s in new), len(new))
            else:
                self._add(level(error), error, place)
        for error in before:
            self._already[error] = None

    def _scripts(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        readers: list[tuple[str, str, Callable[[Sample], list[str]]]] = [
            ("js-error", "JavaScript error: ", lambda s: s.js_errors),
            ("console-error", "Browser console: ", lambda s: s.console),
            ("request-failed", "Does not load: ", lambda s: s.failed),
            ("request-failed-external", "Does not load: ", lambda s: s.failed_external),
            ("image-broken", "Broken image: ", lambda s: s.broken_images),
        ]
        for rule, prefix, read in readers:
            before, after = spread(old, read), spread(new, read)
            for item in gone(after, before):
                self._add(rule, prefix + item, place)
            if rule in ("js-error", "request-failed"):
                for item in after.keys() - before.keys():
                    if often := on_most(new, lambda s, item=item, read=read: item in read(s)):  # type: ignore[misc]
                        self._add("intermittent", prefix + item, place, often)
            for item in before:
                if rule in ("js-error", "request-failed", "image-broken"):
                    self._already[prefix + item] = None

    def _content(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        menu_before, menu_after = spread(old, lambda s: s.menu), spread(new, lambda s: s.menu)
        lost_items = gone(menu_before, menu_after)
        if len(lost_items) > 1 and not any(menu_after.values()):
            self._add("menu-gone", "The menu is gone", place, ", ".join(lost_items))
        else:
            for item in lost_items:
                self._add("menu-item-gone", f"Menu item is gone: {item}", place)
        for item in menu_before.keys() - set(lost_items):
            if often := self._mostly_gone(item, menu_before[item][0], new, lambda s: s.menu):
                self._add("intermittent", f"Menu item is often gone: {item}", place, often)
        self._forms(place, old, new)
        for button in gone(spread(old, lambda s: s.buttons), spread(new, lambda s: s.buttons)):
            self._add("button-gone", f"Button is gone: {button}", place)
        for heading in gone(spread(old, lambda s: s.headings), spread(new, lambda s: s.headings)):
            tag, _, text = heading.partition(" ")
            self._add("heading-gone", f"Heading is gone: {text or '(empty)'}", place, f"was <{tag}>")

        lines = spread(old, lambda s: s.lines)
        steady = [line for line, (least, _) in lines.items() if least > 0]
        lost = [line for line in gone(lines, spread(new, lambda s: s.lines)) if line in steady]
        size = sum(len(line) for line in steady)
        share = sum(len(line) for line in lost) / size if size else 0
        if share >= TEXT_LOST:
            rule = "page-empty" if share >= TEXT_GONE else "text-lost"
            self._add(
                rule, "Much of the text is gone", place, f"{share:.0%}, for example: {one_line(lost[0], 120)}"
            )

        was, now = max(s.overflow for s in old), min(s.overflow for s in new)
        if now > was and now >= MIN_OVERFLOW:
            self._add("overflow", "The page is wider than the screen", place, f"by {now} px")

    @staticmethod
    def _mostly_gone(item: str, least: int, new: list[Sample], read: Callable[[Sample], list[str]]) -> str:
        return on_most(new, lambda s: read(s).count(item) < least) if least else ""

    def _forms(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        before, after = spread(old, lambda s: s.forms), spread(new, lambda s: s.forms)
        for item in before:
            if often := self._mostly_gone(item, before[item][0], new, lambda s: s.forms):
                self._add("intermittent", "A form is often gone", place, often)
        appeared = [json.loads(item) for item in gone(after, before)]
        for item in gone(before, after):
            form = json.loads(item)
            fields = set(form["fields"])
            relative = next(
                (f for f in appeared if f["to"] == form["to"] and (fields & set(f["fields"]) or not fields)),
                None,
            )
            if relative is None:
                shown = ", ".join(form["fields"]) or "no visible fields"
                self._add("form-gone", f"Form is gone: {shown}", place, f"sends to {form['to']}")
                continue
            appeared.remove(relative)
            now = set(relative["fields"])
            parts = [
                *(f"field {name} is gone" for name in sorted(fields - now)),
                *(f"field {name} is new" for name in sorted(now - fields)),
            ]
            if form["method"] != relative["method"]:
                parts.append(f"sent with {relative['method']} instead of {form['method']}")
            self._add("form-changed", f"Form changed: {', '.join(parts)}", place, f"sends to {form['to']}")

    def _head(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        if all(refuses(s.robots) for s in new) and not any(refuses(s.robots) for s in old):
            self._add("noindex", "Search engines are told not to index the page", place, new[0].robots)
        values: list[tuple[str, str, Callable[[Sample], str]]] = [
            ("title", "Page title", lambda s: s.title),
            ("description", "Meta description", lambda s: s.description),
            ("canonical", "Canonical address", lambda s: s.canonical),
        ]
        for rule, name, read in values:
            was, now = constant(old, read), constant(new, read)
            if was is None or now is None or was == now:
                continue
            what = "is gone" if not now else "is new" if not was else "changed"
            self._add(rule, f"{name} {what}", place, f"“{one_line(was, 120)}” → “{one_line(now, 120)}”")
        before, after = spread(old, lambda s: s.structured), spread(new, lambda s: s.structured)
        broken = "broken JSON"
        if gone(after, before).count(broken):
            self._add("structured-data", "Structured data is broken", place)
        for kind in gone(before, after):
            if kind != broken:
                self._add("structured-data", f"Structured data is gone: {kind}", place)

    def _speed(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        before, after = [s.server_ms for s in old], [s.server_ms for s in new]
        was, now = median(before), median(after)
        settings = self._config.network
        # First that it is real, then that it matters.
        if min(after) > max(before) and now >= was * settings.slow_ratio and now - was >= settings.slow_ms:
            self._add("slow", "The server answers slower", place, f"{was:.0f} ms → {now:.0f} ms")

    def _picture(self, place: Place, old: list[Sample], new: list[Sample]) -> None:
        before = tuple(self._folders[0] / s.image for s in old if s.image)
        after = tuple(self._folders[1] / s.image for s in new if s.image)
        if not before or not after:
            return
        diff = images.compare(before, after)
        first, second = images.closest(before, after) if diff.significant else (before[0], after[0])
        self._pictures.append(Picture(place.page, place.viewport, first, second, diff))
        if diff.unstable > 0.5:
            self._caveats[
                f"{place.page} on {place.viewport}: {diff.unstable:.0%} of the picture changes by itself, "
                "so changes there are hard to see; consider a mask"
            ] = None
        if diff.significant:
            detail = f"{place.page} on {place.viewport}: {diff.changed:.1%} of the picture"
            if diff.height_change:
                detail += (
                    f", {abs(diff.height_change)} px {'taller' if diff.height_change > 0 else 'shorter'}"
                )
            if moved := moved_parts(old, new):
                detail += f"; {', '.join(moved)}"
            self._add("visual", "The page looks different", place, detail)

    # The whole site

    def _site(self) -> None:
        for path, was in self._old.endpoints.items():
            now = self._new.endpoints.get(path, 0)
            if 0 < was < 400 and not 0 < now < 400:
                rule = "login" if path == "/wp-login.php" else "endpoint"
                self._add(rule, f"{path} answers {now or 'nothing'} instead of {was}")
        if self._new.robots_blocks_all and not self._old.robots_blocks_all:
            self._add("robots-txt", "robots.txt now keeps search engines out of the whole site")

    def _scenarios(self) -> None:
        after = {item.name: item for item in self._new.scenarios}
        for was in self._old.scenarios:
            now = after.get(was.name)
            if now is None:
                self._caveats[f"scenario “{was.name}” is missing from the second snapshot"] = None
            if was.status == "failed":
                self._already[f"Scenario “{was.name}” failed: {was.message}"] = None
            elif was.status == "passed" and now is not None and now.status == "failed":
                self._add("scenario", f"Scenario fails: {was.name}", detail=now.message)

    def _log(self) -> None:
        before = set(self._old.log_errors or [])
        for error in before:
            self._already[f"debug.log: {error}"] = None
        if self._old.log_errors is None:
            return
        for error in self._new.log_errors or []:
            if error in before:
                continue
            if error not in self._old.log_known:
                self._add(level(error), error, detail="written to debug.log")
            elif level(error) == "php-fatal":
                self._add("intermittent", error, detail="written to debug.log, where it was before, too")

    def _versions(self) -> None:
        if self._old.wp is None or self._new.wp is None:
            return
        after = {(c.kind, c.slug): c for c in self._new.wp.components}
        for was in self._old.wp.components:
            now = after.get((was.kind, was.slug))
            if was.status.startswith("active") and (now is None or not now.status.startswith("active")):
                state = now.status if now else "missing"
                self._add("plugin-inactive", f"The {was.kind} {was.slug} was active and is now {state}")


def refuses(robots: str) -> bool:
    return any(part.strip().rsplit(":", 1)[-1].strip() in ("noindex", "none") for part in robots.split(","))


def moved_parts(old: list[Sample], new: list[Sample]) -> list[str]:
    """Which landmarks moved or changed size by more than they do from load to load."""
    found = []
    for name in old[0].boxes:
        before = [s.boxes[name] for s in old if name in s.boxes]
        after = [s.boxes[name] for s in new if name in s.boxes]
        if not after:
            continue
        for index, what in enumerate(("moved sideways", "moved", "width", "height")):
            low, high = min(b[index] for b in before), max(b[index] for b in before)
            new_low, new_high = min(b[index] for b in after), max(b[index] for b in after)
            if new_low > high + images.BLOCK or new_high < low - images.BLOCK:
                was, now = round(median([low, high])), round(median([new_low, new_high]))
                verb = f"{what} from {was} to {now} px"
                found.append(f"<{name}> {verb}")
                break
    return found


def version_changes(old: WpState | None, new: WpState | None) -> list[str]:
    if old is None or new is None:
        return []
    changes = [f"WordPress {old.core} → {new.core}"] if old.core != new.core else []
    after = {(c.kind, c.slug): c for c in new.components}
    for was in old.components:
        now = after.get((was.kind, was.slug))
        if now is None or now.version != was.version:
            changes.append(f"{was.kind} {was.slug} {was.version} → {now.version if now else 'removed'}")
    return changes

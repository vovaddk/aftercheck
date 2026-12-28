"""Write the result for people (HTML, terminal) and for programs (JSON)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from dataclasses import asdict, dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

import jinja2
from markupsafe import Markup
from PIL import Image

from aftercheck import __version__
from aftercheck.compare import Finding, Picture, Result, version_changes
from aftercheck.model import write_atomic
from aftercheck.rules import Verdict
from aftercheck.text import for_terminal

MAX_PICTURES = 24
HEADLINES = {
    Verdict.OK: "Nothing broke",
    Verdict.LOOK: "Have a look",
    Verdict.ROLLBACK: "Roll it back",
}
SENTENCES = {
    Verdict.OK: "Nothing that worked before the update stopped working, as far as these checks can see.",
    Verdict.LOOK: "Something changed that may be intended. A person has to decide.",
    Verdict.ROLLBACK: "Something visitors or search engines depend on stopped working.",
}


@dataclass
class Step:
    """One comparison: after one update, or between two snapshots."""

    title: str
    result: Result | None = None
    failure: str = ""
    failure_verdict: Verdict = Verdict.LOOK

    @property
    def verdict(self) -> Verdict:
        if self.result is None or (self.failure and self.result.verdict is Verdict.OK):
            return self.failure_verdict
        return self.result.verdict

    def versions(self) -> list[str]:
        return version_changes(self.result.before.wp, self.result.after.wp) if self.result else []


@dataclass
class Report:
    site: str
    steps: list[Step]
    undo: list[str] = field(default_factory=list)  # commands, in order
    undo_by_hand: list[str] = field(default_factory=list)
    not_started: list[str] = field(default_factory=list)
    backups: str = ""  # folder with the copies made before the updates

    @property
    def verdict(self) -> Verdict:
        return max((step.verdict for step in self.steps), key=lambda v: v.exit_code)

    @property
    def culprit(self) -> Step | None:
        """The first update after which the site was bad."""
        return next((s for s in self.steps if s.verdict is Verdict.ROLLBACK), None)

    def caveats(self) -> list[str]:
        found: dict[str, None] = {}
        for step in self.steps:
            if step.result:
                found.update(dict.fromkeys(step.result.caveats))
        return list(found)

    def as_json(self) -> dict[str, Any]:
        return {
            "format": 1,
            "tool": __version__,
            "site": self.site,
            "verdict": self.verdict,
            "exit_code": self.verdict.exit_code,
            "culprit": self.culprit.title if self.culprit else None,
            "steps": [_step_json(step) for step in self.steps],
            "not_started": self.not_started,
            "undo": self.undo,
            "undo_by_hand": self.undo_by_hand,
            "backups": self.backups,
            "caveats": self.caveats(),
        }

    def write(self, folder: Path) -> Path:
        write_atomic(folder / "report.json", json.dumps(self.as_json(), indent=1, ensure_ascii=False))
        page = folder / "report.html"
        write_atomic(page, render(self))
        return page

    def summary(self) -> str:
        lines = [f"{HEADLINES[self.verdict].upper()}  {self.site}"]
        for step in self.steps:
            lines += ["", f"[{step.verdict}] {step.title}"]
            if step.failure:
                lines.append(f"  {step.failure}")
            for finding in step.result.findings if step.result else []:
                lines.append(f"  {finding.severity:<8}  {finding.title}{_where(finding)}")
                lines += [f"              {detail}" for detail in finding.details[:3]]
            if step.result and step.result.already_broken:
                lines.append(
                    f"  {len(step.result.already_broken)} problems were there before, see the report"
                )
        if self.not_started:
            lines += ["", "Not started: " + ", ".join(self.not_started)]
        if self.undo:
            lines += ["", "To undo:", *(f"  {command}" for command in self.undo)]
        if self.backups:
            lines += ["", f"Copies of the database and the old files: {self.backups}"]
        if caveats := self.caveats():
            lines += ["", "Not checked, or less certain:", *(f"  - {caveat}" for caveat in caveats)]
        return for_terminal("\n".join(lines))


def _where(finding: Finding) -> str:
    pages = list(dict.fromkeys(place.page for place in finding.places))
    if not pages:
        return ""
    return f"  ({pages[0]})" if len(pages) == 1 else f"  ({pages[0]} and {len(pages) - 1} more)"


def _step_json(step: Step) -> dict[str, Any]:
    result = step.result
    if result is None:
        return {"title": step.title, "verdict": step.verdict, "failure": step.failure, "findings": []}
    return {
        "title": step.title,
        "verdict": step.verdict,
        "failure": step.failure,
        "versions": step.versions(),
        "findings": [asdict(finding) for finding in result.findings],
        "pictures": [
            {
                "page": picture.page,
                "viewport": picture.viewport,
                "changed": round(picture.diff.changed, 5),
                "threshold": round(picture.diff.threshold, 5),
                "unstable": round(picture.diff.unstable, 5),
                "height_change": picture.diff.height_change,
                "regions": [asdict(region) for region in picture.diff.regions],
            }
            for picture in result.pictures
        ],
        "already_broken": result.already_broken,
        "scenarios": [scenario.model_dump() for scenario in result.after.scenarios],
        "compared": result.compared,
    }


def _picture_view(picture: Picture) -> dict[str, Any]:
    with Image.open(picture.before) as before, Image.open(picture.after) as after:
        width = max(before.width, after.width)
        height = max(before.height, after.height)
        sources = [_embed(image, width, height) for image in (before, after)]
    return {
        "page": picture.page,
        "viewport": picture.viewport,
        "before": sources[0],
        "after": sources[1],
        "width": width,
        "height": height,
        "diff": picture.diff,
        # In percent, so the marks follow the picture when it is scaled.
        "marks": [
            {
                "left": 100 * region.x / width,
                "top": 100 * region.y / height,
                "width": 100 * min(region.width, width - region.x) / width,
                "height": 100 * min(region.height, height - region.y) / height,
            }
            for region in picture.diff.regions
        ],
    }


def _embed(image: Image.Image, width: int, height: int) -> str:
    canvas = Image.new("RGB", (width, height), "#808080")
    canvas.paste(image.convert("RGB"), (0, 0))
    buffer = io.BytesIO()
    canvas.save(buffer, "WEBP", quality=82, method=4)
    return "data:image/webp;base64," + base64.b64encode(buffer.getvalue()).decode()


def _digest(text: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def render(report: Report) -> str:
    folder = files("aftercheck").joinpath("templates")
    style = folder.joinpath("report.css").read_text(encoding="utf-8").replace("\r\n", "\n")
    script = folder.joinpath("report.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    environment = jinja2.Environment(
        autoescape=True, undefined=jinja2.StrictUndefined, trim_blocks=True, lstrip_blocks=True
    )
    template = environment.from_string(folder.joinpath("report.html").read_text(encoding="utf-8"))
    views = []
    room = MAX_PICTURES
    for step in report.steps:
        changed = [p for p in step.result.pictures if p.diff.significant] if step.result else []
        views.append(
            {
                "step": step,
                "versions": [change for change in step.versions() if change != step.title],
                "pictures": [_picture_view(p) for p in changed[:room]],
                "left_out": max(0, len(changed) - room),
            }
        )
        room = max(0, room - len(changed))
    return template.render(
        report=report,
        headline=HEADLINES[report.verdict],
        sentence=SENTENCES[report.verdict],
        views=views,
        caveats=report.caveats(),
        # style and script are our own files, not text from a site.
        # Even if some text from the site were not escaped, the browser would not run it.
        policy="; ".join(
            (
                "default-src 'none'",
                "img-src data:",
                f"script-src '{_digest(script)}'",
                f"style-src '{_digest(style)}'",
                "style-src-attr 'unsafe-inline'",
                "base-uri 'none'",
                "form-action 'none'",
            )
        ),
        style=Markup(style),
        script=Markup(script),
        version=__version__,
    )

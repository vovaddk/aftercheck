"""Measure aftercheck against a site whose faults are known.

    python -m demo.benchmark faults OUT.json [--part 1/3]    every release in demo/releases.py
    python -m demo.benchmark quiet OUT.json --repeats 10     the same version again and again
    python -m demo.benchmark table OUT.json [OUT.json ...]   print the tables for the README

Parts run on their own site, so they can run one after another or side by side.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from aftercheck import config
from aftercheck.runs import checked
from aftercheck.snapshot import Photographer
from aftercheck.wpcli import WordPress
from demo.releases import BASE_VERSION, RELEASES, SLUGS
from demo.site import DemoSite, running_site


def quiet_report(message: str) -> None:
    if ":" not in message:
        print(message, file=sys.stderr, flush=True)


class Bench:
    def __init__(self, site: DemoSite) -> None:
        # WP-CLI runs as a child of this process and needs the PHP settings of the site.
        os.environ.update(site.env)
        self.site = site
        self.config = config.load(site.config())
        assert self.config.wp is not None  # noqa: S101
        self.photographer = Photographer(self.config, WordPress(self.config.wp), quiet_report)
        self.count = 0

    def folder(self) -> Path:
        self.count += 1
        return self.site.root / "snapshots" / f"{self.count:03d}"

    def faults(self, part: int, parts: int) -> list[dict[str, Any]]:
        before = self.folder()
        old = self.photographer.take(before, "before")
        rows = []
        for release in RELEASES[part - 1 :: parts]:
            started = time.monotonic()
            self.site.set_version(release.kind, release.version)
            result, _ = checked(
                self.config, self.photographer, old_folder=before, old=old, folder=self.folder(), name="after"
            )
            self.site.set_version(release.kind, BASE_VERSION)
            row = {
                "release": f"{SLUGS[release.kind]} {release.version}",
                "title": release.title,
                "expected": release.expected,
                "verdict": result.verdict.value,
                "found": [f"{f.rule}: {f.title}" for f in result.findings if f.severity != "note"],
                "seconds": round(time.monotonic() - started),
            }
            print(json.dumps(row), file=sys.stderr, flush=True)
            rows.append(row)
        return rows

    def quiet(self, repeats: int) -> list[dict[str, Any]]:
        before = self.folder()
        old = self.photographer.take(before, "before")
        rows = []
        for number in range(1, repeats + 1):
            started = time.monotonic()
            folder = self.folder()
            result, new = checked(
                self.config, self.photographer, old_folder=before, old=old, folder=folder, name="after"
            )
            rows.append(
                {
                    "repeat": number,
                    "verdict": result.verdict.value,
                    "found": [f"{f.rule}: {f.title} {f.details}" for f in result.findings],
                    "pages": len(new.pages),
                    "comparisons": result.compared,
                    "unstable": round(max(p.diff.unstable for p in result.pictures), 4),
                    "threshold": round(max(p.diff.threshold for p in result.pictures), 4),
                    "seconds": round(time.monotonic() - started),
                }
            )
            print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
            before, old = folder, new
        return rows


def table(files: list[Path]) -> None:
    faults: list[dict[str, Any]] = []
    quiet: list[dict[str, Any]] = []
    for file in files:
        data = json.loads(file.read_text(encoding="utf-8"))
        faults += data.get("faults", [])
        quiet += data.get("quiet", [])
    if faults:
        faults.sort(key=lambda row: row["release"])
        print("| Release | What is wrong with it | Should say | Says | First reason |")
        print("| --- | --- | --- | --- | --- |")
        for row in faults:
            first = row["found"][0].split(": ", 1)[1] if row["found"] else ""
            print(
                f"| {row['release']} | {row['title']} | {row['expected']} | {row['verdict']} | "
                f"{first.replace('|', '/')} |"
            )
        broken = [row for row in faults if row["expected"] != "ok"]
        caught = [row for row in broken if row["verdict"] != "ok"]
        exact = [row for row in faults if row["verdict"] == row["expected"]]
        print(f"\nfaults noticed: {len(caught)} of {len(broken)}")
        print(f"same verdict as expected: {len(exact)} of {len(faults)}")
    if quiet:
        wrong = [row for row in quiet if row["verdict"] != "ok"]
        print(f"\nfalse alarms: {len(wrong)} of {len(quiet)} checks of an unchanged site")
        print(f"page and screen size pairs compared: {sum(row['comparisons'] for row in quiet)}")
        for row in wrong:
            print(f"  {row['verdict']}: {row['found']}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="demo.benchmark")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("faults")
    command.add_argument("out", type=Path)
    command.add_argument("--part", default="1/1")
    command = commands.add_parser("quiet")
    command.add_argument("out", type=Path)
    command.add_argument("--repeats", type=int, default=10)
    command = commands.add_parser("table")
    command.add_argument("files", type=Path, nargs="+")
    options = parser.parse_args()
    if options.command == "table":
        table(options.files)
        return 0
    with (
        tempfile.TemporaryDirectory(prefix="aftercheck-", ignore_cleanup_errors=True) as folder,
        running_site(Path(folder)) as site,
    ):
        bench = Bench(site)
        if options.command == "faults":
            part, parts = (int(number) for number in options.part.split("/"))
            rows = bench.faults(part, parts)
        else:
            rows = bench.quiet(options.repeats)
    options.out.write_text(json.dumps({options.command: rows}, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The command line."""

from __future__ import annotations

import argparse
import contextlib
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from aftercheck import __version__, config
from aftercheck.capture import camera
from aftercheck.compare import Comparison
from aftercheck.discover import choose_pages
from aftercheck.errors import AftercheckError
from aftercheck.model import load_snapshot
from aftercheck.report import Report, Step
from aftercheck.rules import RULES, Verdict
from aftercheck.runs import HALF_DONE, Item, Journal, Rollback, Updater, Workspace, checked
from aftercheck.snapshot import Photographer, say
from aftercheck.text import for_terminal
from aftercheck.wpcli import WordPress

EPILOG = """\
exit codes:
  0   nothing broke
  10  something changed, have a look
  20  something broke, roll it back
  1   aftercheck could not do its job; this says nothing about the site
  2   wrong command line
"""


def parser() -> argparse.ArgumentParser:
    main_parser = argparse.ArgumentParser(
        prog="aftercheck",
        description="Did that WordPress update break the site, and should you roll it back?",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    main_parser.add_argument("--version", action="version", version=__version__)
    main_parser.add_argument("-c", "--config", type=Path, default=Path("aftercheck.toml"), metavar="FILE")
    commands = main_parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    command = commands.add_parser("init", help="write a settings file to start from")
    command.add_argument("url")
    commands.add_parser("pages", help="show which pages would be checked, and why")
    commands.add_parser("rules", help="list everything that can be found, and how bad it is")

    command = commands.add_parser("snap", help="take a snapshot before you update")
    command.add_argument("name", nargs="?", default="before")

    command = commands.add_parser("check", help="compare the site as it is now with a snapshot")
    command.add_argument("name", nargs="?", default="before", help="the snapshot to compare with")
    command.add_argument("--as", dest="new_name", default="after", help="name of the new snapshot")

    command = commands.add_parser("compare", help="compare two snapshots again, without visiting the site")
    command.add_argument("before")
    command.add_argument("after")

    command = commands.add_parser("update", help="update one thing at a time and check after each")
    command.add_argument(
        "--yes", action="store_true", help="really update; without it only the plan is shown"
    )
    command.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="ITEM",
        help="plugin:SLUG, theme:SLUG or core; repeat for more",
    )
    command.add_argument(
        "--keep-going", action="store_true", help="do not stop at the update that broke the site"
    )

    command = commands.add_parser("recover", help="clean up after an interrupted update")
    command.add_argument("--yes", action="store_true", help="really do it; without it only the plan is shown")
    command.add_argument(
        "--give-up",
        action="store_true",
        help="only forget the interrupted run, because you have repaired the site yourself",
    )

    command = commands.add_parser("rollback", help="put the old version back")
    command.add_argument("run", nargs="?", default="", help="which run; the newest one by default")
    command.add_argument("--item", action="append", default=[], metavar="ITEM", help="what to put back")
    command.add_argument(
        "--with-database",
        action="store_true",
        help="undo all updates of the run and restore the database from before them; "
        "everything written since then is lost",
    )
    command.add_argument("--yes", action="store_true", help="really do it; without it only the plan is shown")
    return main_parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A page title in another script must not stop the program on an old Windows console.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    options = parser().parse_args(argv)
    try:
        return _run(options)
    except (AftercheckError, OSError, PlaywrightError) as error:
        say(f"error: {error}")
    except KeyboardInterrupt:
        say("stopped")
    if options.command in ("update", "recover", "rollback") and options.yes:
        _hint(options)
    return 1


def _hint(options: argparse.Namespace) -> None:
    with contextlib.suppress(AftercheckError):
        stuck = Workspace(_workspace(options)).unfinished()
        if stuck and stuck.state == "undoing":
            say(f"The rollback is not finished. `aftercheck rollback {stuck.run} --yes` goes on with it.")
        elif stuck:
            say("The run stopped in the middle. `aftercheck recover` shows what is half-done.")


def _workspace(options: argparse.Namespace) -> Path:
    folder: Path = options.config.resolve().parent / ".aftercheck"
    return folder


def _run(options: argparse.Namespace) -> int:  # noqa: PLR0912
    if options.command == "init":
        return _init(options)
    if options.command == "rules":
        for rule, (severity, text) in RULES.items():
            print(f"{rule:<24} {severity:<9} {text}")
        return 0
    settings = config.load(options.config)
    space = Workspace(_workspace(options))
    wordpress = WordPress(settings.wp) if settings.wp else None
    photographer = Photographer(settings, wordpress)
    match options.command:
        case "pages":
            with camera(settings, 0) as cam:
                found = choose_pages(settings, cam, lambda: None)
            for url, why in found.pages:
                print(for_terminal(f"{url}  ({why})"))
            for caveat in found.caveats:
                say(f"note: {caveat}")
            return 0
        case "snap":
            folder = space.snapshot(options.name)
            photographer.take(folder, options.name)
            say(f"saved {folder}. Update the site, then run `aftercheck check {options.name}`.")
            return 0
        case "check":
            old = load_snapshot(space.snapshot(options.name))
            folder = space.snapshot(options.new_name)
            result, _ = checked(
                settings,
                photographer,
                old_folder=space.snapshot(options.name),
                old=old,
                folder=folder,
                name=options.new_name,
            )
            title = f"{options.name} → {options.new_name}"
            return _finish(Report(settings.site.url, [Step(title, result)]), folder)
        case "compare":
            before, after = space.snapshot(options.before), space.snapshot(options.after)
            result = Comparison(settings, before, load_snapshot(before), after, load_snapshot(after)).run()
            title = f"{options.before} → {options.after}"
            return _finish(Report(settings.site.url, [Step(title, result)]), after)
        case _ if wordpress is None:
            raise AftercheckError(f"`{options.command}` needs [wp] in {options.config}")
        case "update":
            return _update(options, settings, wordpress, space)
        case "recover":
            return _recover(options, settings, wordpress, space)
        case _:
            return _rollback(options, wordpress, space)


def _init(options: argparse.Namespace) -> int:
    try:
        site = config.Site(url=options.url)
    except ValueError:
        raise AftercheckError("the address must look like https://example.com") from None
    try:
        with options.config.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(config.TEMPLATE.replace("@URL@", site.url))
    except FileExistsError:
        raise AftercheckError(f"{options.config} already exists") from None
    say(f"wrote {options.config}. Try `aftercheck pages` next.")
    return 0


def _finish(report: Report, folder: Path) -> int:
    page = report.write(folder)
    print(report.summary())
    say(f"\nreport: {page}")
    return report.verdict.exit_code


def _config_option(options: argparse.Namespace) -> str:
    name = str(options.config)
    return "" if name == "aftercheck.toml" else f" -c {shlex.quote(name)}"


def _update(
    options: argparse.Namespace, settings: config.Config, wordpress: WordPress, space: Workspace
) -> int:
    # First of all: a half-replaced plugin is not even listed by WordPress, so all looks up to date.
    space.refuse_unfinished()
    updates = wordpress.updates()
    if options.only:
        known = {item.key: item for item in updates}
        if missing := [key for key in options.only if key not in known]:
            raise AftercheckError(f"no update is available for {', '.join(missing)}")
        updates = [item for item in updates if item.key in options.only]
    if not updates:
        print("Everything is up to date.")
        return 0
    print(for_terminal("\n".join(f"{item.key:<40} {item.old} → {item.new}" for item in updates)))
    if not options.yes:
        say("\nThis is only the plan. Add --yes to update one by one, with a copy of the database first.")
        return 0
    with space.lock():
        folder, journal, results = Updater(settings, wordpress, space).run(updates, options.keep_going)
    checked_items = [item for item in journal.items if item.state in ("checked", "failed")]
    waiting = iter(results)
    steps = [
        Step(item.update.describe(), next(waiting), item.message)
        if item.state == "checked"
        else Step(item.update.describe(), None, item.message, Verdict(item.verdict))
        for item in checked_items
    ]
    report = Report(settings.site.url, steps)
    report.not_started = [item.update.describe() for item in journal.items if item.state == "waiting"]
    if bad := [
        item for item in checked_items if item.verdict != Verdict.OK and (item.archive or item.kind == "core")
    ]:
        undo = Rollback(wordpress, journal, folder)
        chosen = [item for item in bad if item.verdict == Verdict.ROLLBACK] or bad
        command = f"aftercheck{_config_option(options)} rollback {journal.run}"
        report.undo = [f"{command} --item {shlex.quote(item.update.key)} --yes" for item in chosen]
        for item in reversed(chosen):
            report.undo_by_hand += undo.commands(item)
    report.backups = journal.database.replace("\\", "/").rsplit("/", 1)[0]
    return _finish(report, folder)


def _recover(
    options: argparse.Namespace, settings: config.Config, wordpress: WordPress, space: Workspace
) -> int:
    stuck = space.unfinished()
    if stuck is None:
        print("No run was interrupted.")
        return 0
    if stuck.state == "undoing" and not options.give_up:
        space.refuse_unfinished()
    folder, journal = space.run(stuck.run)
    if options.give_up:
        with space.lock():
            journal.state = "recovered"
            journal.save(folder)
        print(f"Run {journal.run} is closed. Nothing on the site was changed.")
        print(for_terminal("Copies of the database: " + ", ".join([journal.database, *journal.copies])))
        return 0
    half_done = [item for item in journal.items if item.state in HALF_DONE]
    print(f"Run {journal.run} was interrupted.")
    for item in half_done:
        words = {"updating": "being updated", "restoring": "being put back"}
        word = words.get(item.state, "updated but not checked")
        print(for_terminal(f"  {item.update.describe()} was {word}; it goes back to {item.old}"))
    if not options.yes:
        say("Make sure that no update is still running, then add --yes. The database is not changed.")
        return 0
    with space.lock():
        for line in Updater(settings, wordpress, space).recover(folder, journal):
            print(for_terminal(f"  {line}"))
    return 0


def _rollback(options: argparse.Namespace, wordpress: WordPress, space: Workspace) -> int:
    folder, journal = space.run(options.run)
    if (stuck := space.unfinished()) and stuck.run != journal.run:
        space.refuse_unfinished()
    if journal.state == "running":
        raise AftercheckError(f"run {journal.run} was interrupted, use `aftercheck recover`")
    with_database = options.with_database
    if journal.state == "undoing":
        print("This rollback was interrupted. It goes on where it stopped:")
        items, with_database = [journal.item(key) for key in journal.undo], journal.undo_database
    else:
        items = _to_undo(journal, options.item, with_database)
        if with_database and (later := space.changed_later(journal.run)):
            raise AftercheckError(
                f"run {later.run} updated something after this one, and its new versions do not fit the old "
                f"database. Undo it first: `aftercheck rollback {later.run} --with-database --yes`"
            )
        print("A fresh copy of the database is made first. Then:")
    undo = Rollback(wordpress, journal, folder)
    for item in reversed(items):
        print(for_terminal(f"  {item.update.key} goes back from {item.new} to {item.old}"))
    if with_database:
        print(f"  the database goes back to {journal.created}. Orders and comments made since then are lost.")
    if not options.yes:
        say("This is only the plan. Add --yes to do it.")
        return 0
    with space.lock():
        undo.run(items, with_database)
    print(for_terminal(f"Done. The database from before the rollback is in {', '.join(journal.copies)}"))
    say("Run `aftercheck check` or open the site to make sure it is well.")
    return 0


def _to_undo(journal: Journal, keys: list[str], with_database: bool) -> list[Item]:
    if with_database:
        if keys:
            raise AftercheckError(
                "the old database belongs to the old version of everything, "
                "so --with-database undoes all updates of the run and cannot be used with --item"
            )
        items = [item for item in journal.items if item.state in ("checked", "failed", "restored")]
        items = [item for item in items if item.archive or item.kind == "core"]
        if not items:
            raise AftercheckError("this run changed nothing")
        return items
    if keys:
        items = [journal.item(key) for key in dict.fromkeys(keys)]
        items.sort(key=journal.items.index)
    else:
        items = [item for item in journal.items if item.verdict == Verdict.ROLLBACK]
    if not items:
        raise AftercheckError("no update of this run got the verdict rollback; name one with --item")
    for item in items:
        if item.state not in ("checked", "failed") or (item.kind != "core" and not item.archive):
            raise AftercheckError(f"{item.update.key} was not updated in this run, or is already back")
    return items

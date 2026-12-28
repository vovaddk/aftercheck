"""Update one thing at a time, check the site after each, and remember every step.

The journal is written to disk before and after every step that changes the site. When the
computer, the connection or the update itself dies in the middle, the journal still says which
plugin was being replaced and where its old files are, and `recover` puts them back. A rollback
that dies is simply started again and goes on where it stopped.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from aftercheck.compare import Comparison, Result
from aftercheck.config import Config
from aftercheck.errors import AftercheckError, CommandFailed
from aftercheck.hosts import LocalHost
from aftercheck.model import Snapshot, Stored, write_atomic
from aftercheck.rules import Severity, Verdict
from aftercheck.snapshot import Photographer, say
from aftercheck.text import stable_url
from aftercheck.wpcli import DATABASE_TIMEOUT, SAFE, About, Update, WordPress

ItemState = Literal["waiting", "updating", "updated", "checked", "failed", "restoring", "restored"]
RunState = Literal["running", "finished", "stopped", "recovered", "undoing"]


# States in which an interrupted run leaves an item that has to go back.
HALF_DONE = ("updating", "updated", "restoring")


class Item(Stored):
    kind: Literal["plugin", "theme", "core"]
    slug: str
    old: str
    new: str
    status: str = "active"  # before the update
    state: ItemState = "waiting"
    archive: str = ""  # the old files, on the server
    folder: str = ""
    snapshot: str = ""  # folder of the snapshot taken after this update
    verdict: str = ""
    message: str = ""

    @property
    def update(self) -> Update:
        return Update(self.kind, self.slug, self.old, self.new, self.status)


class Journal(Stored):
    format: int = 1
    run: str
    created: str
    state: RunState = "running"
    about: About | None = None
    database: str = ""  # the verified copy of the database, on the server
    tables: list[str] = Field(default_factory=list)  # that this copy holds
    undo: list[str] = Field(default_factory=list)  # what a rollback is about to put back
    undo_database: bool = False
    import_state: Literal["", "started", "done"] = ""
    copies: list[str] = Field(default_factory=list)  # of the database, made before rollbacks
    items: list[Item]

    def save(self, folder: Path) -> None:
        write_atomic(folder / "journal.json", self.model_dump_json(indent=1))

    def item(self, key: str) -> Item:
        for item in self.items:
            if item.update.key == key:
                return item
        raise AftercheckError(f"{key} is not part of run {self.run}")

    def changed(self) -> list[Item]:
        """Updates that ran and were not undone."""
        items = [item for item in self.items if item.state in ("checked", "failed")]
        return [item for item in items if item.archive or item.kind == "core"]


class Workspace:
    """The .aftercheck folder: snapshots, runs and the lock."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs = root / "runs"

    def snapshot(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", name):
            raise AftercheckError(f"{name!r} is not a good name: use letters, digits, dots and dashes")
        return self.root / "snapshots" / name

    def new_run(self) -> Path:
        folder = self.runs / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        folder.mkdir(parents=True)
        return folder

    def run(self, name: str = "") -> tuple[Path, Journal]:
        """A run by name. Without one, the interrupted run or else the newest."""
        if not name and (stuck := self.unfinished()):
            name = stuck.run
        folders = sorted(p.parent for p in self.runs.glob("*/journal.json"))
        chosen = [f for f in folders if f.name == name] if name else folders[-1:]
        if not chosen:
            raise AftercheckError(f"there is no run {name}" if name else "there are no runs yet")
        folder = chosen[0]
        try:
            return folder, Journal.model_validate_json((folder / "journal.json").read_text(encoding="utf-8"))
        except ValidationError:
            raise AftercheckError(f"{folder / 'journal.json'} is damaged") from None

    def unfinished(self) -> Journal | None:
        for file in sorted(self.runs.glob("*/journal.json")):
            journal = self.run(file.parent.name)[1]
            if journal.state in ("running", "undoing"):
                return journal
        return None

    def changed_later(self, run: str) -> Journal | None:
        """The newest later run whose updates are still in place."""
        for file in sorted(self.runs.glob("*/journal.json"), reverse=True):
            if file.parent.name > run and self.run(file.parent.name)[1].changed():
                return self.run(file.parent.name)[1]
        return None

    def refuse_unfinished(self) -> None:
        stuck = self.unfinished()
        if stuck and stuck.state == "undoing":
            raise AftercheckError(
                f"the rollback of run {stuck.run} did not finish. "
                f"Go on with `aftercheck rollback {stuck.run} --yes`."
            )
        if stuck:
            raise AftercheckError(
                f"run {stuck.run} was interrupted. Run `aftercheck recover` before starting another one."
            )

    def lock(self) -> Lock:
        return Lock(self.root / "lock")


class Lock:
    """Two updates of one site at the same time would blame each other's changes."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def __enter__(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            with suppress(OSError):
                owner = self._path.read_text(encoding="ascii", errors="replace")
                raise AftercheckError(
                    f"another aftercheck (process {owner}) is changing this site. "
                    f"If that process no longer runs, delete {self._path}"
                ) from None
            raise AftercheckError("another aftercheck is changing this site") from None
        os.write(handle, str(os.getpid()).encode())
        os.close(handle)

    def __exit__(self, *_: object) -> None:
        with suppress(OSError):
            self._path.unlink()


class Backups:
    """Copies made before anything is changed. They stay on the server, outside the web root."""

    def __init__(self, wordpress: WordPress, run_folder: Path) -> None:
        self._wp = wordpress
        self._host = wordpress.host
        chosen = wordpress.settings.backup_dir
        base = chosen or str((run_folder.parent.parent / "backups").resolve())
        self.folder = self._host.join(base, run_folder.name)

    def prepare(self) -> None:
        if any(self._host.is_inside(self.folder, folder) for folder in self._wp.about().public):
            raise AftercheckError(
                "the backup folder is inside the website, where anybody could download the database. "
                "Set wp.backup_dir to a folder outside of it."
            )
        self._host.make_private_dir(self.folder)

    def tables(self) -> list[str]:
        output = self._wp.must("db", "tables", "--all-tables-with-prefix", "--format=csv", *SAFE)
        return [name for name in (output.splitlines() or [""])[-1].split(",") if name]

    def database(self, name: str, tables: list[str]) -> str:
        """Export the database and make sure the file is complete."""
        file = self._host.join(self.folder, name)
        self._host.make_private_file(file)
        self._wp.must("db", "export", file, "--single-transaction", *SAFE, timeout=DATABASE_TIMEOUT)
        self.verify_database(file, tables)
        return file

    def verify_database(self, file: str, tables: list[str]) -> None:
        size = self._host.size(file)
        if not size:
            raise AftercheckError(f"the database copy {file} is missing or empty")
        tail = self._host.read_from(file, max(0, size - 400), 400).decode("utf-8", "replace")
        if "-- Dump completed" not in tail:
            raise AftercheckError(f"the database copy {file} is cut off")
        created = "\n".join(self._host.lines_with(file, "CREATE "))
        missing = [name for name in tables if f"`{name}`" not in created]
        if missing or not tables:
            raise AftercheckError(f"the database copy {file} has no table {', '.join(missing) or 'at all'}")

    def files(self, item: Item) -> tuple[str, str]:
        """Pack the current files of a plugin or theme. Returns their folder and the archive."""
        folder = self._wp.folder(item.kind, item.slug)
        if not self._host.exists(folder):
            raise AftercheckError(f"the files of {item.kind} {item.slug} were not found at {folder}")
        if self._host.is_link(folder):
            raise AftercheckError(f"{folder} is a link to another place, update it by hand")
        archive = self._host.join(self.folder, f"{item.kind}-{item.slug}-{item.old}.tar.gz")
        self._host.pack(folder, archive)
        return folder, archive


class Updater:
    def __init__(
        self,
        config: Config,
        wordpress: WordPress,
        workspace: Workspace,
        report: Callable[[str], None] = say,
    ) -> None:
        self._config = config
        self._wp = wordpress
        self._space = workspace
        self._say = report
        self._photographer = Photographer(config, wordpress, report)

    def run(self, updates: list[Update], keep_going: bool = False) -> tuple[Path, Journal, list[Result]]:
        self._space.refuse_unfinished()
        about = self._wp.about()
        if about.multisite:
            raise AftercheckError("this is a WordPress multisite, which `aftercheck update` cannot handle")
        folder = self._space.new_run()
        journal = Journal(
            run=folder.name,
            created=datetime.now(UTC).isoformat(timespec="seconds"),
            about=about,
            items=[
                Item.model_validate(
                    {"kind": u.kind, "slug": u.slug, "old": u.old, "new": u.new, "status": u.status}
                )
                for u in updates
            ],
        )
        backups = Backups(self._wp, folder)
        backups.prepare()
        results: list[Result] = []
        # Nothing is changed before the first snapshot and the copy of the database are complete.
        previous = self._photographer.take(folder / "00-before", "before")
        previous_folder = folder / "00-before"
        self._say("copying the database")
        journal.tables = backups.tables()
        journal.database = backups.database("before-update.sql", journal.tables)
        journal.save(folder)
        for number, item in enumerate(journal.items, 1):
            if not self._apply(folder, journal, item, backups):
                if item.verdict == Verdict.ROLLBACK:
                    break
                continue
            self._wp.wait_for_new_code()
            item.snapshot = f"{number:02d}-{item.kind}-{re.sub(r'[^A-Za-z0-9_-]', '-', item.slug)}"
            step = folder / item.snapshot
            result, snapshot = checked(
                self._config,
                self._photographer,
                old_folder=previous_folder,
                old=previous,
                folder=step,
                name=f"after {item.update.key}",
            )
            results.append(result)
            # WP-CLI complained although the new version is there: a person should know.
            item.verdict = (
                result.verdict if result.verdict != Verdict.OK or not item.message else Verdict.LOOK
            )
            item.state = "checked"
            journal.save(folder)
            self._say(f"{item.update.describe()}: {item.verdict}")
            if result.verdict is Verdict.ROLLBACK and not keep_going:
                break
            if snapshot.unusable:
                self._say("no page works now, so the next update could not be judged")
                break
            # The next update is judged against the site as this one left it.
            previous, previous_folder = snapshot, step
        done = all(item.state in ("checked", "failed") for item in journal.items)
        journal.state = "finished" if done else "stopped"
        journal.save(folder)
        return folder, journal, results

    def _apply(self, folder: Path, journal: Journal, item: Item, backups: Backups) -> bool:
        """Do one update. Returns whether there is something new to check."""
        self._say(f"updating {item.update.describe()}")
        if item.kind != "core":
            try:
                item.folder, item.archive = backups.files(item)
            except AftercheckError as error:
                item.state, item.verdict = "failed", Verdict.LOOK
                item.message = f"not updated, because its old files could not be saved: {error}"
                journal.save(folder)
                self._say(item.message)
                return False
        item.state = "updating"
        journal.save(folder)
        done = self._wp.update(item.update)
        now = self._wp.installed_version(item.update)
        if self._wp.leave_maintenance():
            self._say("the update left the site in maintenance mode, which is now off")
        output = (done.err or done.out).strip()[-600:]
        if now and now != item.old:
            # The header may say 1.2 where the update server said 1.2.0. The site decides, not the name.
            item.new, item.state = now, "updated"
            if done.code != 0:
                item.message = f"version {now} is installed, but WP-CLI reported a problem: {output}"
            journal.save(folder)
            return True
        if now == item.old:
            # WordPress copies its version file last, so half of the files may be new already.
            item.message = f"version {now} is still installed. WP-CLI said: {output}"
            item.state = "updated"
            journal.save(folder)
            self._say(f"{item.update.describe()}: failed, {item.message}")
            return True
        item.message = f"the files are incomplete (no version can be read). WP-CLI said: {output}"
        item.state, item.verdict = "failed", Verdict.ROLLBACK
        journal.save(folder)
        self._say(f"{item.update.describe()}: failed, {item.message}")
        return False

    def recover(self, folder: Path, journal: Journal) -> list[str]:
        """Bring a site back to its last checked state after an interrupted run."""
        done = []
        self._wp.about(journal.about)
        if self._wp.leave_maintenance():
            done.append("maintenance mode is off")
        for item in journal.items:
            if item.state in HALF_DONE:
                Rollback(self._wp, journal, folder).restore(item)
                done.append(f"{item.update.key} is back at {item.old}")
        journal.state = "recovered"
        journal.save(folder)
        self._wp.wait_for_new_code()
        return done or ["nothing was half-done"]


def checked(
    config: Config, photographer: Photographer, *, old_folder: Path, old: Snapshot, folder: Path, name: str
) -> tuple[Result, Snapshot]:
    """Take a snapshot and compare it. Pages with findings are loaded again before we believe them."""
    new = photographer.take(folder, name, like=old)
    result = Comparison(config, old_folder, old, folder, new).run()
    suspicious = {place.page for finding in result.findings for place in finding.places}
    if suspicious and any(f.severity is not Severity.NOTE for f in result.findings):
        urls = {p.url for p in new.pages if stable_url(p.url, config.site.url) in suspicious}
        photographer.add_loads(folder, new, urls)
        result = Comparison(config, old_folder, old, folder, new).run()
    return result, new


class Rollback:
    def __init__(
        self, wordpress: WordPress, journal: Journal, folder: Path, report: Callable[[str], None] = say
    ) -> None:
        self._wp = wordpress
        self._say = report
        self._journal = journal
        self._folder = folder

    def commands(self, item: Item) -> list[str]:
        """What to type to undo this update by hand, without aftercheck."""
        if item.kind == "core":
            return [self._wp.show(*command) for command in self._wp.core_back(item.old)]
        parent = item.folder.replace("\\", "/").rsplit("/", 1)[0]
        name = item.folder.replace("\\", "/").rsplit("/", 1)[-1]
        local = isinstance(self._wp.host, LocalHost)
        aside = f"{item.archive}.removed"
        show = self._wp.host.show
        return [
            show(["mv", item.folder, aside]) if not local else f'mv "{item.folder}" "{aside}"',
            show(["tar", "-xzf", item.archive, "-C", parent, name])
            if not local
            else f'tar -xzf "{item.archive}" -C "{parent}" "{name}"',
        ]

    def restore(self, item: Item) -> None:
        item.state = "restoring"
        self._journal.save(self._folder)
        if item.kind == "core":
            for command in self._wp.core_back(item.old):
                self._wp.must(*command)
        else:
            stamp = datetime.now(UTC).strftime("%H%M%S")
            self._wp.host.restore(item.archive, item.folder, f"{item.archive}.removed-{stamp}")
            now = self._wp.find(item.kind, item.slug)
            if now is None:
                raise AftercheckError(f"{item.update.key} was put back, but WordPress does not see it")
            # "parent" is the theme behind the active child theme. Activating it would switch the site.
            if item.status.startswith("active") and not now.status.startswith("active"):
                self._wp.must(item.kind, "activate", item.slug, *SAFE)
        version = self._wp.installed_version(item.update)
        if version != item.old:
            raise AftercheckError(f"{item.update.key} is at {version or 'no version'} instead of {item.old}")
        item.state = "restored"
        self._journal.save(self._folder)

    def run(self, items: list[Item], with_database: bool) -> None:
        """Undo updates, newest first. After an interruption, call it again to go on."""
        journal = self._journal
        self._wp.about(journal.about)
        backups = Backups(self._wp, self._folder)
        backups.prepare()
        starting = journal.state != "undoing"
        if starting and with_database:
            backups.verify_database(journal.database, journal.tables)
        # The site kept working since an interrupted attempt, so its copy may be too old by now.
        if starting or (with_database and journal.import_state != "done"):
            self._copy_database(backups, half_imported=not starting and journal.import_state == "started")
        if starting:
            journal.undo = [item.update.key for item in items]
            journal.undo_database = with_database
            journal.import_state = ""
            journal.state = "undoing"
            journal.save(self._folder)
        for item in reversed(items):
            if item.state != "restored":
                self._say(f"putting {item.update.key} back to {item.old}")
                self.restore(item)
        if with_database and journal.import_state != "done":
            self._say("putting the database back")
            journal.import_state = "started"
            journal.save(self._folder)
            self._wp.must("db", "import", journal.database, *SAFE, timeout=DATABASE_TIMEOUT)
            journal.import_state = "done"
            journal.save(self._folder)
        if with_database:
            # A cache such as Redis still holds the newer data. Without one this does nothing.
            with suppress(AftercheckError):
                self._wp.run("cache", "flush", *SAFE)
        self._wp.leave_maintenance()
        journal.state = "stopped"
        journal.save(self._folder)
        self._wp.wait_for_new_code()  # "Done" means that visitors get the old version again

    def _copy_database(self, backups: Backups, *, half_imported: bool) -> None:
        journal = self._journal
        try:
            tables = backups.tables()
        except CommandFailed:
            if half_imported:
                self._say(f"half of a database cannot be copied; the last whole copy is {journal.copies[-1]}")
                return
            tables = journal.tables  # WordPress does not start; an export works even then
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        file = backups.database(f"before-rollback-{len(journal.copies) + 1}-{stamp}.sql", tables)
        journal.copies.append(file)
        journal.save(self._folder)
        self._say(f"the database as it is now was saved to {file}")

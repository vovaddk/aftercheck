"""Talk to WordPress through WP-CLI."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from aftercheck.config import Wp
from aftercheck.errors import AftercheckError, CommandFailed
from aftercheck.hosts import Done, Host, LocalHost, SshHost
from aftercheck.model import Component, Stored, WpState

# A plugin that is broken stops every WP-CLI command, unless plugins and themes are left out.
SAFE = ("--skip-plugins", "--skip-themes")
MAX_LOG = 20_000_000
KNOWN_LOG = 2_000_000
DATABASE_TIMEOUT = 6 * 3600.0
ABOUT = (
    "echo json_encode(array('root' => ABSPATH, 'content' => WP_CONTENT_DIR, 'home' => home_url(), "
    "'address' => site_url(), 'multisite' => is_multisite(), "
    "'locale' => empty($GLOBALS['wp_local_package']) ? 'en_US' : $GLOBALS['wp_local_package']));"
)


@dataclass(frozen=True)
class Update:
    kind: str  # plugin, theme or core
    slug: str
    old: str
    new: str
    status: str = "active"

    @property
    def key(self) -> str:
        return self.kind if self.kind == "core" else f"{self.kind}:{self.slug}"

    def describe(self) -> str:
        return f"{self.kind if self.kind == 'core' else f'{self.kind} {self.slug}'} {self.old} → {self.new}"


class About(Stored):
    """What has to be known about a site when WordPress itself no longer starts."""

    root: str
    public: list[str]  # folders a visitor may be able to download from
    multisite: bool = False
    locale: str = "en_US"


class WordPress:
    def __init__(self, settings: Wp, host: Host | None = None) -> None:
        self.settings = settings
        self.host: Host = host or (
            SshHost(settings.ssh, settings.ssh_command) if settings.ssh else LocalHost()
        )
        self._log_path: str | None = None
        self._about: About | None = None

    def argv(self, *args: str) -> list[str]:
        path = [f"--path={self.settings.path}"] if self.settings.path else []
        return [*self.settings.command, *path, "--no-color", *args]

    def show(self, *args: str) -> str:
        """The command as a person would type it."""
        return self.host.show([part for part in self.argv(*args) if part != "--no-color"])

    def run(self, *args: str) -> Done:
        return self.host.run(self.argv(*args), self.settings.timeout_seconds)

    def must(self, *args: str, timeout: float = 0) -> str:
        done = self.host.run(self.argv(*args), max(timeout, self.settings.timeout_seconds))
        if done.code != 0:
            raise CommandFailed(self.show(*args), done.code, done.err or done.out)
        return done.out.strip()

    def rows(self, *args: str) -> list[dict[str, Any]]:
        return parse_rows(self.must(*args, "--format=json"))

    # What is installed

    def about(self, known: About | None = None) -> About:
        """Ask WordPress once. A journal passes in what it remembers, in case WordPress is broken now."""
        self._about = self._about or known or self._ask()
        return self._about

    def _ask(self) -> About:
        output = self.must("eval", ABOUT, *SAFE)
        try:
            facts = json.loads(output.splitlines()[-1])
            root = str(facts["root"]).rstrip("/\\")
            public = [root, str(facts["content"]).replace("\\", "/").rstrip("/").rsplit("/", 1)[0]]
            # WordPress in its own folder: example.com/wp is the address, example.com the home.
            home, address = str(facts["home"]).rstrip("/"), str(facts["address"]).rstrip("/")
            inner = address.removeprefix(home) if address.startswith(home + "/") else ""
            if inner and root.replace("\\", "/").endswith(inner):
                public.append(root[: -len(inner)])
        except (IndexError, KeyError, TypeError, json.JSONDecodeError):
            raise AftercheckError(f"WordPress did not say where it lives: {output[:300]}") from None
        return About(
            root=root,
            public=list(dict.fromkeys(public)),
            multisite=bool(facts["multisite"]),
            locale=str(facts["locale"]),
        )

    def root(self) -> str:
        return self.about().root

    def core_version(self) -> str:
        return self.must("core", "version", *SAFE).splitlines()[-1].strip()

    def components(self) -> list[Component]:
        found = []
        for kind in ("plugin", "theme"):
            fields = "--fields=name,status,version"
            for row in self.rows(kind, "list", fields, "--skip-update-check", *SAFE):
                if row["status"] in ("must-use", "dropin"):
                    continue
                found.append(
                    Component.model_validate(
                        {
                            "kind": kind,
                            "slug": row["name"],
                            "status": row["status"],
                            "version": str(row["version"]),
                        }
                    )
                )
        return found

    def state(self) -> WpState:
        return WpState(core=self.core_version(), components=self.components())

    def find(self, kind: str, slug: str) -> Component | None:
        return next((c for c in self.components() if (c.kind, c.slug) == (kind, slug)), None)

    def folder(self, kind: str, slug: str) -> str:
        """The folder of a plugin or theme, or the file of a plugin that is a single file."""
        base = self.must(kind, "path", *SAFE).splitlines()[-1]
        file = self.host.join(base, f"{slug}.php")
        folder = self.host.join(base, slug)
        return (
            file if kind == "plugin" and not self.host.exists(folder) and self.host.exists(file) else folder
        )

    # Updates

    def updates(self) -> list[Update]:
        """Plugins first, then themes, then WordPress itself."""
        found = []
        fields = "--fields=name,status,version,update,update_version"
        for kind in ("plugin", "theme"):
            for row in self.rows(kind, "list", fields):
                if row.get("update") == "available" and row.get("update_version"):
                    found.append(
                        Update(
                            kind,
                            str(row["name"]),
                            str(row["version"]),
                            str(row["update_version"]),
                            str(row["status"]),
                        )
                    )
        # Without --force-check WordPress may repeat an older answer.
        rows = self.rows("core", "check-update", "--force-check", *SAFE)
        offers = [str(row["version"]) for row in rows]
        if offers:
            newest = max(offers, key=version_key)
            found.append(Update("core", "wordpress", self.core_version(), newest))
        return found

    def update(self, item: Update) -> Done:
        """Start one update. The caller compares versions afterwards: exit codes are not reliable."""
        if item.kind == "core":
            done = self.run("core", "update", f"--version={item.new}")
            return self.run("core", "update-db", *SAFE) if done.code == 0 else done
        return self.run(item.kind, "update", item.slug, "--format=json")

    def core_back(self, version: str) -> list[tuple[str, ...]]:
        """Commands that put an old WordPress back, also when the new one does not start."""
        download = ("core", "download", f"--version={version}", f"--locale={self.about().locale}")
        return [(*download, "--force", "--skip-content"), ("core", "update-db", *SAFE)]

    def installed_version(self, item: Update) -> str:
        if item.kind == "core":
            return self.core_version()
        component = self.find(item.kind, item.slug)
        return component.version if component else ""

    def leave_maintenance(self) -> bool:
        """Remove the maintenance page an interrupted update leaves behind."""
        file = self.host.join(self.root(), ".maintenance")
        if not self.host.exists(file):
            return False
        self.host.remove_file(file)
        return True

    def wait_for_new_code(self) -> None:
        """PHP goes on with its compiled copy of the old files for a while.

        A page loaded too early would show the old version, and a broken update would look fine.
        """
        time.sleep(self.settings.code_cache_seconds)

    # debug.log

    def _log(self) -> str:
        if self._log_path is None:
            code = "echo WP_DEBUG && WP_DEBUG_LOG ? ini_get('error_log') : '';"
            self._log_path = (self.must("eval", code, *SAFE).splitlines() or [""])[-1].strip()
        return self._log_path

    def log_position(self) -> int | None:
        """The end of debug.log now, or None when WordPress does not write one."""
        path = self._log()
        return (self.host.size(path) or 0) if path else None

    def log_before(self, position: int) -> str:
        """The end of what was in the log already."""
        start = max(0, position - KNOWN_LOG)
        return self.host.read_from(self._log(), start, position - start).decode("utf-8", "replace")

    def log_since(self, position: int) -> str:
        path = self._log()
        size = self.host.size(path) or 0
        if size < position:
            position = 0  # the file was rotated
        if size == position:
            return ""
        return self.host.read_from(path, position, MAX_LOG).decode("utf-8", "replace")


def parse_rows(output: str) -> list[dict[str, Any]]:
    """WP-CLI's JSON. PHP warnings may be printed before it."""
    for line in reversed(output.splitlines()):
        if line.startswith("["):
            try:
                rows = json.loads(line)
            except json.JSONDecodeError:
                break
            return [row for row in rows if isinstance(row, dict)]
    if not output.strip():
        return []
    raise AftercheckError(f"WP-CLI did not answer with JSON: {output[:300]}")


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) if part.isdigit() else 0 for part in version.replace("-", ".").split("."))

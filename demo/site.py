"""Build and run a real WordPress for tests, without Docker.

WordPress, WP-CLI and (on Windows) a portable MariaDB are downloaded once into a
cache outside the repository and checked against pinned checksums. When
AFTERCHECK_DEMO_DB_HOST is set, that MySQL server is used instead: CI does this.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from demo import releases

HERE = Path(__file__).resolve().parent
WP_VERSION = "7.2"
OLD_WP_VERSION = "7.1.5"
PHP_EXTENSIONS = ("curl", "exif", "fileinfo", "gd", "intl", "mbstring", "mysqli", "openssl", "zip")
DOWNLOADS = {
    f"wordpress-{WP_VERSION}.zip": (
        f"https://wordpress.org/wordpress-{WP_VERSION}.zip",
        "1c2cc8b25bf47aedc0bf5efcdd3188280cadab326ef40f2f90f84940517889a7",
    ),
    f"wordpress-{OLD_WP_VERSION}.zip": (
        f"https://wordpress.org/wordpress-{OLD_WP_VERSION}.zip",
        "cd44160a3fcce179fe170331132fcfc05e84e2f9284e2aad38df2aea6edaeab1",
    ),
    "wp-cli-3.0.1.phar": (
        "https://github.com/wp-cli/wp-cli/releases/download/v3.0.1/wp-cli-3.0.1.phar",
        "9fa301a5a49818abc77f5a0c70656978487cefc53150c1abc3ac2562d733a161",
    ),
    "mariadb-11.8.10-winx64.zip": (
        "https://downloads.mariadb.org/rest-api/mariadb/11.8.10/mariadb-11.8.10-winx64.zip",
        "05d04b46763ea3dc9111bfc82dc061e0a158c682a73d31ba34b13f2653c88d17",
    ),
}


class DemoError(RuntimeError):
    """The demo site cannot be built here."""


def cache_dir() -> Path:
    return Path(os.environ.get("AFTERCHECK_DEMO_DIR") or Path.home() / ".cache" / "aftercheck-demo")


def download(name: str) -> Path:
    url, expected = DOWNLOADS[name]
    target = cache_dir() / "downloads" / name
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".part")
        print(f"downloading {url}", file=sys.stderr)
        with urllib.request.urlopen(url, timeout=60) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        partial.replace(target)
    with target.open("rb") as handle:
        actual = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual != expected:
        target.unlink()
        raise DemoError(f"{name}: checksum is {actual}, expected {expected}")
    return target


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def wait_for_port(port: int, process: subprocess.Popen[bytes], what: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise DemoError(f"{what} stopped with exit code {process.returncode}")
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
            return
        time.sleep(0.1)
    raise DemoError(f"{what} did not open port {port}")


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(20)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(10)


@dataclass(frozen=True)
class Database:
    host: str
    port: int
    user: str
    password: str
    bin_dir: Path | None = None


@contextlib.contextmanager
def database() -> Iterator[Database]:
    """The MySQL server from the environment, or a private MariaDB on Windows."""
    if host := os.environ.get("AFTERCHECK_DEMO_DB_HOST"):
        yield Database(
            host,
            int(os.environ.get("AFTERCHECK_DEMO_DB_PORT", "3306")),
            os.environ.get("AFTERCHECK_DEMO_DB_USER", "root"),
            os.environ.get("AFTERCHECK_DEMO_DB_PASSWORD", ""),
        )
        return
    if sys.platform != "win32":
        raise DemoError("set AFTERCHECK_DEMO_DB_HOST to a MySQL or MariaDB server (see README)")
    home = cache_dir() / "mariadb-11.8.10-winx64"
    if not (home / "bin" / "mariadbd.exe").exists():
        with zipfile.ZipFile(download("mariadb-11.8.10-winx64.zip")) as archive:
            archive.extractall(cache_dir())
    port = free_port()
    data = cache_dir() / f"db-{port}"
    process = None
    try:
        subprocess.run(
            [str(home / "bin" / "mariadb-install-db.exe"), f"--datadir={data}"],
            check=True,
            capture_output=True,
        )
        process = subprocess.Popen(
            [
                str(home / "bin" / "mariadbd.exe"),
                "--no-defaults",
                f"--datadir={data}",
                f"--port={port}",
                "--bind-address=127.0.0.1",
                "--innodb-buffer-pool-size=32M",
                "--performance-schema=OFF",
                "--skip-log-bin",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        wait_for_port(port, process, "MariaDB")
        yield Database("127.0.0.1", port, "root", "", home / "bin")
    finally:
        stop_process(process)
        shutil.rmtree(data, ignore_errors=True)


class DemoSite:
    """One WordPress installation in its own folder and its own database."""

    def __init__(self, root: Path, db: Database, wp_version: str = WP_VERSION) -> None:
        self.root = root.resolve()
        self.path = self.root / "wordpress"
        self.db = db
        self.wp_version = wp_version
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.db_name = f"aftercheck_{self.port}_{os.getpid()}"
        self.server: subprocess.Popen[bytes] | None = None
        self.env = self._environment()

    def _environment(self) -> dict[str, str]:
        env = dict(os.environ)
        self.root.mkdir(parents=True, exist_ok=True)
        ini_dir = self.root / "php"
        ini_dir.mkdir(exist_ok=True)
        loaded = (
            subprocess.run(["php", "-m"], check=True, capture_output=True, text=True).stdout.lower().split()
        )
        lines = ["memory_limit=256M", "max_execution_time=60", "opcache.enable_cli=0"]
        missing = [name for name in PHP_EXTENSIONS if name not in loaded]
        if missing and sys.platform == "win32":
            binary = subprocess.run(
                ["php", "-r", "echo PHP_BINARY;"], check=True, capture_output=True, text=True
            ).stdout
            lines.append(f'extension_dir="{Path(binary).resolve().parent / "ext"}"')
            lines += [f"extension={name}" for name in missing]
        elif "mysqli" in missing:
            raise DemoError("PHP needs the mysqli extension")
        (ini_dir / "demo.ini").write_text("\n".join(lines) + "\n", encoding="utf-8")
        # An empty entry keeps the folders PHP was built with.
        env["PHP_INI_SCAN_DIR"] = env.get("PHP_INI_SCAN_DIR", "") + os.pathsep + str(ini_dir)
        env["WP_CLI_CACHE_DIR"] = str(self.root / "wp-cli-cache")
        env["WP_CLI_DISABLE_AUTO_CHECK_UPDATE"] = "1"
        env["PHP_CLI_SERVER_WORKERS"] = "4"
        if self.db.bin_dir:
            env["PATH"] = str(self.db.bin_dir) + os.pathsep + env["PATH"]
        return env

    @property
    def wp_command(self) -> list[str]:
        return ["php", str(download("wp-cli-3.0.1.phar"))]

    def wp(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(
            [*self.wp_command, f"--path={self.path}", *args],
            check=False,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        if check and done.returncode != 0:
            raise DemoError(f"wp {' '.join(args)}\n{done.stdout}\n{done.stderr}")
        return done.stdout.strip()

    def create(self) -> None:
        with zipfile.ZipFile(download(f"wordpress-{self.wp_version}.zip")) as archive:
            archive.extractall(self.root)
        content = self.path / "wp-content"
        releases.build_all(self.root / "releases")
        releases.install(self.root / "releases", content, "plugin", releases.BASE_VERSION)
        releases.install(self.root / "releases", content, "theme", releases.BASE_VERSION)
        shutil.copytree(HERE / "mu-plugins", content / "mu-plugins")
        self.offer({})
        self.wp(
            "config", "create", f"--dbname={self.db_name}", f"--dbuser={self.db.user}",
            f"--dbpass={self.db.password}", f"--dbhost={self.db.host}:{self.db.port}", "--skip-check",
        )  # fmt: skip
        constants = {
            "WP_DEBUG": "true",
            "WP_DEBUG_LOG": "true",
            "WP_DEBUG_DISPLAY": "false",
            "DISABLE_WP_CRON": "true",
            "HALFMOON_RELEASES": json.dumps((self.root / "releases").as_posix()),
        }
        for name, value in constants.items():
            self.wp("config", "set", name, value, "--raw")
        self.wp("db", "create")
        self.wp(
            "core", "install", f"--url={self.url}", "--title=Halfmoon Bakery", "--admin_user=demo",
            "--admin_password=demo-only-password", "--admin_email=demo@example.com", "--skip-email",
        )  # fmt: skip
        self.wp("theme", "activate", releases.THEME)
        self.wp("plugin", "activate", releases.PLUGIN)
        self.wp("eval-file", str(HERE / "content.php"))

    def offer(self, versions: dict[str, str]) -> None:
        """Make the fake update server offer these versions, e.g. {"plugin": "1.0.3"}."""
        target = self.root / "releases" / "offers.json"
        target.write_text(json.dumps(versions), encoding="utf-8")

    def set_version(self, kind: str, version: str) -> None:
        """Put a release in place directly, for tests that are not about the update itself."""
        releases.install(self.root / "releases", self.path / "wp-content", kind, version)

    def start(self) -> None:
        log = (self.root / "server.log").open("wb")
        self.server = subprocess.Popen(
            ["php", "-S", f"127.0.0.1:{self.port}", "-t", str(self.path), str(HERE / "router.php")],
            env=self.env,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        log.close()
        wait_for_port(self.port, self.server, "The PHP server")

    def stop(self) -> None:
        stop_process(self.server)
        self.server = None

    def destroy(self) -> None:
        self.stop()
        with contextlib.suppress(DemoError, subprocess.SubprocessError):
            self.wp("db", "drop", "--yes", "--skip-plugins", "--skip-themes")

    def config(self, extra: str = "") -> Path:
        """Write an aftercheck.toml for this site and return its path."""
        text = (HERE / "aftercheck.toml").read_text(encoding="utf-8")
        text = text.replace("@URL@", self.url)
        text = text.replace("@WP_COMMAND@", json.dumps(self.wp_command))
        text = text.replace("@WP_PATH@", json.dumps(str(self.path)))
        text = re.sub(r"(?m)^# @EXTRA@$", lambda _: extra, text)
        target = self.root / "aftercheck.toml"
        target.write_text(text, encoding="utf-8")
        return target


@contextlib.contextmanager
def running_site(root: Path, wp_version: str = WP_VERSION) -> Iterator[DemoSite]:
    with database() as db:
        site = DemoSite(root, db, wp_version)
        try:
            site.create()
            site.start()
            yield site
        finally:
            site.destroy()

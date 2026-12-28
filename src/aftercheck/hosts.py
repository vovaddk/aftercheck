"""Run commands and handle files where WordPress lives: on this computer or behind SSH.

Commands are always argument lists. Nothing here starts a shell on this computer. SSH hands
one string to the shell of the server, so there every argument is quoted.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from aftercheck.errors import AftercheckError, CommandFailed

FILE_TIMEOUT = 600.0


@dataclass(frozen=True)
class Done:
    code: int
    out: str
    err: str


class Host(Protocol):
    name: str

    def run(self, argv: Sequence[str], timeout: float) -> Done: ...
    def show(self, argv: Sequence[str]) -> str: ...
    def join(self, *parts: str) -> str: ...
    def exists(self, path: str) -> bool: ...
    def is_link(self, path: str) -> bool: ...
    def is_inside(self, path: str, folder: str) -> bool: ...
    def make_private_dir(self, path: str) -> None: ...
    def make_private_file(self, path: str) -> None: ...
    def size(self, path: str) -> int | None: ...
    def read_from(self, path: str, offset: int, limit: int) -> bytes: ...
    def lines_with(self, path: str, text: str) -> list[str]: ...
    def pack(self, source: str, archive: str) -> None: ...
    def restore(self, archive: str, target: str, set_aside: str) -> None: ...
    def remove_file(self, path: str) -> None: ...


def _run(argv: Sequence[str], timeout: float, shown: str) -> Done:
    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=sys.platform != "win32",
        )
    except FileNotFoundError:
        raise AftercheckError(f"{argv[0]} is not installed or not on PATH") from None
    try:
        out, err = process.communicate(timeout=timeout)
    except BaseException as error:
        # Also on Ctrl+C: an update must not go on in the background after we said it stopped.
        _kill_tree(process)
        out, err = process.communicate()
        if not isinstance(error, subprocess.TimeoutExpired):
            raise
        raise CommandFailed(shown, None, (out + err).decode("utf-8", "replace")) from None
    return Done(process.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop a command together with the programs it started."""
    if sys.platform == "win32":
        taskkill = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32" / "taskkill.exe"
        subprocess.run(
            [str(taskkill), "/T", "/F", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        # A program run through sudo belongs to another user. Then we can only wait for its end.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(PermissionError):
        process.kill()


class LocalHost:
    name = "this computer"

    def run(self, argv: Sequence[str], timeout: float) -> Done:
        program = shutil.which(argv[0])
        if program is None:
            raise AftercheckError(f"{argv[0]} is not installed or not on PATH")
        if sys.platform == "win32" and Path(program).suffix.lower() in {".bat", ".cmd"}:
            # Windows runs these through cmd.exe, which interprets the arguments again.
            raise AftercheckError(
                f"{program} is a batch file. Set wp.command to the PHP program and the phar instead, "
                'for example ["php", "C:/tools/wp-cli.phar"].'
            )
        return _run([program, *argv[1:]], timeout, self.show(argv))

    def show(self, argv: Sequence[str]) -> str:
        return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)

    def join(self, *parts: str) -> str:
        return str(Path(*parts))

    def exists(self, path: str) -> bool:
        return Path(path).exists()

    def is_link(self, path: str) -> bool:
        return Path(path).is_symlink() or Path(path).is_junction()

    def is_inside(self, path: str, folder: str) -> bool:
        return Path(path).resolve().is_relative_to(Path(folder).resolve())

    def make_private_dir(self, path: str) -> None:
        Path(path).mkdir(mode=0o700, parents=True, exist_ok=True)

    def make_private_file(self, path: str) -> None:
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600))

    def size(self, path: str) -> int | None:
        try:
            return Path(path).stat().st_size
        except OSError:
            return None

    def read_from(self, path: str, offset: int, limit: int) -> bytes:
        with Path(path).open("rb") as handle:
            handle.seek(offset)
            return handle.read(limit)

    def lines_with(self, path: str, text: str) -> list[str]:
        needle = text.encode()
        with Path(path).open("rb") as handle:
            # Rows of data can be megabytes long; only their beginning is of interest.
            return [line[:500].decode("utf-8", "replace") for line in handle if needle in line[:500]]

    def pack(self, source: str, archive: str) -> None:
        self.make_private_file(archive)
        with tarfile.open(archive, "w:gz", compresslevel=1) as tar:
            tar.add(source, arcname=Path(source).name)
        with tarfile.open(archive, "r:gz") as tar:
            packed = {m.name: m.size for m in tar if not m.isdir()}
        folder = Path(source)
        files = (
            [folder] if folder.is_file() else [p for p in folder.rglob("*") if p.is_symlink() or p.is_file()]
        )
        real = {
            p.relative_to(folder.parent).as_posix(): 0 if p.is_symlink() else p.stat().st_size for p in files
        }
        if packed != real or not real:
            raise AftercheckError(f"the copy of {source} is not complete")

    def restore(self, archive: str, target: str, set_aside: str) -> None:
        destination = Path(target)
        # WordPress ignores names that start with a dot, so neither copy is ever loaded.
        staging, removed = (destination.parent / name for name in _hidden(destination.name))
        shutil.rmtree(staging, ignore_errors=True)
        with tarfile.open(archive, "r:gz") as tar:
            # Our own archive: links that point outside of the plugin have to come back as they were.
            tar.extractall(staging, filter="tar")
        # Two renames in one folder: visitors never meet a half-copied plugin.
        if destination.exists():
            shutil.rmtree(removed, ignore_errors=True)
            _rename(destination, removed)
        _rename(staging / destination.name, destination)
        shutil.rmtree(staging, ignore_errors=True)
        if removed.exists():
            self.make_private_dir(str(Path(set_aside).parent))
            shutil.move(removed, set_aside)

    def remove_file(self, path: str) -> None:
        Path(path).unlink(missing_ok=True)


def _rename(source: Path, target: Path) -> None:
    """On Windows a virus scanner or PHP may hold a file open for a moment."""
    for _ in range(20):
        try:
            source.rename(target)
        except PermissionError:
            time.sleep(0.25)
        else:
            return
    source.rename(target)


def _hidden(name: str) -> tuple[str, str]:
    """Names for the copy that comes and the one that goes."""
    return f".aftercheck-new-{name}", f".aftercheck-old-{name}"


class SshHost:
    """Files are handled with POSIX tools: test, mkdir, wc, tail, grep, find, tar, mv, rm."""

    def __init__(self, target: str, ssh_command: Sequence[str]) -> None:
        self.name = target
        self._prefix = [*ssh_command, "--", target]

    def run(self, argv: Sequence[str], timeout: float) -> Done:
        # PHP ends with 255 after a fatal error, and so does ssh when it cannot connect.
        script = f"{shlex.join(argv)}; code=$?; [ $code -eq 255 ] && code=254; exit $code"
        done = _run([*self._prefix, shlex.join(["sh", "-c", script])], timeout, self.show(argv))
        if done.code == 255:
            raise AftercheckError(f"cannot connect to {self.name}: {done.err.strip()}")
        return done

    def show(self, argv: Sequence[str]) -> str:
        return shlex.join([*self._prefix, shlex.join(argv)])

    def _must(self, *argv: str) -> str:
        done = self.run(argv, FILE_TIMEOUT)
        if done.code != 0:
            raise CommandFailed(self.show(argv), done.code, done.err or done.out)
        return done.out

    def join(self, *parts: str) -> str:
        return str(PurePosixPath(*parts))

    def exists(self, path: str) -> bool:
        return self.run(["test", "-e", path], FILE_TIMEOUT).code == 0

    def is_link(self, path: str) -> bool:
        return self.run(["test", "-L", path], FILE_TIMEOUT).code == 0

    def is_inside(self, path: str, folder: str) -> bool:
        real_folder = self._must("realpath", folder).strip()
        # The backup folder may not exist yet, so its nearest existing parent decides.
        probe = PurePosixPath(path)
        while not self.exists(str(probe)):
            probe = probe.parent
        real = self._must("realpath", str(probe)).strip()
        return PurePosixPath(real, *PurePosixPath(path).parts[len(probe.parts) :]).is_relative_to(real_folder)

    def make_private_dir(self, path: str) -> None:
        self._must("mkdir", "-p", "-m", "700", path)

    def make_private_file(self, path: str) -> None:
        self._must("install", "-m", "600", "/dev/null", path)

    def size(self, path: str) -> int | None:
        done = self.run(["wc", "-c", path], FILE_TIMEOUT)
        return int(done.out.split()[0]) if done.code == 0 else None

    def read_from(self, path: str, offset: int, limit: int) -> bytes:
        return self._must("tail", "-c", f"+{offset + 1}", path).encode()[:limit]

    def lines_with(self, path: str, text: str) -> list[str]:
        done = self.run(["grep", "-a", "-F", text, path], FILE_TIMEOUT)
        if done.code > 1:
            raise CommandFailed(self.show(["grep", path]), done.code, done.err)
        return [line[:500] for line in done.out.splitlines() if text in line[:500]]

    def pack(self, source: str, archive: str) -> None:
        folder = PurePosixPath(source)
        self.make_private_file(archive)
        self._must("tar", "-czf", archive, "-C", str(folder.parent), "--", folder.name)
        packed = [n for n in self._must("tar", "-tzf", archive).splitlines() if not n.endswith("/")]
        real = self._must("find", source, "!", "-type", "d").splitlines()
        if len(packed) != len(real) or not real:
            raise AftercheckError(f"the copy of {source} is not complete")

    def restore(self, archive: str, target: str, set_aside: str) -> None:
        destination = PurePosixPath(target)
        staging, removed = (str(destination.parent / name) for name in _hidden(destination.name))
        self._must("rm", "-rf", "--", staging)
        self._must("mkdir", "-p", staging)
        self._must("tar", "-xzf", archive, "-C", staging)
        if self.exists(target):
            self._must("rm", "-rf", "--", removed)
            self._must("mv", "--", target, removed)
        self._must("mv", "--", f"{staging}/{destination.name}", target)
        self._must("rm", "-rf", "--", staging)
        if self.exists(removed):
            self.make_private_dir(str(PurePosixPath(set_aside).parent))
            self._must("mv", "--", removed, set_aside)

    def remove_file(self, path: str) -> None:
        self._must("rm", "-f", "--", path)

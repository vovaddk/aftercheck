"""The same file work on this computer and behind SSH.

The stand-in for `ssh` hands its last argument to a shell, which is what an SSH server does.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from aftercheck.errors import AftercheckError, CommandFailed
from aftercheck.hosts import Host, LocalHost, SshHost

FAKE_SSH = """
import subprocess, sys
assert sys.argv[1:3] == ["--", "me@server"], sys.argv
sys.exit(subprocess.run([{shell!r}, "-c", sys.argv[3]]).returncode)
"""
NASTY = 'it\'s $(touch pwned) `touch pwned` ; touch pwned & "x" * é'


def posix(path: Path) -> str:
    """Git's shell on Windows writes C:/x as /c/x."""
    return f"/{path.drive[0].lower()}{path.as_posix()[2:]}" if path.drive else str(path)


@pytest.fixture
def ssh(tmp_path: Path) -> SshHost:
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("there is no POSIX shell here")
    script = tmp_path / "fake_ssh.py"
    script.write_text(FAKE_SSH.format(shell=shell), encoding="utf-8")
    return SshHost("me@server", [sys.executable, "-X", "utf8", str(script)])


@pytest.fixture(params=["local", "ssh"])
def place(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[Host, Path, str]:
    work = tmp_path / "with space"
    work.mkdir()
    if request.param == "local":
        return LocalHost(), work, str(work)
    return request.getfixturevalue("ssh"), work, posix(work)


def test_files_go_away_and_come_back(place: tuple[Host, Path, str]) -> None:
    host, work, root = place
    plugin = work / "plugins" / "my-plugin"
    (plugin / "inc").mkdir(parents=True)
    (plugin / "main.php").write_bytes(b"<?php // old\r\n\x00\xff")
    (plugin / "inc" / ".hidden").write_text("x")
    backups = host.join(root, "backups")
    (work / "backups").mkdir()  # Git's mkdir for Windows cannot set permissions, so it is there already
    host.make_private_dir(backups)
    archive = host.join(backups, "my-plugin.tar.gz")
    target = host.join(root, "plugins", "my-plugin")
    host.pack(target, archive)

    shutil.rmtree(plugin / "inc")
    (plugin / "main.php").write_text("new")
    (plugin / "extra.php").write_text("new")
    host.restore(archive, target, host.join(backups, "aside"))
    assert (plugin / "main.php").read_bytes() == b"<?php // old\r\n\x00\xff"
    assert (plugin / "inc" / ".hidden").read_text() == "x"
    assert not (plugin / "extra.php").exists()
    assert (work / "backups" / "aside" / "extra.php").exists()

    # Also when an interrupted update left nothing at all.
    shutil.rmtree(plugin)
    host.restore(archive, target, host.join(backups, "aside-2"))
    assert sorted(p.name for p in (work / "plugins").iterdir()) == ["my-plugin"]


def test_a_fatal_error_of_php_is_not_a_lost_connection(ssh: SshHost) -> None:
    assert ssh.run(["sh", "-c", "exit 255"], 30).code == 254
    assert ssh.run(["sh", "-c", "exit 3"], 30).code == 3


@pytest.mark.skipif(sys.platform == "win32", reason="links need more rights on Windows")
def test_links_come_back_as_links(place: tuple[Host, Path, str]) -> None:
    host, work, root = place
    plugin = work / "plugins" / "linked"
    plugin.mkdir(parents=True)
    (plugin / "main.php").write_text("x")
    (plugin / "cache").symlink_to("/var/shared/not-there")
    target, archive = host.join(root, "plugins", "linked"), host.join(root, "a.tar.gz")
    host.pack(target, archive)
    host.restore(archive, target, host.join(root, "aside", "old"))
    assert (plugin / "cache").readlink() == Path("/var/shared/not-there")


def test_an_empty_folder_is_not_a_backup(place: tuple[Host, Path, str]) -> None:
    host, work, root = place
    (work / "empty").mkdir()
    with pytest.raises(AftercheckError, match="not complete"):
        host.pack(host.join(root, "empty"), host.join(root, "a.tar.gz"))


def test_reading(place: tuple[Host, Path, str]) -> None:
    host, work, root = place
    (work / "a.sql").write_bytes(b"CREATE TABLE a;\nINSERT;\nCREATE TABLE b;\n")
    file = host.join(root, "a.sql")
    assert host.size(file) == 40
    assert host.size(host.join(root, "none")) is None
    assert host.read_from(file, 16, 7) == b"INSERT;"
    assert [line.strip() for line in host.lines_with(file, "CREATE ")] == [
        "CREATE TABLE a;",
        "CREATE TABLE b;",
    ]
    assert host.lines_with(file, "NOTHING") == []
    host.remove_file(file)
    assert not host.exists(file)


def test_inside(place: tuple[Host, Path, str]) -> None:
    host, work, root = place
    (work / "www").mkdir()
    www = host.join(root, "www")
    assert host.is_inside(host.join(www, "not", "there", "yet"), www)
    assert not host.is_inside(host.join(root, "backups"), www)
    assert not host.is_inside(host.join(root, "www-backups"), www)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such permissions")
def test_other_users_cannot_read_the_copies(place: tuple[Host, Path, str]) -> None:
    host, work, root = place
    host.make_private_dir(host.join(root, "b"))
    host.make_private_file(host.join(root, "b", "dump.sql"))
    assert (work / "b").stat().st_mode & 0o777 == 0o700
    assert (work / "b" / "dump.sql").stat().st_mode & 0o777 == 0o600


def test_the_server_shell_runs_nothing_hidden_in_an_argument(ssh: SshHost, tmp_path: Path) -> None:
    done = ssh.run(["printf", "%s|", NASTY, "", "a b"], 30)
    assert done.out == f"{NASTY}||a b|"
    assert not (Path.cwd() / "pwned").exists()
    assert not (tmp_path / "pwned").exists()


def test_arguments_reach_a_local_program_unchanged() -> None:
    code = "import sys; sys.stdout.buffer.write('|'.join(sys.argv[1:]).encode())"
    assert LocalHost().run([sys.executable, "-c", code, NASTY, "", "a b"], 30).out == f"{NASTY}||a b"


def test_no_connection_is_not_a_failed_command(tmp_path: Path) -> None:
    script = tmp_path / "ssh.py"
    script.write_text("import sys; print('no route', file=sys.stderr); sys.exit(255)")
    with pytest.raises(AftercheckError, match="cannot connect to me@server: no route"):
        SshHost("me@server", [sys.executable, str(script)]).exists("/x")


def test_a_command_that_takes_too_long_is_stopped_with_its_children(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    child = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('x')\n    time.sleep(0.05)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    with pytest.raises(CommandFailed):
        LocalHost().run([sys.executable, "-c", parent], 4)
    size = beat.stat().st_size
    assert size > 0
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_a_missing_program_is_named() -> None:
    with pytest.raises(AftercheckError, match="not-a-program-x is not installed"):
        LocalHost().run(["not-a-program-x"], 5)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has batch files")
def test_batch_files_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "wp.bat").write_text("@echo %*")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(AftercheckError, match="is a batch file"):
        LocalHost().run(["wp", "a&calc"], 5)

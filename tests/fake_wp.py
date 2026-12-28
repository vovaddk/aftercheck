"""Stands in for WP-CLI, so that updates can fail in every way we need, quickly.

The "site" is a folder: wp-content/plugins/NAME/version.txt, wp-content/themes the same, and
fake.json with what to do wrong. Tables and the core version are files, so commands can change them.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

WITHOUT_WORDPRESS = (["core", "version"], ["core", "download"], ["db", "export"], ["db", "import"])


def option(name: str) -> str:
    return next(a for a in sys.argv if a.startswith(f"{name}=")).split("=", 1)[1]


def rows(folder: Path, fake: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    for item in sorted(folder.iterdir()):
        file = item / "version.txt"
        if not file.exists():
            continue
        version = file.read_text().strip()
        offer = fake["offers"].get(item.name, version)
        new = offer if offer != version else ""
        status = fake.get("status", {}).get(item.name, "active")
        found.append(
            {
                "name": item.name,
                "status": status,
                "version": version,
                "update": "available" if new else "none",
                "update_version": new,
            }
        )
    return found


def update(root: Path, folder: Path, fake: dict[str, Any]) -> int:
    mode = fake["modes"].get(folder.name, "")
    if mode == "refuse":
        print("Error: could not download the package", file=sys.stderr)
        return 1
    (root / ".maintenance").write_text("<?php $upgrading = 1;")
    for file in folder.iterdir():
        file.unlink()
    if mode == "hang":
        time.sleep(60)
    if mode == "half":
        return 0
    (folder / "version.txt").write_text(fake["offers"][folder.name].removesuffix(".0.0"))
    (root / ".maintenance").unlink()
    if mode == "table":
        with (root / "tables.txt").open("a") as tables:
            tables.write(",wp_new")
    if mode == "complain":
        print("Error: could not copy one file", file=sys.stderr)
        return 1
    return 0


def main() -> int:  # noqa: PLR0912
    arguments = [a for a in sys.argv[1:] if not a.startswith("--")]
    root = Path(option("--path"))
    content = root / "wp-content"
    core, tables = root / "core.txt", root / "tables.txt"
    fake: dict[str, Any] = json.loads((root / "fake.json").read_text(encoding="utf-8"))
    with (root / "calls.log").open("a", encoding="utf-8") as log:
        log.write(" ".join(sys.argv[1:]) + "\n")
    if fake.get("core_dead") and core.read_text() != "7.0" and arguments[:2] not in WITHOUT_WORDPRESS:
        print("PHP Fatal error: the new WordPress does not start", file=sys.stderr)
        return 255

    match arguments:
        case ["eval", code] if "ABSPATH" in code:
            facts = {"root": f"{root}/", "content": str(content), "home": "http://x.test"}
            facts |= {"address": "http://x.test", "locale": "en_US"}
            print(json.dumps({**facts, "multisite": False, **fake.get("about", {})}))
        case ["eval", _]:
            print(root / "debug.log")
        case ["core", "version"]:
            print(core.read_text())
        case ["core", "check-update"]:
            print(json.dumps([{"version": fake["offers"]["core"]}] if "core" in fake["offers"] else []))
        case ["core", "update"] if fake.get("core_half"):
            (root / "half.txt").touch()
            print("Error: could not copy file", file=sys.stderr)
            return 1
        case ["core", "update" | "download"]:
            core.write_text(option("--version"))
        case ["core", "update-db"] | ["cache", "flush"]:
            pass
        case ["plugin" | "theme" as kind, "list"]:
            print("PHP Warning: something old in x.php")
            print(json.dumps(rows(content / f"{kind}s", fake)))
        case ["plugin" | "theme" as kind, "path"]:
            print(content / f"{kind}s")
        case ["plugin" | "theme" as kind, "update", name]:
            return update(root, content / f"{kind}s" / name, fake)
        case ["db", "export", file]:
            names = fake.get("dumped", tables.read_text().split(","))
            text = "".join(f"CREATE TABLE `{name}` (id int);\n" for name in names)
            Path(file).write_text(text + ("" if fake.get("cut") else "-- Dump completed on 2026-01-01\n"))
        case ["db", "import", file]:
            if fake.get("import_fails"):
                print("ERROR 2006: MySQL server has gone away", file=sys.stderr)
                return 1
            shutil.copy(file, root / "imported.sql")
        case ["db", "tables"]:
            print(tables.read_text())
        case _:
            print(f"unknown command {arguments}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

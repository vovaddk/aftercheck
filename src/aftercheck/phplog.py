"""Find PHP errors in a page and in debug.log."""

from __future__ import annotations

import html
import re

from aftercheck.text import one_line

KINDS = r"Fatal error|Parse error|Recoverable fatal error|Compile Error|Warning|Notice|Deprecated|User \w+"
# What display_errors prints: "<b>Warning</b>:  text in <b>file</b> on line <b>7</b>", or without tags.
_ON_PAGE = re.compile(
    rf"(?:<b>)?(?:PHP )?({KINDS})(?:</b>)?:\s+(.{{1,2000}}?) in (?:<b>)?([^<>\n]{{1,500}}?\.php\S*?)(?:</b>)?"
    r"(?: on line |:)(?:<b>)?(\d+)",
    re.DOTALL,
)
_IN_LOG = re.compile(r"^\[[^\]]+\] (?:PHP )?(.*)", re.DOTALL)
_LOG_ERROR = re.compile(rf"({KINDS}):\s+(.*?)(?: in (\S.*?\.php\S*?)(?: on line |:)(\d+)|$)", re.DOTALL)


def level(error: str) -> str:
    """The rule an error belongs to."""
    kind = error.split(":", 1)[0].lower()
    if "fatal" in kind or "parse" in kind or "compile" in kind:
        return "php-fatal"
    if "notice" in kind or "deprecated" in kind:
        return "php-notice"
    return "php-warning"


def _describe(kind: str, message: str, file: str) -> str:
    # The part of the path that means the same on every server.
    file = file.replace("\\", "/")
    for marker in ("wp-content/", "wp-includes/", "wp-admin/"):
        if marker in file:
            file = marker + file.split(marker, 1)[1]
            break
    else:
        file = file.rsplit("/", 1)[-1]
    message = re.split(r"\s*(?:#0 |Stack trace:)", message)[0]
    message = re.sub(r"(?:[A-Za-z]:)?[\\/][^\s:'\"]*[\\/]", "", message)
    return one_line(f"{kind}: {message}" + (f" in {file}" if file else ""))


def in_page(body: str) -> list[str]:
    found = [_describe(kind, html.unescape(text), file) for kind, text, file, _ in _ON_PAGE.findall(body)]
    if "wp-die-message" in body and 'id="error-page"' in body and not found:
        text = re.search(r'class="wp-die-message">(.*?)</div>', body, re.DOTALL)
        plain = html.unescape(re.sub(r"<[^>]+>", " ", text.group(1))) if text else "WordPress stopped"
        found.append(one_line(f"Fatal error: {plain}"))
    return sorted(set(found))


def in_log(text: str) -> list[str]:
    """Different errors in a piece of debug.log, without WP-CLI's own."""
    entries: list[str] = []
    for line in text.splitlines():
        if re.match(r"\[\d\d-\w{3}-\d{4}", line):
            entries.append(line)
        elif entries:
            entries[-1] += "\n" + line
    found = set()
    for entry in entries:
        if "wp-cli" in entry and "phar://" in entry:
            continue
        match = _IN_LOG.match(entry)
        message = match.group(1) if match else entry
        if message.startswith("WordPress database error"):
            found.add(
                one_line(
                    "Database error: "
                    + message.removeprefix("WordPress database error").split(" made by ")[0]
                )
            )
        elif error := _LOG_ERROR.match(message):
            found.add(_describe(error.group(1), error.group(2), error.group(3) or ""))
    return sorted(found)

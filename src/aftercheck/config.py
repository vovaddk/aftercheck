"""Settings from aftercheck.toml."""

from __future__ import annotations

import hashlib
import os
import re
import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from aftercheck.errors import AftercheckError
from aftercheck.rules import RULES, Severity

# Test visits must not count as visitors, and adverts are never the same twice.
DEFAULT_BLOCK = [
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googlesyndication.com",
    "connect.facebook.net",
    "hotjar.com",
    "clarity.ms",
]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Site(Section):
    url: str
    http_user: str = ""
    http_password_env: str = ""

    @field_validator("url")
    @classmethod
    def _http_only(cls, value: str) -> str:
        if not re.match(r"https?://[^/\s?#@]+(/[^\s?#]*)?$", value):
            raise ValueError("must look like https://example.com")
        return value.rstrip("/")

    def credentials(self) -> tuple[str, str] | None:
        if not self.http_user:
            return None
        password = os.environ.get(self.http_password_env)
        if password is None:
            raise AftercheckError(
                f"the environment variable {self.http_password_env or '(no name)'} is not set"
            )
        return self.http_user, password


class Pages(Section):
    paths: list[str] = ["/"]
    sitemap: bool = True
    templates: bool = True
    max_pages: Annotated[int, Field(ge=1, le=200)] = 15
    scan_limit: Annotated[int, Field(ge=0, le=1000)] = 60
    delay_seconds: Annotated[float, Field(ge=0, le=60)] = 1.0

    @field_validator("paths")
    @classmethod
    def _site_paths(cls, value: list[str]) -> list[str]:
        for path in value:
            if not path.startswith("/") or path.startswith("//"):
                raise ValueError(f"{path!r} must start with a single /")
        return value


class Viewport(Section):
    name: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,20}$")]
    width: Annotated[int, Field(ge=200, le=4000)]
    height: Annotated[int, Field(ge=200, le=4000)]
    mobile: bool = False


class Noise(Section):
    samples: Annotated[int, Field(ge=2, le=10)] = 3
    noisy_samples: Annotated[int, Field(ge=2, le=20)] = 6
    mask: list[str] = []
    hide: list[str] = []
    freeze_time: bool = True
    settle_ms: Annotated[int, Field(ge=0, le=30000)] = 2000


class Network(Section):
    block: list[str] = DEFAULT_BLOCK
    timeout_seconds: Annotated[float, Field(gt=0, le=300)] = 30
    slow_ratio: Annotated[float, Field(ge=1)] = 1.5
    slow_ms: Annotated[float, Field(ge=0)] = 400


class Safety(Section):
    allow_writes: bool = False


class Wp(Section):
    command: Annotated[list[str], Field(min_length=1)] = ["wp"]
    path: str = ""
    ssh: str = ""
    ssh_command: Annotated[list[str], Field(min_length=1)] = ["ssh", "-o", "BatchMode=yes"]
    backup_dir: str = ""
    timeout_seconds: Annotated[float, Field(gt=0, le=3600)] = 300
    #: PHP looks for changed files every opcache.revalidate_freq seconds, 2 unless the host set it.
    code_cache_seconds: Annotated[float, Field(ge=0, le=600)] = 3

    @field_validator("ssh")
    @classmethod
    def _host_only(cls, value: str) -> str:
        # A name that starts with a dash would be read by ssh as an option.
        if value and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", value):
            raise ValueError("must be a host or user@host; put ports and keys into ~/.ssh/config")
        return value

    @model_validator(mode="after")
    def _paths(self) -> Self:
        if self.ssh:
            for name in ("path", "backup_dir"):
                if not getattr(self, name).startswith("/"):
                    raise ValueError(f"wp.{name} must be an absolute path on the server when wp.ssh is set")
        return self


ACTIONS = ("open", "fill", "select", "click", "check", "press", "see", "not_see", "see_element", "at")


class Step(Section):
    """One line of a scenario: exactly one action."""

    open: str | None = None
    fill: str | None = None
    select: str | None = None
    click: str | None = None
    check: str | None = None
    press: str | None = None
    see: str | None = None
    not_see: str | None = None
    see_element: str | None = None
    at: str | None = None
    value: str | None = Field(default=None, alias="with")
    value_env: str | None = Field(default=None, alias="with_env")

    @model_validator(mode="after")
    def _one_action(self) -> Self:
        used = [name for name in ACTIONS if getattr(self, name) is not None]
        if len(used) != 1:
            raise ValueError(f"a step needs exactly one of: {', '.join(ACTIONS)}")
        has_value = (self.value is not None) + (self.value_env is not None)
        if used[0] in ("fill", "select"):
            if has_value != 1:
                raise ValueError(f"{used[0]} needs either with or with_env")
        elif has_value:
            raise ValueError(f"{used[0]} does not take with")
        return self

    @property
    def action(self) -> str:
        return next(name for name in ACTIONS if getattr(self, name) is not None)

    @property
    def target(self) -> str:
        return str(getattr(self, self.action))

    def text(self) -> str:
        if self.value_env is not None:
            if self.value_env not in os.environ:
                raise AftercheckError(f"the environment variable {self.value_env} is not set")
            return os.environ[self.value_env]
        return self.value or ""

    def describe(self) -> str:
        return f"{self.action.replace('_', ' ')} {self.target}"


class Scenario(Section):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    writes: bool = False
    viewport: str = ""
    steps: Annotated[list[Step], Field(min_length=1)]


class Config(Section):
    site: Site
    pages: Pages = Pages()
    viewport: Annotated[list[Viewport], Field(min_length=1)] = [
        Viewport(name="desktop", width=1280, height=900),
        Viewport(name="phone", width=390, height=844, mobile=True),
    ]
    noise: Noise = Noise()
    network: Network = Network()
    safety: Safety = Safety()
    wp: Wp | None = None
    severity: dict[str, Severity | Literal["ignore"]] = {}
    scenario: list[Scenario] = []

    @model_validator(mode="after")
    def _names(self) -> Self:
        if unknown := sorted(set(self.severity) - set(RULES)):
            raise ValueError(f"unknown rule in [severity]: {', '.join(unknown)}")
        for what, names in (
            ("viewport", [v.name for v in self.viewport]),
            ("scenario", [s.name for s in self.scenario]),
        ):
            if len(names) != len(set(names)):
                raise ValueError(f"two {what}s have the same name")
        known = {v.name for v in self.viewport}
        for scenario in self.scenario:
            if scenario.viewport and scenario.viewport not in known:
                raise ValueError(f"scenario {scenario.name!r} uses an unknown viewport")
        return self

    def fingerprint(self) -> str:
        """Changes when two snapshots would no longer be taken the same way."""
        parts = (self.site.url, self.viewport, self.noise, self.network.block)
        return hashlib.sha256(repr(parts).encode()).hexdigest()[:16]


def load(path: Path) -> Config:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AftercheckError(f"{path} not found. Run `aftercheck init https://your-site` first.") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise AftercheckError(f"{path} is not valid TOML: {error}") from None
    try:
        return Config.model_validate(data)
    except ValidationError as error:
        lines = [f"{path} has mistakes:"]
        for item in error.errors():
            where = ".".join(str(part) for part in item["loc"]) or "file"
            lines.append(f"  {where}: {item['msg'].removeprefix('Value error, ')}")
        raise AftercheckError("\n".join(lines)) from None


TEMPLATE = """\
# Settings for aftercheck. Every value that is commented out shows the default.

[site]
url = "@URL@"
# For a staging site behind HTTP authentication. The password stays in the environment.
# http_user = "staging"
# http_password_env = "STAGING_PASSWORD"

[pages]
paths = ["/"]            # always checked
# sitemap = true         # look for more pages in the sitemap
# templates = true       # keep one page of every template type
# max_pages = 15
# scan_limit = 60        # sitemap pages opened to learn their template
# delay_seconds = 1.0    # pause between page loads

[noise]
# samples = 3            # loads of every page, to measure what changes by itself
# noisy_samples = 6      # loads of a page that did change by itself
# freeze_time = true     # stop the clock of the page, give printed times and dates a fixed value
mask = []                # painted over and not compared, e.g. ".advert"
hide = []                # removed before the check, e.g. "#cookie-banner"

[safety]
allow_writes = false     # true lets scenarios with `writes = true` send forms

# Needed for `update`, `rollback`, debug.log and version numbers.
# [wp]
# command = ["wp"]                      # or ["php", "/opt/wp-cli.phar"]
# path = "/var/www/example.com"
# ssh = "user@example.com"              # leave out when WordPress is on this computer
# backup_dir = "/var/backups/aftercheck"  # outside the web root; required with ssh
# code_cache_seconds = 3                # more than opcache.revalidate_freq of the site

# [severity]
# visual = "rollback"    # note, look, rollback or ignore; see `aftercheck rules`

# [[scenario]]
# name = "Contact form can be sent"
# writes = true
# steps = [
#   { open = "/contact/" },
#   { fill = "input[name=your-name]", with = "Test, please ignore" },
#   { click = "text=Send" },
#   { see = "Thank you" },
# ]
"""

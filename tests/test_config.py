from __future__ import annotations

import re
from pathlib import Path

import pytest

from aftercheck import config
from aftercheck.config import Config, Step
from aftercheck.errors import AftercheckError
from tests.conftest import settings


def write(folder: Path, text: str) -> Path:
    file = folder / "aftercheck.toml"
    file.write_text(text, encoding="utf-8")
    return file


def test_the_starter_file_is_valid(tmp_path: Path) -> None:
    text = config.TEMPLATE.replace("@URL@", "https://example.com")
    loaded = config.load(write(tmp_path, text))
    assert loaded.site.url == "https://example.com"
    assert not loaded.safety.allow_writes


def test_every_commented_example_in_the_starter_file_is_valid(tmp_path: Path) -> None:
    lines = []
    for line in config.TEMPLATE.replace("@URL@", "https://example.com").splitlines():
        bare = line.removeprefix("# ")
        is_setting = bare.startswith(("[", "steps", "  {", "]")) or " = " in bare
        lines.append(bare if line.startswith("# ") and is_setting else line)
    loaded = config.load(write(tmp_path, "\n".join(lines)))
    assert loaded.wp is not None
    assert loaded.scenario[0].writes


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[site]\nurl = 'ftp://x'", "site.url: must look like"),
        ("[site]\nurl = 'https://user:secret@x.com'", "must look like"),
        ("[site]\nurl = 'https://x.com'\n[pages]\npaths = ['//evil.com']", "must start with a single /"),
        ("[site]\nurl = 'https://x.com'\n[noise]\nsample = 3", "noise.sample: Extra inputs"),
        (
            "[site]\nurl = 'https://x.com'\n[severity]\nnonsense = 'look'",
            "unknown rule in [severity]: nonsense",
        ),
        ("[site]\nurl = 'https://x.com'\n[wp]\nssh = '-oProxyCommand=calc'", "must be a host"),
        ("[site]\nurl = 'https://x.com'\n[wp]\nssh = 'me@host'\npath = 'www'", "must be an absolute path"),
        ("[site\n", "not valid TOML"),
    ],
)
def test_mistakes_are_named(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(AftercheckError, match=re.escape(message)):
        config.load(write(tmp_path, text))


def test_a_missing_file_says_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(AftercheckError, match=r"aftercheck init"):
        config.load(tmp_path / "none.toml")


@pytest.mark.parametrize(
    "step",
    [
        {},
        {"open": "/", "click": "a"},
        {"fill": "#a"},
        {"fill": "#a", "with": "x", "with_env": "Y"},
        {"click": "a", "with": "x"},
    ],
)
def test_a_step_is_one_action(step: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r"step|need|take"):
        Step.model_validate(step)


def test_a_secret_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    step = Step.model_validate({"fill": "#password", "with_env": "SECRET_FOR_TEST"})
    with pytest.raises(AftercheckError, match="SECRET_FOR_TEST is not set"):
        step.text()
    monkeypatch.setenv("SECRET_FOR_TEST", "hush")
    assert step.text() == "hush"
    assert "hush" not in step.describe()


def test_a_missing_password_is_not_an_empty_one(monkeypatch: pytest.MonkeyPatch) -> None:
    site = config.Site(url="https://x.com", http_user="me", http_password_env="NOT_SET_FOR_TEST")
    with pytest.raises(AftercheckError, match="NOT_SET_FOR_TEST is not set"):
        site.credentials()
    monkeypatch.setenv("NOT_SET_FOR_TEST", "x")
    assert site.credentials() == ("me", "x")


def test_the_fingerprint_follows_what_changes_the_pictures() -> None:
    base = settings()
    assert base.fingerprint() == settings(severity={"visual": "rollback"}).fingerprint()
    assert base.fingerprint() != settings(noise={"mask": [".ad"]}).fingerprint()
    assert isinstance(base, Config)

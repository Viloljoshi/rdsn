"""Tests for `rshield profiles add` — local-only profile creation.

Drives the Typer app headlessly with --no-edit (so the interactive editor is
skipped) and asserts the on-disk profiles.toml gains the new profile.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from radiantshield_cli.__main__ import app
from radiantshield_cli.profiles import load_profiles

runner = CliRunner()


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("RS_HOME", str(tmp_path))
    return tmp_path


def test_add_creates_profile(home: Path) -> None:
    result = runner.invoke(
        app, ["profiles", "add", "MyVendor", "--base", "ai_friendly", "--no-edit"]
    )
    assert result.exit_code == 0, result.output
    ps = load_profiles(home / "profiles.toml")
    assert "MyVendor" in ps.profiles
    assert ps.profiles["MyVendor"].base_profile == "ai_friendly"
    assert ps.profiles["MyVendor"].tag_actions == {}


def test_add_default_sets_default(home: Path) -> None:
    runner.invoke(app, ["profiles", "add", "Research", "--base", "research", "--default", "--no-edit"])
    ps = load_profiles(home / "profiles.toml")
    assert ps.default_name == "Research"


def test_add_duplicate_rejected(home: Path) -> None:
    runner.invoke(app, ["profiles", "add", "Dup", "--no-edit"])
    result = runner.invoke(app, ["profiles", "add", "Dup", "--no-edit"])
    assert result.exit_code != 0
    assert "already exists" in result.output


def test_add_invalid_base_rejected(home: Path) -> None:
    result = runner.invoke(app, ["profiles", "add", "Foo", "--base", "nope", "--no-edit"])
    assert result.exit_code != 0
    assert "invalid base" in result.output
    assert not (home / "profiles.toml").exists()


def test_add_defaults_to_strict_base(home: Path) -> None:
    runner.invoke(app, ["profiles", "add", "Plain", "--no-edit"])
    ps = load_profiles(home / "profiles.toml")
    assert ps.profiles["Plain"].base_profile == "strict"

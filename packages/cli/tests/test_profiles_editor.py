"""Tests for the local profile store + the interactive TUI editor.

The editor is a Textual app; we drive it headlessly with its pilot harness and
assert the on-disk profiles.toml round-trips. No real terminal is needed.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from radiantshield_cli.profile_editor import ProfileEditor
from radiantshield_cli.profiles import load_profiles, save_profiles

_SEED = """default = "Strict"

[profiles.AI-Friendly]
base_profile = "ai_friendly"
[profiles.AI-Friendly.tag_actions]
"00100040" = "remove"
"00101010" = "keep"
"00101020" = "keep"
"00101030" = "keep"

[profiles.Strict]
base_profile = "strict"
[profiles.Strict.tag_actions]
"00100040" = "remove"
"00080020" = "remove"
"""


@pytest.fixture()
def profiles_path(tmp_path: Path) -> Path:
    p = tmp_path / "profiles.toml"
    p.write_text(_SEED)
    return p


def test_save_profiles_round_trips(profiles_path: Path) -> None:
    ps = load_profiles(profiles_path)
    ps.profiles["Strict"].tag_actions["00080020"] = "offset"
    save_profiles(profiles_path, ps)

    reloaded = load_profiles(profiles_path)
    assert reloaded.profiles["Strict"].tag_actions["00080020"] == "offset"
    # untouched profiles survive
    assert reloaded.profiles["AI-Friendly"].tag_actions["00101010"] == "keep"
    # tag keys are sorted for a stable diff
    raw = tomllib.loads(profiles_path.read_text())
    keys = list(raw["profiles"]["Strict"]["tag_actions"])
    assert keys == sorted(keys)


async def test_editor_edit_and_save(profiles_path: Path) -> None:
    ps = load_profiles(profiles_path)
    app = ProfileEditor(profiles_path, ps, "AI-Friendly")
    async with app.run_test() as pilot:
        await pilot.press("k")  # first row (sorted: 00100040 PatientSex) -> keep
        await pilot.press("ctrl+s")
        await pilot.pause()
        app.exit()

    raw = tomllib.loads(profiles_path.read_text())
    af = raw["profiles"]["AI-Friendly"]["tag_actions"]
    assert af["00100040"] == "keep"
    # all four demographics now 'keep' → 113108 would assert
    assert all(af[t] == "keep" for t in ("00101010", "00101020", "00101030", "00100040"))
    # sibling profile is untouched
    assert raw["profiles"]["Strict"]["tag_actions"]["00100040"] == "remove"


async def test_editor_set_default(profiles_path: Path) -> None:
    ps = load_profiles(profiles_path)
    app = ProfileEditor(profiles_path, ps, "AI-Friendly")
    async with app.run_test() as pilot:
        await pilot.press("d")  # make AI-Friendly the applied default
        await pilot.press("ctrl+s")
        await pilot.pause()
        app.exit()

    assert tomllib.loads(profiles_path.read_text())["default"] == "AI-Friendly"


async def test_editor_quit_without_save_is_noop(profiles_path: Path) -> None:
    before = profiles_path.read_text()
    ps = load_profiles(profiles_path)
    app = ProfileEditor(profiles_path, ps, "Strict")
    async with app.run_test() as pilot:
        await pilot.press("o")  # change an action but do NOT save
        await pilot.press("q")  # first q arms (dirty) — does not exit
        await pilot.press("q")  # second q discards + exits
        await pilot.pause()

    assert profiles_path.read_text() == before, "quit-without-save must not write"

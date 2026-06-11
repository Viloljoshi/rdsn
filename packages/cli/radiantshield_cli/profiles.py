"""Anonymisation profiles carried by the edge package.

The platform's config form defines one or more profiles (a ``base_profile`` plus
a per-DICOM-tag ``tag_actions`` map). The package builder bakes them into
``~/.radiantshield/profiles.toml``; the edge applies the configured default to
every study — no DB lookup, no network. Shape mirrors the platform's
``anon_profiles`` rows so the same ``anonymise()`` call works.

profiles.toml::

    default = "ai_friendly"

    [profiles.strict]
    base_profile = "strict"

    [profiles.ai_friendly]
    base_profile = "ai_friendly"
    [profiles.ai_friendly.tag_actions]
    "00080020" = "offset"   # StudyDate
    "00100040" = "keep"     # PatientSex
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w


@dataclass(slots=True)
class Profile:
    name: str
    base_profile: str | None = None
    # hex-tag (lowercase) → action: keep | remove | replace | offset
    tag_actions: dict[str, str] = field(default_factory=dict)


# Safe default when no profiles.toml is present: full Safe-Harbor strip.
_STRICT = Profile(name="strict", base_profile="strict", tag_actions={})


@dataclass(slots=True)
class ProfileSet:
    profiles: dict[str, Profile]
    default_name: str

    def default(self) -> Profile:
        return self.profiles.get(self.default_name, _STRICT)

    def get(self, name: str) -> Profile:
        return self.profiles[name]


def load_profiles(path: Path) -> ProfileSet:
    """Load profiles from ``profiles.toml``; fall back to Strict if absent."""
    if not path.is_file():
        return ProfileSet({"strict": _STRICT}, "strict")

    with path.open("rb") as fh:
        data = tomllib.load(fh)

    profiles: dict[str, Profile] = {}
    for name, body in (data.get("profiles") or {}).items():
        actions = {str(k).lower(): str(v) for k, v in (body.get("tag_actions") or {}).items()}
        profiles[name] = Profile(
            name=name,
            base_profile=body.get("base_profile"),
            tag_actions=actions,
        )

    if not profiles:
        return ProfileSet({"strict": _STRICT}, "strict")

    default_name = data.get("default") or next(iter(profiles))
    if default_name not in profiles:
        default_name = next(iter(profiles))
    return ProfileSet(profiles, default_name)


def save_profiles(path: Path, ps: ProfileSet) -> None:
    """Write a ``ProfileSet`` back to ``profiles.toml`` (round-trips ``load_profiles``).

    Used by the interactive editor (`rshield profiles edit`). Tag actions are sorted
    for a stable, diff-friendly file. Editing here changes only THIS edge — the
    platform's record of the profile is not updated (documented drift).
    """
    doc = {
        "default": ps.default_name,
        "profiles": {
            name: {
                "base_profile": p.base_profile or "strict",
                "tag_actions": {k: p.tag_actions[k] for k in sorted(p.tag_actions)},
            }
            for name, p in ps.profiles.items()
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        tomli_w.dump(doc, fh)

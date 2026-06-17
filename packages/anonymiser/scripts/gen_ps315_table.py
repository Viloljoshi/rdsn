"""Generate ``radiantshield_anonymiser/ps315_table.py`` from DICOM PS3.15 Table E.1-1.

Source of truth: the machine-encoded 2024b edition of Table E.1-1 as published by
KitwareMedical/dicom-anonymizer (action groups D/Z/X/U + the conditional groups).
We transform it into a single ``PS315_TABLE`` mapping that the anonymiser, the
gateway API, and (via that API) the dashboard all consume — so the ~500-attribute
list is never hand-maintained or duplicated across languages.

Run:
    # 1. fetch the upstream table (pinned edition)
    gh api "repos/KitwareMedical/dicom-anonymizer/contents/\
dicomanonymizer/dicom_anonymization_databases/dicomfields_2024b.py?ref=master" \
        --jq '.content' | base64 -d > /tmp/dicomfields_2024b.py
    # 2. regenerate
    uv run python packages/anonymiser/scripts/gen_ps315_table.py /tmp/dicomfields_2024b.py

The emitted module is committed; this script only needs re-running when adopting a
newer DICOM edition.

Action codes (PS3.15 E.1-1 semantics, simplified to our engine's vocabulary):
    X  -> remove        delete the attribute entirely
    Z  -> blank         replace with a zero-length / empty value
    D  -> dummy         replace with a non-zero VR-appropriate dummy
    U  -> remap_uid     replace UID with a consistently remapped one

Conditional groups carry BOTH a default action and the action taken when a
retain option is active; we record the default (the stricter action) plus the
retain-option flag that downgrades it, so the engine can honour retain options.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from pydicom.datadict import keyword_for_tag

# Group name -> (default_action, retain_option_that_changes_it_or_None)
# Default action is what happens under the plain Basic Profile (no options).
_GROUP_ACTION = {
    "D_TAGS": ("dummy", None),
    "Z_TAGS": ("blank", None),
    "X_TAGS": ("remove", None),
    "U_TAGS": ("remap_uid", None),
    # Conditional groups: default is the FIRST letter's action; a retain option
    # softens it. We tag them so the engine knows they're option-sensitive.
    "Z_D_TAGS": ("blank", "conditional"),
    "X_Z_TAGS": ("remove", "conditional"),
    "X_D_TAGS": ("remove", "conditional"),
    "X_Z_D_TAGS": ("remove", "conditional"),
    "X_Z_U_STAR_TAGS": ("remove", "conditional"),
}

# Precedence when a tag appears in more than one group (rare): most-specific /
# strongest data-preserving action wins so we never under-remove. remap_uid and
# dummy preserve structure; remove is the safety floor.
_ACTION_PRECEDENCE = {"remap_uid": 4, "dummy": 3, "blank": 2, "remove": 1}


def _load(src: Path):
    spec = importlib.util.spec_from_file_location("df2024b", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> None:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/dicomfields_2024b.py")
    mod = _load(src)

    # tag_hex -> dict(action, group, conditional, keyword)
    # Repeating-group ranges (4-tuples: group, elem, group_mask, elem_mask) — e.g.
    # the 50xx Curve Data and 60xx Overlay groups — are recorded separately with a
    # mask so the engine can match a whole family of tags, not a single element.
    table: dict[str, dict] = {}
    ranges: list[dict] = []
    for group, (action, retain) in _GROUP_ACTION.items():
        for entry in getattr(mod, group, []):
            if len(entry) == 4:  # repeating-group range spec
                g, e, gmask, emask = entry
                ranges.append({
                    "group": g, "elem": e, "group_mask": gmask, "elem_mask": emask,
                    "action": action, "keyword": keyword_for_tag((g, e)) or "",
                })
                continue
            g, e = entry
            hex_id = f"{g:04x}{e:04x}"
            kw = keyword_for_tag((g, e)) or ""
            prev = table.get(hex_id)
            if prev and _ACTION_PRECEDENCE[prev["action"]] >= _ACTION_PRECEDENCE[action]:
                # keep the stronger-preserving existing action, but note membership
                prev["groups"].append(group)
                continue
            table[hex_id] = {
                "action": action,
                "conditional": retain == "conditional",
                "keyword": kw,
                "groups": (prev["groups"] + [group]) if prev else [group],
            }

    out = Path(__file__).resolve().parents[1] / "radiantshield_anonymiser" / "ps315_table.py"
    lines = [
        '"""PS3.15 Table E.1-1 (DICOM 2024b) — GENERATED, do not edit by hand.',
        "",
        "Regenerate with packages/anonymiser/scripts/gen_ps315_table.py.",
        "Each entry: hex tag -> {action, keyword, conditional}.",
        "action ∈ {remove, blank, dummy, remap_uid}.  conditional=True means a",
        "retain option may soften the action (handled in anonymise.py).",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "# hex(ggggeeee) -> action/keyword/conditional",
        "PS315_TABLE: dict[str, dict] = {",
    ]
    for hex_id in sorted(table):
        e = table[hex_id]
        kw = e["keyword"].replace('"', "")
        lines.append(
            f'    "{hex_id}": {{"action": "{e["action"]}", '
            f'"keyword": "{kw}", "conditional": {e["conditional"]}}},'
        )
    lines.append("}")
    lines.append("")
    lines.append("# Repeating-group ranges (e.g. 50xx Curve Data, 60xx Overlays).")
    lines.append("# Match when (tag.group & group_mask, tag.element & elem_mask) == (group, elem).")
    lines.append("PS315_RANGES: list[dict] = [")
    for r in sorted(ranges, key=lambda r: (r["group"], r["elem"])):
        kw = r["keyword"].replace('"', "")
        lines.append(
            f'    {{"group": 0x{r["group"]:04x}, "elem": 0x{r["elem"]:04x}, '
            f'"group_mask": 0x{r["group_mask"]:04x}, "elem_mask": 0x{r["elem_mask"]:04x}, '
            f'"action": "{r["action"]}", "keyword": "{kw}"}},'
        )
    lines.append("]")
    lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")

    # Also emit a language-neutral JSON the gateway serves to the dashboard, so the
    # ~600-tag table is never re-typed in TypeScript. Kept in the anonymiser package
    # (the source of truth); the gateway reads it at startup.
    import json

    json_rows = [
        {"tag": h, "keyword": table[h]["keyword"], "action": table[h]["action"],
         "conditional": table[h]["conditional"]}
        for h in sorted(table)
    ]
    payload = json.dumps({"version": "2024b", "tags": json_rows}, indent=0)
    json_out = out.parent / "ps315_table.json"
    json_out.write_text(payload, "utf-8")
    # Mirror into the gateway's static data dir (the gateway has no pydicom dep, so
    # it serves this JSON rather than importing the table). Written from the same
    # source so the two copies can never drift.
    repo_root = Path(__file__).resolve().parents[3]
    gw_copy = repo_root / "services" / "gateway" / "app" / "data" / "ps315_table.json"
    if gw_copy.parent.exists():
        gw_copy.write_text(payload, "utf-8")

    # Summary
    from collections import Counter

    c = Counter(v["action"] for v in table.values())
    print(f"wrote {out} and {json_out} — {len(table)} tags")
    for a, n in c.most_common():
        print(f"  {a:10} {n}")


if __name__ == "__main__":
    main()

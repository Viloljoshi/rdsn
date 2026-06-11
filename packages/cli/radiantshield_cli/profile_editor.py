"""Interactive TUI editor for an anonymisation profile's per-tag rules.

`rshield profiles edit <name>` opens this full-screen Textual app: a scrollable
table of every DICOM tag in the profile with its keyword and current action.
Move with ↑/↓, change the action with the spacebar (cycles) or k/r/p/o, mark the
profile as the applied default with `d`, and save with Ctrl+S.

It edits ``~/.radiantshield/profiles.toml`` on THIS box only — the platform's
record of the profile is not touched (documented drift; the dashboard remains the
source of truth for newly-generated packages).
"""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Static

from .profiles import ProfileSet, save_profiles

_ACTIONS = ["keep", "remove", "replace", "offset"]
_ACTION_COLOR = {"keep": "green", "remove": "red", "replace": "yellow", "offset": "cyan"}

# Patient-characteristics tags — all four must be 'keep' for PS3.15 113108
# (Retain Patient Characteristics) to be asserted. Mirrors the anonymiser lib.
_DEMO_TAGS = ("00101010", "00101020", "00101030", "00100040")


def _keyword(tag_hex: str) -> str:
    try:
        from pydicom.datadict import keyword_for_tag

        return keyword_for_tag(int(tag_hex, 16)) or "—"
    except Exception:
        return "—"


def _action_cell(action: str) -> Text:
    return Text(action, style=_ACTION_COLOR.get(action, "white"))


class ProfileEditor(App):
    """Full-screen editor for one profile's tag_actions."""

    CSS = """
    Screen { layout: vertical; }
    #status { height: auto; padding: 0 1; background: $panel; color: $text; }
    DataTable { height: 1fr; }
    """

    BINDINGS = [
        Binding("space", "cycle", "Cycle action"),
        Binding("k", "set('keep')", "keep"),
        Binding("r", "set('remove')", "remove"),
        Binding("p", "set('replace')", "replace"),
        Binding("o", "set('offset')", "offset"),
        Binding("d", "make_default", "Set as default"),
        Binding("ctrl+s", "save", "Save"),
        Binding("q", "quit_check", "Quit"),
    ]

    def __init__(self, path: Path, profile_set: ProfileSet, name: str) -> None:
        super().__init__()
        self.path = path
        self.profile_set = profile_set
        self.profile_name = name
        self.profile = profile_set.profiles[name]
        # working copy — only written to the profile on save
        self.actions: dict[str, str] = dict(self.profile.tag_actions)
        self.tags: list[str] = sorted(self.actions)
        self.default_name = profile_set.default_name
        self.dirty = False
        self._quit_armed = False
        self.title = f"RadiantShield · edit profile '{name}'"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("Tag", key="tag", width=10)
        table.add_column("Keyword", key="kw", width=36)
        table.add_column("Action", key="action", width=10)
        if not self.tags:
            table.add_row("—", "(profile has no explicit tag rules)", "", key="__empty__")
        for tag in self.tags:
            table.add_row(tag, _keyword(tag), _action_cell(self.actions[tag]), key=tag)
        table.focus()
        self._refresh_status()

    # ── helpers ──────────────────────────────────────────────────────────────
    def _current_tag(self) -> str | None:
        if not self.tags:
            return None
        table = self.query_one(DataTable)
        idx = table.cursor_row
        if idx is None or idx < 0 or idx >= len(self.tags):
            return None
        return self.tags[idx]

    def _apply(self, tag: str, action: str) -> None:
        if self.actions.get(tag) == action:
            return
        self.actions[tag] = action
        self.query_one(DataTable).update_cell(tag, "action", _action_cell(action))
        self.dirty = True
        self._quit_armed = False
        self._refresh_status()

    def _refresh_status(self) -> None:
        base = self.profile.base_profile or "strict"
        is_default = self.default_name == self.profile_name
        dot = "●" if self.dirty else "○"

        # 113108 compliance check — only meaningful when the base advertises it.
        demo_all_keep = all(self.actions.get(t) == "keep" for t in _DEMO_TAGS)
        if base in ("ai_friendly", "research"):
            if demo_all_keep:
                comp = "[green]✓ 113108 Retain Patient Characteristics asserted[/]"
            else:
                missing = [t for t in _DEMO_TAGS if self.actions.get(t) != "keep"]
                comp = (
                    f"[yellow]⚠ 113108 NOT asserted — {len(missing)} demographic "
                    f"tag(s) not 'keep' ({', '.join(_keyword(t) for t in missing)})[/]"
                )
        else:
            comp = "[dim]base 'strict' — full Safe-Harbor removal[/]"

        default_line = (
            "[green]applied to every study[/]"
            if is_default
            else f"[dim]not default (current: {self.default_name}) — press 'd' to apply[/]"
        )
        saved = "[yellow]unsaved changes — Ctrl+S to save[/]" if self.dirty else "[green]saved[/]"
        self.query_one("#status", Static).update(
            f"{dot} [bold]{self.profile_name}[/] (base: {base})   {default_line}\n"
            f"{comp}\n"
            f"{saved}   "
            "[dim]↑/↓ move · space cycle · k/r/p/o set · d default · Ctrl+S save · q quit[/]"
        )

    # ── actions ──────────────────────────────────────────────────────────────
    def action_cycle(self) -> None:
        tag = self._current_tag()
        if tag is None:
            return
        nxt = _ACTIONS[(_ACTIONS.index(self.actions[tag]) + 1) % len(_ACTIONS)]
        self._apply(tag, nxt)

    def action_set(self, action: str) -> None:
        tag = self._current_tag()
        if tag is not None:
            self._apply(tag, action)

    def action_make_default(self) -> None:
        if self.default_name != self.profile_name:
            self.default_name = self.profile_name
            self.dirty = True
            self._quit_armed = False
            self.notify(f"'{self.profile_name}' will become the applied default on save.")
            self._refresh_status()

    def action_save(self) -> None:
        self.profile.tag_actions = dict(self.actions)
        self.profile_set.default_name = self.default_name
        save_profiles(self.path, self.profile_set)
        self.dirty = False
        self._quit_armed = False
        self._refresh_status()
        self.notify(f"Saved → {self.path}")

    def action_quit_check(self) -> None:
        if self.dirty and not self._quit_armed:
            self._quit_armed = True
            self.notify("Unsaved changes — Ctrl+S to save, or press q again to discard.")
            return
        self.exit()


def run_editor(path: Path, profile_set: ProfileSet, name: str) -> None:
    ProfileEditor(path, profile_set, name).run()

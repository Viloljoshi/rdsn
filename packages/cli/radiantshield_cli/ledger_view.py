"""Local PHI-ledger viewer — formatting + interactive browse for `rshield ledger`.

Renders, per anonymised study, the **original PHI** and what each field was
anonymised to. This reads the edge's encrypted local ledger and exists ONLY in
the CLI — this mapping never goes to the platform.
"""

from __future__ import annotations

from rich.table import Table
from rich.text import Text

from .ledger import LedgerRow
from .profiles import Profile

# Headline PHI fields shown first; everything else follows alphabetically.
_PRIORITY = [
    "PatientName", "PatientID", "PatientBirthDate", "PatientSex", "PatientAge",
    "AccessionNumber", "StudyInstanceUID", "StudyDate", "StudyTime",
    "ReferringPhysicianName", "InstitutionName",
]
_ACTION_STYLE = {
    "removed": "red", "kept": "green", "replaced": "yellow", "date-shifted": "cyan",
    "blanked": "red", "dummied": "yellow", "re-mapped UID": "cyan",
}


def short(alias_id: str) -> str:
    return alias_id[:8]


_UNREADABLE = "⚠ unreadable"


def patient_name(row: LedgerRow) -> str:
    if not row.readable:
        return _UNREADABLE
    return str(row.phi.get("PatientName") or "—")


def patient_id(row: LedgerRow) -> str:
    return "—" if not row.readable else str(row.phi.get("PatientID") or "—")


def accession(row: LedgerRow) -> str:
    return "—" if not row.readable else str(row.phi.get("AccessionNumber") or "—")


def when(row: LedgerRow) -> str:
    return (row.created_at or "")[:19].replace("T", " ")


def matches(row: LedgerRow, term: str) -> bool:
    """Case-insensitive search across patient name / id / accession / alias."""
    t = term.lower()
    if not row.readable:
        return t in row.alias_id.lower()
    return any(t in (s or "").lower() for s in (
        row.alias_id, patient_name(row), patient_id(row), accession(row)
    ))


def _action_for(keyword: str, profile: Profile) -> str:
    from pydicom.datadict import tag_for_keyword

    tag = tag_for_keyword(keyword)
    if tag is not None:
        return profile.tag_actions.get(f"{int(tag):08x}", "")
    key = keyword.lower()
    if len(key) == 8 and all(c in "0123456789abcdef" for c in key):
        return profile.tag_actions.get(key, "")
    return ""


def _ps315_baseline_action(keyword: str) -> str:
    """The PS3.15 default action for a keyword when no profile override applies
    (remove / blank / dummy / remap_uid), or 'remove' if not resolvable."""
    from pydicom.datadict import tag_for_keyword
    from pydicom.tag import Tag

    from radiantshield_anonymiser.tags import ps315_action_for

    tag_int = tag_for_keyword(keyword)
    if tag_int is None:
        return "remove"
    return ps315_action_for(Tag(tag_int)) or "remove"


def _after_label(keyword: str, row: LedgerRow, profile: Profile) -> str:
    if keyword == "StudyInstanceUID":
        return row.alias_study_uid or "(regenerated)"
    # Profile override wins; otherwise fall back to the tag's PS3.15 baseline action.
    action = _action_for(keyword, profile) or _ps315_baseline_action(keyword)
    return {
        "remove": "removed", "keep": "kept", "replace": "replaced", "offset": "date-shifted",
        "blank": "blanked", "dummy": "dummied", "remap_uid": "re-mapped UID",
    }.get(action, action)


def mapping_rows(row: LedgerRow, profile: Profile) -> list[tuple[str, str, str]]:
    """``(field, original value, anonymised-to)`` — priority fields first."""
    if not row.readable:
        return []
    present = list(row.phi.keys())
    ordered = [k for k in _PRIORITY if k in row.phi] + sorted(
        k for k in present if k not in _PRIORITY
    )
    return [(k, str(row.phi.get(k, "")), _after_label(k, row, profile)) for k in ordered]


# ── Rich renderers (used by `ledger list` / `ledger show`) ─────────────────────

def render_list(rows: list[LedgerRow], total: int, shown_label: str) -> Table:
    t = Table(title=f"Local PHI ledger — {shown_label} of {total} studies")
    t.add_column("#", justify="right", style="dim")
    t.add_column("Alias", style="bold")
    t.add_column("Patient (original)")
    t.add_column("Patient ID")
    t.add_column("Accession")
    t.add_column("Anonymised at")
    for i, r in enumerate(rows, 1):
        t.add_row(str(i), short(r.alias_id), patient_name(r), patient_id(r), accession(r), when(r))
    return t


def render_show(row: LedgerRow, profile: Profile) -> tuple[Text, Table]:
    header = Text.assemble(
        ("Study ", "bold"), (short(row.alias_id), "bold cyan"),
        (f"   alias_id={row.alias_id}\n", "dim"),
        ("Anonymised at ", "dim"), (when(row), ""),
        ("   ·   profile ", "dim"), (profile.name, ""),
    )
    t = Table(title="Original  →  Anonymised")
    t.add_column("DICOM field", style="bold")
    t.add_column("Original (PHI)", overflow="fold")
    t.add_column("Anonymised to", overflow="fold")
    if not row.readable:
        t.add_row("[red]⚠ unreadable[/]", "[dim]encrypted with a different/rotated key[/]", "—")
        return header, t
    for field, orig, after in mapping_rows(row, profile):
        if field == "StudyInstanceUID":
            after_cell = f"[cyan]{after}[/]"
        elif after in _ACTION_STYLE:
            after_cell = f"[{_ACTION_STYLE[after]}]{after}[/]"
        else:
            after_cell = after
        t.add_row(field, orig or "[dim](empty)[/]", after_cell)
    return header, t


# ── Textual interactive browser (`ledger browse`) ──────────────────────────────

def run_browser(cfg, limit: int, led) -> None:
    """Render the interactive browser. ``led`` is an already-opened Ledger (so the
    passphrase is prompted once, by the caller, and errors are handled there)."""
    from .profiles import load_profiles

    rows = led.recent(limit=limit)
    total = led.count()
    profile = load_profiles(cfg.profiles_path).default()
    _LedgerBrowser(rows, total, limit, profile).run()


def _build_browser_classes():
    """Import Textual lazily so non-browse commands don't pay the import cost."""
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.containers import VerticalScroll
    from textual.screen import ModalScreen
    from textual.widgets import DataTable, Footer, Header, Input, Static

    class Detail(ModalScreen):
        BINDINGS = [Binding("escape", "dismiss", "Close"), Binding("q", "dismiss", "Close")]
        CSS = "Detail { align: center middle; } #box { width: 90%; height: 90%; border: round $accent; padding: 1; }"

        def __init__(self, row, profile):
            super().__init__()
            self._row, self._profile = row, profile

        def compose(self):
            header, table = render_show(self._row, self._profile)
            with VerticalScroll(id="box"):
                yield Static(header)
                yield Static(table)
                yield Static("[dim]Esc / q to close[/]")

    class LedgerBrowser(App):
        CSS = "#filter { dock: top; } DataTable { height: 1fr; }"
        BINDINGS = [
            Binding("/", "focus_filter", "Filter"),
            Binding("enter", "open", "View study"),
            Binding("q", "quit", "Quit"),
        ]

        def __init__(self, rows, total, limit, profile):
            super().__init__()
            self.all_rows = rows
            self.total = total
            self.limit = limit
            self.profile = profile
            self.view: list = list(rows)
            self.title = "RadiantShield · local PHI ledger"

        def compose(self) -> ComposeResult:
            yield Header(show_clock=False)
            yield Input(placeholder="filter: patient / id / accession / alias …", id="filter")
            yield DataTable(cursor_type="row", zebra_stripes=True)
            yield Footer()

        def on_mount(self) -> None:
            t = self.query_one(DataTable)
            t.add_columns("Alias", "Patient (original)", "Patient ID", "Accession", "Anonymised at")
            self._fill()
            t.focus()

        def _fill(self) -> None:
            t = self.query_one(DataTable)
            t.clear()
            for r in self.view:
                t.add_row(short(r.alias_id), patient_name(r), patient_id(r), accession(r), when(r), key=r.alias_id)
            shown = f"{len(self.view)}" + (f" (of {self.total}, showing newest {self.limit})" if self.total > self.limit else "")
            self.sub_title = f"{shown} studies"

        def on_input_changed(self, event: Input.Changed) -> None:
            term = event.value.strip()
            self.view = [r for r in self.all_rows if not term or matches(r, term)]
            self._fill()

        def action_focus_filter(self) -> None:
            self.query_one(Input).focus()

        def action_open(self) -> None:
            t = self.query_one(DataTable)
            if t.cursor_row is None or not self.view:
                return
            row = self.view[t.cursor_row] if t.cursor_row < len(self.view) else None
            if row is not None:
                self.push_screen(Detail(row, self.profile))

        def on_data_table_row_selected(self, event) -> None:
            self.action_open()

    return LedgerBrowser


def _LedgerBrowser(rows, total, limit, profile):  # noqa: N802 — factory alias
    cls = _build_browser_classes()
    return cls(rows, total, limit, profile)

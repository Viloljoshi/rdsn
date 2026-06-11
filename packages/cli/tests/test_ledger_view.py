"""Tests for the local PHI-ledger viewer (`rshield ledger ...`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from radiantshield_cli import ledger_view as lv
from radiantshield_cli.ledger import Ledger
from radiantshield_cli.profiles import Profile

KEY_A = b"A" * 32
KEY_B = b"B" * 32

_A = "aaaa1111-0000-0000-0000-000000000001"
_B = "bbbb2222-0000-0000-0000-000000000002"
_C = "cccc3333-0000-0000-0000-000000000003"


def _seed(tmp_path: Path, key: bytes = KEY_A) -> Ledger:
    led = Ledger(tmp_path / "ledger.db", key)
    led.store(_A, "org", {"PatientName": "Alice^A", "PatientID": "P1",
                          "StudyInstanceUID": "1.2.3"}, alias_study_uid="9.9.1")
    led.store(_B, "org", {"PatientName": "Bob^B", "PatientID": "P2",
                          "AccessionNumber": "ACC42"}, alias_study_uid="9.9.2")
    led.store(_C, "org", {"PatientName": "Carol^C", "PatientID": "P3"}, alias_study_uid="9.9.3")
    return led


def test_recent_and_count(tmp_path):
    led = _seed(tmp_path)
    assert led.count() == 3
    rows = led.recent(limit=2)
    assert len(rows) == 2
    assert all(r.readable for r in rows)
    assert {r.alias_id for r in led.recent(limit=10)} == {_A, _B, _C}


def test_get_by_prefix(tmp_path):
    led = _seed(tmp_path)
    assert led.get_by_prefix(_A).phi["PatientName"] == "Alice^A"   # full id
    assert led.get_by_prefix("bbbb2222").phi["PatientID"] == "P2"   # short prefix
    assert led.get_by_prefix("zzzz") is None                        # missing
    with pytest.raises(ValueError):
        led.get_by_prefix("")                                       # matches all → ambiguous


def test_search_matches(tmp_path):
    led = _seed(tmp_path)
    rows = list(led.iter_all())
    assert [r for r in rows if lv.matches(r, "acc42")][0].alias_id == _B  # by accession
    assert [r for r in rows if lv.matches(r, "carol")][0].alias_id == _C  # by name
    assert [r for r in rows if lv.matches(r, "aaaa11")][0].alias_id == _A  # by alias


def test_mapping_rows_before_after(tmp_path):
    led = _seed(tmp_path)
    row = led.get_by_prefix(_A)
    profile = Profile(name="p", base_profile="strict", tag_actions={
        "00100010": "remove",  # PatientName
        "00100040": "keep",    # PatientSex (not present here, ignored)
    })
    rows = lv.mapping_rows(row, profile)
    by_field = {f: (orig, after) for f, orig, after in rows}
    assert by_field["PatientName"] == ("Alice^A", "removed")
    # StudyInstanceUID maps to the recorded alias_study_uid (the real before→after)
    assert by_field["StudyInstanceUID"] == ("1.2.3", "9.9.1")


def test_unreadable_row_tolerated(tmp_path):
    _seed(tmp_path, key=KEY_A)
    # Reopen with the WRONG key — rows must surface as unreadable, not crash.
    other = Ledger(tmp_path / "ledger.db", KEY_B)
    rows = other.recent(limit=10)
    assert len(rows) == 3
    assert all(not r.readable for r in rows)
    assert lv.patient_name(rows[0]) == "⚠ unreadable"
    # rendering must not raise
    lv.render_list(rows, 3, "all 3")
    lv.render_show(rows[0], Profile(name="p", base_profile="strict"))


async def test_browser_filter_and_open(tmp_path):
    led = _seed(tmp_path)
    rows = led.recent(limit=10)
    profile = Profile(name="p", base_profile="strict")
    app = lv._LedgerBrowser(rows, total=3, limit=10, profile=profile)
    async with app.run_test() as pilot:
        # filter to just Bob
        app.query_one("#filter").value = "bob"
        await pilot.pause()
        assert len(app.view) == 1 and app.view[0].alias_id == _B
        # clear filter → all 3 again
        app.query_one("#filter").value = ""
        await pilot.pause()
        assert len(app.view) == 3
        app.exit()

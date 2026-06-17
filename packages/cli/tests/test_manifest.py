"""Manifest: lifecycle, replay-on-resume, crash tolerance, summary."""

from radiantshield_cli.manifest import Manifest


def test_add_and_state_transitions(tmp_path):
    m = Manifest.create(tmp_path, kind="import", job_id="j1")
    m.add("study-a", meta={"files": 2})
    m.add("study-b")
    m.set_state("study-a", "sent")
    m.set_state("study-a", "confirmed", bump_attempt=True)
    assert m.is_confirmed("study-a")
    assert not m.is_confirmed("study-b")
    assert m.summary() == {"confirmed": 1, "pending": 1}
    m.close()


def test_add_is_idempotent(tmp_path):
    m = Manifest.create(tmp_path, kind="import", job_id="j2")
    first = m.add("x", meta={"files": 1})
    again = m.add("x", meta={"files": 99})
    assert first is again
    assert again.meta == {"files": 1}  # original meta preserved
    m.close()


def test_resume_replays_latest_state(tmp_path):
    m = Manifest.create(tmp_path, kind="import", job_id="job")
    for key in ("a", "b", "c"):
        m.add(key)
    m.set_state("a", "confirmed")
    m.set_state("b", "failed", error="boom")
    m.close()

    reopened = Manifest.open(tmp_path, "job")
    assert reopened.kind == "import"
    assert reopened.is_confirmed("a")
    pending_keys = {it.key for it in reopened.pending()}
    assert pending_keys == {"b", "c"}  # confirmed 'a' excluded
    b = next(it for it in reopened.items() if it.key == "b")
    assert b.state == "failed" and b.error == "boom"
    reopened.close()


def test_resume_tolerates_truncated_trailing_line(tmp_path):
    m = Manifest.create(tmp_path, kind="import", job_id="job")
    m.add("a")
    m.set_state("a", "confirmed")
    m.close()
    # Simulate a crash mid-write: append a partial JSON line.
    with (tmp_path / "job" / "manifest.jsonl").open("a", encoding="utf-8") as fh:
        fh.write('{"key": "b", "state": "se')  # no newline, invalid JSON

    reopened = Manifest.open(tmp_path, "job")
    assert reopened.is_confirmed("a")
    assert all(it.key != "b" for it in reopened.items())  # partial line ignored
    reopened.close()


def test_open_missing_raises(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        Manifest.open(tmp_path, "nope")

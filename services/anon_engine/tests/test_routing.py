"""Tests for routing rule evaluation logic in the anon engine (Unit 3).

Tests:
  - _rule_matches: AND logic with empty/matching/non-matching conditions
  - _evaluate_routing_rules: first match wins, disabled rules skipped,
    assurance_enabled and assurance_alert_webhook returned
  - _dispatch_after_anonymised: forward_jobs enqueued on match
  - _dispatch_after_anonymised: pending_review set for PHI-flagged modalities
  - _dispatch_after_anonymised: auto-send path when no rule matched
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from anon_engine.main import (
    _PHI_FLAGGED_MODALITIES,
    _dispatch_after_anonymised,
    _evaluate_routing_rules,
    _maybe_enqueue_deliver,
    _rule_matches,
)
from shared.queue_names import DELIVER_JOBS


# ── _maybe_enqueue_deliver: protocol selection ─────────────────────────────────


def _make_autosend_db(mode, settings_map=None, study_row=None):
    """Build a db_factory whose cursor answers the auto-send config queries.

    - SELECT value ... key = 'auto_send_mode'  → fetchone returns (mode,)
    - SELECT source_ae_title ... FROM studies   → fetchone returns study_row
    - SELECT key, value ... key = ANY(...)       → fetchall returns settings_map items
    """
    cur = MagicMock()
    cur.__enter__.return_value = cur
    cur.__exit__.return_value = False
    state = {"last": ""}

    def _execute(sql, params=None):
        state["last"] = sql

    def _fetchone():
        sql = state["last"]
        # mode query: SELECT value FROM platform_settings WHERE key = %s
        if "SELECT value FROM platform_settings" in sql:
            return (mode,) if mode is not None else None
        if "source_ae_title" in sql:
            return study_row
        return None

    def _fetchall():
        return list((settings_map or {}).items())

    cur.execute.side_effect = _execute
    cur.fetchone.side_effect = _fetchone
    cur.fetchall.side_effect = _fetchall

    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.close = MagicMock()

    def db_factory():
        return conn

    return db_factory


def test_auto_send_custom_pacs_dicomweb_enqueues_stow_job():
    redis = MagicMock()
    db = _make_autosend_db(
        "custom_pacs",
        settings_map={
            "auto_send_protocol": "dicomweb",
            "auto_send_url": "https://pacs.example.com/dicomweb",
            "auto_send_ae": "",
            "auto_send_host": "",
            "auto_send_port": "0",
        },
    )
    _maybe_enqueue_deliver("demo-org", "1.2.3", "alias-1", redis, db)

    redis.rpush.assert_called_once()
    queue, payload = redis.rpush.call_args.args
    assert queue == DELIVER_JOBS
    job = json.loads(payload)
    assert job["protocol"] == "dicomweb"
    assert job["destination_url"] == "https://pacs.example.com/dicomweb"


def test_auto_send_custom_pacs_dicomweb_missing_url_skips():
    redis = MagicMock()
    db = _make_autosend_db(
        "custom_pacs",
        settings_map={"auto_send_protocol": "dicomweb", "auto_send_url": ""},
    )
    _maybe_enqueue_deliver("demo-org", "1.2.3", "alias-1", redis, db)
    redis.rpush.assert_not_called()


def test_auto_send_custom_pacs_cstore_enqueues_cstore_job():
    redis = MagicMock()
    db = _make_autosend_db(
        "custom_pacs",
        settings_map={
            "auto_send_protocol": "cstore",
            "auto_send_ae": "REMOTE_PACS",
            "auto_send_host": "pacs.example.com",
            "auto_send_port": "11112",
        },
    )
    _maybe_enqueue_deliver("demo-org", "1.2.3", "alias-1", redis, db)

    redis.rpush.assert_called_once()
    job = json.loads(redis.rpush.call_args.args[1])
    assert job["protocol"] == "cstore"
    assert job["destination_ae"] == "REMOTE_PACS"
    assert job["destination_host"] == "pacs.example.com"
    assert job["destination_port"] == 11112


def test_auto_send_same_pacs_is_always_cstore():
    redis = MagicMock()
    db = _make_autosend_db(
        "same_pacs",
        study_row=("SRC_PACS", "src.example.com", 104),
    )
    _maybe_enqueue_deliver("demo-org", "1.2.3", "alias-1", redis, db)

    redis.rpush.assert_called_once()
    job = json.loads(redis.rpush.call_args.args[1])
    assert job["protocol"] == "cstore"
    assert job["destination_ae"] == "SRC_PACS"
    assert job["destination_url"] == ""


# ── _rule_matches ─────────────────────────────────────────────────────────────


def test_rule_matches_empty_conditions():
    """Empty conditions match any study (catch-all rule)."""
    assert _rule_matches([], {"Modality": "CT"}) is True


def test_rule_matches_single_condition_match():
    """Single matching condition returns True."""
    conditions = [{"tag": "Modality", "value": "CT"}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_single_condition_no_match():
    """Single non-matching condition returns False."""
    conditions = [{"tag": "Modality", "value": "CT"}]
    assert _rule_matches(conditions, {"Modality": "MR"}) is False


def test_rule_matches_all_conditions_must_match():
    """All conditions must match (AND logic): one failure → False."""
    conditions = [
        {"tag": "Modality", "value": "CT"},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    study_tags = {"Modality": "CT", "BodyPartExamined": "ABDOMEN"}
    assert _rule_matches(conditions, study_tags) is False


def test_rule_matches_and_logic_all_true():
    """All conditions match → True."""
    conditions = [
        {"tag": "Modality", "value": "CT"},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    study_tags = {"Modality": "CT", "BodyPartExamined": "CHEST"}
    assert _rule_matches(conditions, study_tags) is True


def test_rule_matches_case_insensitive():
    """Comparison is case-insensitive."""
    conditions = [{"tag": "Modality", "value": "ct"}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_missing_tag_in_study():
    """Condition on a tag not stored in study returns False (no value = no match)."""
    conditions = [{"tag": "BodyPartExamined", "value": "CHEST"}]
    assert _rule_matches(conditions, {"Modality": "CT", "BodyPartExamined": None}) is False


def test_rule_matches_skips_malformed_conditions():
    """Malformed condition objects (missing keys) are skipped."""
    conditions = [{"tag": "Modality"}, {"value": "CT"}]  # both malformed
    # No well-formed conditions → behaves as empty → True
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


# ── _rule_matches: multi-value Modality (OR logic) ───────────────────────────


def test_rule_matches_modality_array_matches_first_value():
    """Array Modality condition: study matches first value in list."""
    conditions = [{"tag": "Modality", "value": ["CT", "MR"]}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_modality_array_matches_second_value():
    """Array Modality condition: study matches second value in list."""
    conditions = [{"tag": "Modality", "value": ["CT", "MR"]}]
    assert _rule_matches(conditions, {"Modality": "MR"}) is True


def test_rule_matches_modality_array_no_match():
    """Array Modality condition: study does not match any value."""
    conditions = [{"tag": "Modality", "value": ["CT", "MR"]}]
    assert _rule_matches(conditions, {"Modality": "US"}) is False


def test_rule_matches_modality_array_case_insensitive():
    """Array Modality condition: comparison is case-insensitive."""
    conditions = [{"tag": "Modality", "value": ["ct", "mr"]}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_modality_single_element_array():
    """Single-element array behaves like a string condition."""
    conditions = [{"tag": "Modality", "value": ["CT"]}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True
    assert _rule_matches(conditions, {"Modality": "MR"}) is False


def test_rule_matches_modality_array_and_other_tag_both_match():
    """AND logic: Modality array + BodyPartExamined string — both conditions satisfied."""
    conditions = [
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    assert _rule_matches(conditions, {"Modality": "CT", "BodyPartExamined": "CHEST"}) is True
    assert _rule_matches(conditions, {"Modality": "MR", "BodyPartExamined": "CHEST"}) is True


def test_rule_matches_modality_array_and_other_tag_body_part_fails():
    """AND logic: Modality array matches but BodyPartExamined fails → no match."""
    conditions = [
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    assert _rule_matches(conditions, {"Modality": "CT", "BodyPartExamined": "ABDOMEN"}) is False


def test_rule_matches_modality_array_and_other_tag_modality_fails():
    """AND logic: Modality array fails → no match regardless of other tag."""
    conditions = [
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    assert _rule_matches(conditions, {"Modality": "US", "BodyPartExamined": "CHEST"}) is False


# ── _evaluate_routing_rules ───────────────────────────────────────────────────


def _make_db_factory_with_study_and_rules(study_row, rules):
    """Build a db_factory mock returning study_row and rules."""
    call_count = [0]

    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)

        call_count[0] += 1
        if call_count[0] == 1:
            cur.fetchone.return_value = study_row
        else:
            cur.fetchall.return_value = rules

        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn

    return db_factory


def test_evaluate_routing_rules_first_match_wins():
    """First matching rule by priority wins."""
    study_row = ("CT", "CHEST", None, None, None)
    # Each rule row: (id, destination_id, profile_id, conditions, assurance_enabled, alert_webhook)
    rules = [
        (1, 10, None, [{"tag": "Modality", "value": "CT"}], False, None),
        (2, 20, 3,    [{"tag": "Modality", "value": "CT"}], False, None),
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    matched_rule_id, matched_dest_id, matched_profile_id, modality, assurance_enabled, alert_webhook = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id == 1
    assert matched_dest_id == 10
    assert matched_profile_id is None
    assert modality == "CT"
    assert assurance_enabled is False
    assert alert_webhook is None


def test_evaluate_routing_rules_no_match():
    """Returns all None / False when no rule matches."""
    study_row = ("MR", None, None, None, None)
    rules = [
        (1, 10, None, [{"tag": "Modality", "value": "CT"}], False, None),
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    matched_rule_id, matched_dest_id, matched_profile_id, modality, assurance_enabled, alert_webhook = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id is None
    assert matched_dest_id is None
    assert matched_profile_id is None
    assert modality == "MR"
    assert assurance_enabled is False
    assert alert_webhook is None


def test_evaluate_routing_rules_returns_profile_id_from_rule():
    """Matched rule's profile_id is returned."""
    study_row = ("CT", None, None, None, None)
    rules = [
        (7, 5, 42, [{"tag": "Modality", "value": "CT"}], False, None),
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    _, _, matched_profile_id, _, _, _ = _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_profile_id == 42


def test_evaluate_routing_rules_returns_assurance_fields():
    """assurance_enabled and assurance_alert_webhook are returned from matched rule."""
    study_row = ("CT", None, None, None, None)
    rules = [
        (3, 7, None, [{"tag": "Modality", "value": "CT"}], True, "https://example.com/alert"),
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    _, _, _, _, assurance_enabled, alert_webhook = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert assurance_enabled is True
    assert alert_webhook == "https://example.com/alert"


def test_evaluate_routing_rules_db_error_returns_none():
    """DB failure returns all None / False gracefully (Strict fallback)."""
    def db_factory():
        conn = MagicMock()
        conn.cursor.side_effect = RuntimeError("DB connection failure")
        return conn

    matched_rule_id, matched_dest_id, matched_profile_id, modality, assurance_enabled, alert_webhook = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id is None
    assert matched_dest_id is None
    assert matched_profile_id is None
    assert modality is None
    assert assurance_enabled is False
    assert alert_webhook is None


def test_evaluate_routing_rules_no_study_row_returns_none():
    """Returns all None / False when study row doesn't exist."""
    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.fetchone.return_value = None
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn

    matched_rule_id, matched_dest_id, _, modality, assurance_enabled, alert_webhook = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id is None
    assert modality is None
    assert assurance_enabled is False
    assert alert_webhook is None


# ── _dispatch_after_anonymised ────────────────────────────────────────────────


def _make_simple_db_factory(update_result=1):
    """db_factory that succeeds on UPDATE (rowcount=update_result)."""
    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.rowcount = update_result
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn
    return db_factory


def test_dispatch_no_rule_match_calls_auto_send():
    """With no rule match (matched_rule_id=None), falls back to auto-send."""
    redis_client = MagicMock()
    db_factory = _make_simple_db_factory()

    with patch("anon_engine.main._maybe_enqueue_deliver") as mock_auto_send:
        _dispatch_after_anonymised(
            org_id="demo-org",
            study_uid="1.2.3",
            alias_id="alias-uuid",
            matched_rule_id=None,
            matched_destination_id=None,
            modality="CT",
            redis_client=redis_client,
            db_factory=db_factory,
        )

    mock_auto_send.assert_called_once_with(
        "demo-org", "1.2.3", "alias-uuid", redis_client, db_factory
    )
    # No forward_jobs should be enqueued
    redis_client.rpush.assert_not_called()


def test_dispatch_rule_match_non_phi_modality_enqueues_forward_job():
    """Non-PHI modality with matched rule enqueues forward_jobs and sets forwarding."""
    redis_client = MagicMock()
    db_factory = _make_simple_db_factory()

    _dispatch_after_anonymised(
        org_id="demo-org",
        study_uid="1.2.3",
        alias_id="alias-uuid",
        matched_rule_id=7,
        matched_destination_id=3,
        modality="CT",  # not in PHI_FLAGGED_MODALITIES
        redis_client=redis_client,
        db_factory=db_factory,
    )

    redis_client.rpush.assert_called_once()
    call_args = redis_client.rpush.call_args
    queue_name = call_args[0][0]
    payload = json.loads(call_args[0][1])

    from shared.queue_names import FORWARD_JOBS
    assert queue_name == FORWARD_JOBS
    assert payload["org_id"] == "demo-org"
    assert payload["alias_id"] == "alias-uuid"
    assert payload["destination_id"] == 3
    # study_instance_uid must NOT be in the payload (PHI safety)
    assert "study_instance_uid" not in payload
    assert "study_uid" not in payload


@pytest.mark.parametrize("phi_modality", sorted(_PHI_FLAGGED_MODALITIES))
def test_dispatch_rule_match_phi_flagged_modality_sets_pending_review(phi_modality):
    """PHI-flagged modalities (US, SC, NM) set status pending_review instead of forwarding.

    Key invariant: forward_jobs is NOT enqueued. The DB update is verified via
    the conn mock created inside the factory.
    """
    redis_client = MagicMock()
    conns: list = []

    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.rowcount = 1
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        conns.append(conn)
        return conn

    _dispatch_after_anonymised(
        org_id="demo-org",
        study_uid="1.2.3",
        alias_id="alias-uuid",
        matched_rule_id=7,
        matched_destination_id=3,
        modality=phi_modality,
        redis_client=redis_client,
        db_factory=db_factory,
    )

    # forward_jobs must NOT be enqueued — study is held for review
    redis_client.rpush.assert_not_called()

    # A DB connection must have been acquired for the status update
    assert len(conns) >= 1
    last_conn = conns[-1]
    last_conn.cursor.assert_called()


def test_dispatch_rule_match_none_destination_falls_back_to_auto_send():
    """If matched_destination_id is None (orphaned rule), falls back to auto-send."""
    redis_client = MagicMock()
    db_factory = _make_simple_db_factory()

    with patch("anon_engine.main._maybe_enqueue_deliver") as mock_auto_send:
        _dispatch_after_anonymised(
            org_id="demo-org",
            study_uid="1.2.3",
            alias_id="alias-uuid",
            matched_rule_id=7,
            matched_destination_id=None,  # destination was deleted
            modality="CT",
            redis_client=redis_client,
            db_factory=db_factory,
        )

    mock_auto_send.assert_called_once()
    redis_client.rpush.assert_not_called()


# ── Verify mode (_run_verify_mode) ────────────────────────────────────────────


def _make_verify_db_factory(rowcount=1):
    """db_factory whose UPDATEs succeed with rowcount rows."""
    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.rowcount = rowcount
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn
    return db_factory


def _make_clean_dicom_bytes() -> bytes:
    """Build DICOM bytes with only dummy/empty PHI values (assess_phi_tags → 0 violations)."""
    import io as _io
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    # Dummy values only — no real PHI
    ds.PatientName = "ANONYMOUS^ANONYMOUS"
    ds.PatientID = "ANONYMOUS"

    buf = _io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _make_phi_dicom_bytes() -> bytes:
    """Build DICOM bytes with real PHI values (assess_phi_tags → ≥1 violation)."""
    import io as _io
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    # Real PHI — must trigger a violation
    ds.PatientName = "Smith^John"
    ds.PatientID = "MRN-12345"

    buf = _io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _make_minio_with_files(files: dict[str, bytes]):
    """Build a mock minio_client serving the given {object_name: bytes} files."""
    from unittest.mock import MagicMock

    def make_obj(name):
        obj = MagicMock()
        obj.object_name = name
        return obj

    minio_client = MagicMock()
    minio_client.list_objects.return_value = [make_obj(name) for name in files]

    def get_object(bucket, name):
        resp = MagicMock()
        resp.read.return_value = files[name]
        resp.close = MagicMock()
        resp.release_conn = MagicMock()
        return resp

    minio_client.get_object.side_effect = get_object
    return minio_client


def test_run_verify_mode_clean_study_enqueues_forward_job():
    """Clean study: forward_jobs enqueued with verify_mode=True, status → forwarding."""
    from anon_engine.main import _run_verify_mode
    from shared.queue_names import ANON_JOBS_PROCESSING, FORWARD_JOBS

    org_id = "demo-org"
    study_uid = "1.2.999"
    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    clean_bytes = _make_clean_dicom_bytes()
    minio_client = _make_minio_with_files({f"{org_id}/{study_uid}/sop1.dcm": clean_bytes})
    redis_client = MagicMock()
    redis_client.lrem.return_value = 1
    db_factory = _make_verify_db_factory()

    with patch("anon_engine.main.publish_study_status"):
        _run_verify_mode(
            raw_job=raw_job,
            org_id=org_id,
            study_uid=study_uid,
            matched_rule_id=5,
            matched_destination_id=3,
            assurance_alert_webhook=None,
            minio_client=minio_client,
            redis_client=redis_client,
            db_factory=db_factory,
            audit_client=None,
        )

    # forward_jobs must be enqueued
    redis_client.rpush.assert_called_once()
    call_args = redis_client.rpush.call_args
    assert call_args[0][0] == FORWARD_JOBS
    payload = json.loads(call_args[0][1])
    assert payload["org_id"] == org_id
    assert payload["verify_mode"] is True
    assert payload["destination_id"] == 3
    assert payload["study_uid"] == study_uid

    # Job removed from processing queue
    redis_client.lrem.assert_called_once_with(ANON_JOBS_PROCESSING, 1, raw_job)


def test_run_verify_mode_phi_study_blocks_and_does_not_forward():
    """Study with real PHI: status → blocked, no forward_job enqueued."""
    from anon_engine.main import _run_verify_mode
    from shared.queue_names import ANON_JOBS_PROCESSING

    org_id = "demo-org"
    study_uid = "1.2.888"
    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    phi_bytes = _make_phi_dicom_bytes()
    minio_client = _make_minio_with_files({f"{org_id}/{study_uid}/sop1.dcm": phi_bytes})
    redis_client = MagicMock()
    redis_client.lrem.return_value = 1
    db_factory = _make_verify_db_factory()

    with patch("anon_engine.main.publish_study_status"):
        _run_verify_mode(
            raw_job=raw_job,
            org_id=org_id,
            study_uid=study_uid,
            matched_rule_id=5,
            matched_destination_id=3,
            assurance_alert_webhook=None,
            minio_client=minio_client,
            redis_client=redis_client,
            db_factory=db_factory,
            audit_client=None,
        )

    # No forward job must be enqueued
    redis_client.rpush.assert_not_called()
    # Job removed from processing queue
    redis_client.lrem.assert_called_once_with(ANON_JOBS_PROCESSING, 1, raw_job)


def test_run_verify_mode_phi_study_fires_alert_webhook():
    """Study with PHI fires the assurance_alert_webhook when configured."""
    from anon_engine.main import _run_verify_mode

    org_id = "demo-org"
    study_uid = "1.2.777"
    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()
    alert_url = "https://example.com/webhook"

    phi_bytes = _make_phi_dicom_bytes()
    minio_client = _make_minio_with_files({f"{org_id}/{study_uid}/sop1.dcm": phi_bytes})
    redis_client = MagicMock()
    redis_client.lrem.return_value = 1
    db_factory = _make_verify_db_factory()

    with patch("anon_engine.main.publish_study_status"), \
         patch("anon_engine.main._fire_assurance_alert") as mock_alert:
        _run_verify_mode(
            raw_job=raw_job,
            org_id=org_id,
            study_uid=study_uid,
            matched_rule_id=5,
            matched_destination_id=3,
            assurance_alert_webhook=alert_url,
            minio_client=minio_client,
            redis_client=redis_client,
            db_factory=db_factory,
            audit_client=None,
        )

    mock_alert.assert_called_once()
    call_kwargs = mock_alert.call_args[0]
    assert call_kwargs[0] == alert_url
    assert "violations_by_sop" in call_kwargs[1]

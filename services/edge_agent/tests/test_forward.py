"""Tests for edge_agent.forward — outbound forward with retry-on-failure."""

import os
from unittest.mock import MagicMock

import pytest

from edge_agent.forward import Forwarder
from edge_agent.state import EdgeState, EdgeStatus

ORG = "demo-org"


def _staged(tmp_path, alias_id, n=1):
    d = tmp_path / "staging" / alias_id
    d.mkdir(parents=True)
    for i in range(n):
        (d / f"{i}.dcm").write_bytes(b"DEID_DICOM_BYTES")
    return str(tmp_path / "staging")


@pytest.fixture
def state(tmp_path):
    return EdgeState(str(tmp_path / "state.db"))


def _ready_study(state, study_key="sk-1", modality="MR"):
    row = state.register_study(study_key, ORG, modality=modality)
    # walk pending → anonymising → anonymised
    state.transition(study_key, EdgeStatus.PENDING, EdgeStatus.ANONYMISING)
    state.transition(study_key, EdgeStatus.ANONYMISING, EdgeStatus.ANONYMISED)
    return state.get(study_key)


def test_forward_success_advances_to_forwarded(state, tmp_path):
    row = _ready_study(state)
    staging = _staged(tmp_path, row["alias_id"], n=2)
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    post = MagicMock(return_value=resp)

    fwd = Forwarder(state=state, staging_dir=staging, central_url="https://c.example.com",
                    edge_token="tok", post_fn=post)
    assert fwd.forward_pending() == 1
    assert state.get("sk-1")["status"] == EdgeStatus.FORWARDED

    # POSTed to the right URL with the edge token, alias UID, and no real UID/PHI.
    call = post.call_args
    assert call.args[0] == "https://c.example.com/edge/studies"
    assert call.kwargs["headers"]["Authorization"] == "Bearer tok"
    assert call.kwargs["data"]["alias_study_uid"] == row["alias_study_uid"]
    assert "study_instance_uid" not in call.kwargs["data"]  # real UID never sent
    assert len(call.kwargs["files"]) == 2


def test_forward_failure_resets_to_anonymised_for_retry(state, tmp_path):
    row = _ready_study(state)
    staging = _staged(tmp_path, row["alias_id"])
    post = MagicMock(side_effect=ConnectionError("central down"))

    fwd = Forwarder(state=state, staging_dir=staging, central_url="https://c.example.com",
                    edge_token="tok", post_fn=post)
    assert fwd.forward_pending() == 0
    # Reset so the next cycle retries — study is NOT lost.
    assert state.get("sk-1")["status"] == EdgeStatus.ANONYMISED


def test_forward_http_error_resets_for_retry(state, tmp_path):
    import requests
    row = _ready_study(state)
    staging = _staged(tmp_path, row["alias_id"])
    resp = MagicMock()
    resp.raise_for_status.side_effect = requests.HTTPError("503")
    post = MagicMock(return_value=resp)

    fwd = Forwarder(state=state, staging_dir=staging, central_url="https://c.example.com",
                    edge_token="tok", post_fn=post)
    assert fwd.forward_pending() == 0
    assert state.get("sk-1")["status"] == EdgeStatus.ANONYMISED


def test_only_anonymised_studies_are_forwarded(state, tmp_path):
    # A study still pending must not be forwarded.
    state.register_study("sk-pending", ORG)
    row = _ready_study(state, study_key="sk-ready")
    staging = _staged(tmp_path, row["alias_id"])
    resp = MagicMock(); resp.raise_for_status = MagicMock()
    post = MagicMock(return_value=resp)
    fwd = Forwarder(state=state, staging_dir=staging, central_url="https://c.example.com",
                    edge_token="tok", post_fn=post)
    assert fwd.forward_pending() == 1
    assert post.call_count == 1
    assert state.get("sk-pending")["status"] == EdgeStatus.PENDING

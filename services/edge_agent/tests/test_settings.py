"""Tests for edge_agent.settings — SCP config + fail-closed validation."""

import pytest

from edge_agent.settings import EdgeSettings


def test_scp_disabled_by_default():
    s = EdgeSettings()
    assert s.scp_enabled is False
    assert s.scp_bind_host == ""          # no 0.0.0.0 default
    assert s.scp_port == 11115
    assert s.allowed_calling_aes == []
    assert s.scp_max_file_bytes == 100 * 1024 * 1024


def test_allowed_aes_parses_comma_separated():
    s = EdgeSettings(allowed_calling_aes="PACS1, PACS2 ,MODALITY_X")
    assert s.allowed_calling_aes == ["PACS1", "PACS2", "MODALITY_X"]


def test_allowed_aes_parses_json_list():
    s = EdgeSettings(allowed_calling_aes='["PACS1", "PACS2"]')
    assert s.allowed_calling_aes == ["PACS1", "PACS2"]


def test_allowed_aes_empty_string_is_empty_list():
    assert EdgeSettings(allowed_calling_aes="").allowed_calling_aes == []


# ── ENV-source parsing (regression: pydantic-settings JSON-decodes complex env
#    fields at the source layer BEFORE field validators — NoDecode prevents it). ──

def test_allowed_aes_single_value_from_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_CALLING_AES", "ORTHANC")
    assert EdgeSettings().allowed_calling_aes == ["ORTHANC"]


def test_allowed_aes_comma_separated_from_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_CALLING_AES", "PACS1,PACS2")
    assert EdgeSettings().allowed_calling_aes == ["PACS1", "PACS2"]


def test_allowed_aes_json_from_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_CALLING_AES", '["PACS1", "PACS2"]')
    assert EdgeSettings().allowed_calling_aes == ["PACS1", "PACS2"]


def test_enabled_without_bind_host_fails():
    with pytest.raises(ValueError, match="SCP_BIND_HOST"):
        EdgeSettings(scp_enabled=True, allowed_calling_aes="PACS1")


def test_enabled_without_allowlist_fails():
    with pytest.raises(ValueError, match="ALLOWED_CALLING_AES"):
        EdgeSettings(scp_enabled=True, scp_bind_host="10.0.0.5")


def test_enabled_with_bind_and_allowlist_ok():
    s = EdgeSettings(scp_enabled=True, scp_bind_host="10.0.0.5", allowed_calling_aes="PACS1")
    assert s.scp_enabled and s.scp_bind_host == "10.0.0.5"


def test_over_long_ae_title_fails():
    with pytest.raises(ValueError, match="SCP_AE_TITLE"):
        EdgeSettings(scp_ae_title="THIS_AE_TITLE_IS_WAY_TOO_LONG")


def test_disabled_does_not_require_bind_or_allowlist():
    # The whole point of fail-closed: disabled config never trips validation.
    s = EdgeSettings(scp_enabled=False)
    assert s.scp_enabled is False

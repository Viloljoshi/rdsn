"""Tests for forward_engine.egress.

The egress implementation now lives in ``shared.egress`` and is comprehensively
tested in ``packages/shared/tests/test_egress.py``. This module verifies that
forward_engine re-exports the shared functions (so existing call sites keep
working) and that a forward through the re-exported name reaches the shared
implementation.
"""

from unittest.mock import MagicMock, patch

import shared.egress
from forward_engine.egress import send_cstore, send_dicomweb


def test_reexports_shared_implementation():
    """forward_engine.egress re-exports the shared functions (same objects)."""
    assert send_cstore is shared.egress.send_cstore
    assert send_dicomweb is shared.egress.send_dicomweb


def test_dicomweb_forward_uses_shared_impl():
    """Forwarding via the re-exported name reaches shared.egress.send_dicomweb."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    with patch("shared.egress.requests.post", return_value=mock_resp) as mock_post:
        send_dicomweb([b"DICOM"], "https://vendor.example.com", None)

    call = mock_post.call_args
    url = call.args[0] if call.args else call.kwargs.get("url")
    assert url == "https://vendor.example.com/studies"

"""Tests for forward_engine.egress — protocol-specific send functions."""

import io
import zipfile
from unittest.mock import MagicMock, patch

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from forward_engine.egress import send_cstore, send_dicomweb, send_rest


def _make_dicom_bytes(sop_uid: str = "1.2.3.4.5") -> bytes:
    """Create minimal valid DICOM Part-10 bytes for testing."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.PatientName = "Test^Patient"

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── DICOMweb STOW-RS ──────────────────────────────────────────────────────────


def test_send_dicomweb_posts_to_studies_endpoint():
    """send_dicomweb POSTs to {endpoint_url}/studies."""
    files = [b"DICOM_BYTES_1", b"DICOM_BYTES_2"]

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status = MagicMock()

    with patch("forward_engine.egress.requests.post", return_value=mock_resp) as mock_post:
        send_dicomweb(files, "https://ai-vendor.example.com/wado", None)

    call_kwargs = mock_post.call_args
    url = call_kwargs.args[0] if call_kwargs.args else call_kwargs.kwargs.get("url")
    assert url == "https://ai-vendor.example.com/wado/studies"


def test_send_dicomweb_includes_bearer_credentials():
    """send_dicomweb sets Authorization: Bearer header when credentials provided."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    with patch("forward_engine.egress.requests.post", return_value=mock_resp) as mock_post:
        send_dicomweb([b"DICOM"], "https://vendor.example.com", "my-api-key")

    headers = mock_post.call_args.kwargs.get("headers") or mock_post.call_args.args[2]
    assert headers["Authorization"] == "Bearer my-api-key"


def test_send_dicomweb_no_auth_header_when_no_credentials():
    """send_dicomweb omits Authorization header when credentials is None."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    with patch("forward_engine.egress.requests.post", return_value=mock_resp) as mock_post:
        send_dicomweb([b"DICOM"], "https://vendor.example.com", None)

    headers = mock_post.call_args.kwargs.get("headers", {})
    assert "Authorization" not in headers


def test_send_dicomweb_content_type_is_multipart_related():
    """send_dicomweb sets Content-Type to multipart/related."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    with patch("forward_engine.egress.requests.post", return_value=mock_resp) as mock_post:
        send_dicomweb([b"DICOM"], "https://vendor.example.com", None)

    headers = mock_post.call_args.kwargs.get("headers", {})
    assert headers["Content-Type"].startswith("multipart/related")
    assert "application/dicom" in headers["Content-Type"]


def test_send_dicomweb_raises_on_http_error():
    """send_dicomweb propagates HTTPError on non-2xx response."""
    import requests as req_lib

    mock_resp = MagicMock()
    mock_resp.raise_for_status.side_effect = req_lib.HTTPError("403 Forbidden")

    with patch("forward_engine.egress.requests.post", return_value=mock_resp):
        with pytest.raises(req_lib.HTTPError):
            send_dicomweb([b"DICOM"], "https://vendor.example.com", "token")


def test_send_dicomweb_strips_trailing_slash_from_url():
    """send_dicomweb appends /studies without doubling the slash."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    with patch("forward_engine.egress.requests.post", return_value=mock_resp) as mock_post:
        send_dicomweb([b"DICOM"], "https://vendor.example.com/wado/", None)

    call_url = mock_post.call_args.args[0] if mock_post.call_args.args else mock_post.call_args.kwargs["url"]
    assert call_url == "https://vendor.example.com/wado/studies"


# ── REST API upload ───────────────────────────────────────────────────────────


def test_send_rest_posts_zip_to_endpoint():
    """send_rest POSTs a ZIP to the configured URL."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    with patch("forward_engine.egress.requests.post", return_value=mock_resp) as mock_post:
        send_rest([b"DCM1", b"DCM2"], "https://api.example.com/upload", "api-key")

    call_url = mock_post.call_args.args[0] if mock_post.call_args.args else mock_post.call_args.kwargs["url"]
    assert call_url == "https://api.example.com/upload"

    headers = mock_post.call_args.kwargs.get("headers", {})
    assert headers["Content-Type"] == "application/zip"
    assert headers["Authorization"] == "Bearer api-key"


def test_send_rest_body_is_valid_zip_containing_dicom_files():
    """send_rest body is a valid ZIP containing parseable DICOM entries."""
    dcm = _make_dicom_bytes("1.2.3")
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    captured_body: list[bytes] = []

    def _capture(*args, **kwargs):
        captured_body.append(kwargs.get("data") or args[1])
        return mock_resp

    with patch("forward_engine.egress.requests.post", side_effect=_capture):
        send_rest([dcm], "https://api.example.com/upload", None)

    zf = zipfile.ZipFile(io.BytesIO(captured_body[0]))
    names = zf.namelist()
    assert len(names) == 1
    assert names[0].endswith(".dcm")
    assert zf.read(names[0]) == dcm


def test_send_rest_raises_on_http_error():
    """send_rest propagates HTTPError on failure."""
    import requests as req_lib

    mock_resp = MagicMock()
    mock_resp.raise_for_status.side_effect = req_lib.HTTPError("500 Server Error")

    with patch("forward_engine.egress.requests.post", return_value=mock_resp):
        with pytest.raises(req_lib.HTTPError):
            send_rest([b"DCM"], "https://api.example.com/upload", None)


def test_send_rest_uses_sop_instance_uid_as_filename():
    """send_rest uses SOPInstanceUID as the filename in the ZIP."""
    dcm = _make_dicom_bytes("9.8.7.6.5")
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    captured_body: list[bytes] = []

    def _capture(*args, **kwargs):
        captured_body.append(kwargs.get("data") or args[1])
        return mock_resp

    with patch("forward_engine.egress.requests.post", side_effect=_capture):
        send_rest([dcm], "https://api.example.com/upload", None)

    zf = zipfile.ZipFile(io.BytesIO(captured_body[0]))
    assert "9.8.7.6.5.dcm" in zf.namelist()


def test_send_rest_uses_fallback_filename_for_invalid_dicom():
    """send_rest uses sequential fallback names for non-DICOM bytes."""
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()

    captured_body: list[bytes] = []

    def _capture(*args, **kwargs):
        captured_body.append(kwargs.get("data") or args[1])
        return mock_resp

    with patch("forward_engine.egress.requests.post", side_effect=_capture):
        send_rest([b"NOT_DICOM"], "https://api.example.com/upload", None)

    zf = zipfile.ZipFile(io.BytesIO(captured_body[0]))
    names = zf.namelist()
    assert len(names) == 1
    assert names[0] == "file_0000.dcm"


# ── C-STORE SCU ───────────────────────────────────────────────────────────────


def test_send_cstore_associates_to_configured_host():
    """send_cstore calls ae.associate with the correct host/port/ae_title."""
    dcm = _make_dicom_bytes()

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("forward_engine.egress.AE", return_value=mock_ae):
        send_cstore([dcm], "AI_VENDOR_AE", "ai-pacs.example.com", 11112)

    mock_ae.associate.assert_called_once_with(
        "ai-pacs.example.com",
        11112,
        ae_title="AI_VENDOR_AE",
        network_timeout=30,
    )


def test_send_cstore_sends_all_datasets():
    """send_cstore calls send_c_store for each file."""
    dcm1 = _make_dicom_bytes("1.1.1")
    dcm2 = _make_dicom_bytes("2.2.2")

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("forward_engine.egress.AE", return_value=mock_ae):
        send_cstore([dcm1, dcm2], "VENDOR_AE", "host", 104)

    assert mock_assoc.send_c_store.call_count == 2


def test_send_cstore_raises_on_failed_association():
    """send_cstore raises RuntimeError when the association cannot be established."""
    dcm = _make_dicom_bytes()

    mock_assoc = MagicMock()
    mock_assoc.is_established = False

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("forward_engine.egress.AE", return_value=mock_ae):
        with pytest.raises(RuntimeError, match="could not establish association"):
            send_cstore([dcm], "VENDOR_AE", "host", 104)


def test_send_cstore_raises_on_non_success_status():
    """send_cstore raises RuntimeError when C-STORE returns a non-success status."""
    dcm = _make_dicom_bytes()

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0xA700  # Refused: Out of Resources
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("forward_engine.egress.AE", return_value=mock_ae):
        with pytest.raises(RuntimeError, match="non-success status"):
            send_cstore([dcm], "VENDOR_AE", "host", 104)


def test_send_cstore_raises_when_no_valid_datasets():
    """send_cstore raises RuntimeError when all files are unparseable."""
    with patch("forward_engine.egress.AE"):
        with pytest.raises(RuntimeError, match="no valid DICOM datasets"):
            send_cstore([b"NOT_DICOM"], "VENDOR_AE", "host", 104)


def test_send_cstore_releases_association_on_success():
    """send_cstore calls assoc.release() after successful sends."""
    dcm = _make_dicom_bytes()

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("forward_engine.egress.AE", return_value=mock_ae):
        send_cstore([dcm], "VENDOR_AE", "host", 104)

    mock_assoc.release.assert_called_once()

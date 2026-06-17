"""STOW-RS multipart/related parsing."""

import pytest

from radiantshield_cli.stow import StowParseError, parse_multipart_related


def _build_body(boundary: str, payloads: list[bytes], with_headers: bool = True) -> bytes:
    parts = []
    for p in payloads:
        block = b"--" + boundary.encode() + b"\r\n"
        if with_headers:
            block += b"Content-Type: application/dicom\r\n"
        block += b"\r\n" + p + b"\r\n"
        parts.append(block)
    return b"".join(parts) + b"--" + boundary.encode() + b"--\r\n"


def test_parses_single_part():
    body = _build_body("B0", [b"DICM-DATA-1"])
    ct = 'multipart/related; type="application/dicom"; boundary=B0'
    assert parse_multipart_related(body, ct) == [b"DICM-DATA-1"]


def test_parses_multiple_parts():
    body = _build_body("xyz", [b"AAA", b"BBB", b"CCC"])
    ct = "multipart/related; boundary=xyz"
    assert parse_multipart_related(body, ct) == [b"AAA", b"BBB", b"CCC"]


def test_accepts_quoted_boundary_and_lf_only():
    body = _build_body("q1", [b"DATA"]).replace(b"\r\n", b"\n")
    ct = 'multipart/related; boundary="q1"'
    assert parse_multipart_related(body, ct) == [b"DATA"]


def test_skips_non_dicom_part():
    block_json = (b"--B\r\nContent-Type: application/json\r\n\r\n{}\r\n")
    block_dcm = (b"--B\r\nContent-Type: application/dicom\r\n\r\nDICM\r\n")
    body = block_json + block_dcm + b"--B--\r\n"
    ct = "multipart/related; boundary=B"
    assert parse_multipart_related(body, ct) == [b"DICM"]


def test_rejects_non_multipart():
    with pytest.raises(StowParseError):
        parse_multipart_related(b"x", "application/dicom")


def test_rejects_missing_boundary():
    with pytest.raises(StowParseError):
        parse_multipart_related(b"x", "multipart/related")


def test_rejects_when_no_dicom_parts():
    body = b"--B\r\nContent-Type: application/json\r\n\r\n{}\r\n--B--\r\n"
    with pytest.raises(StowParseError):
        parse_multipart_related(body, "multipart/related; boundary=B")

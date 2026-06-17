"""STOW-RS receive (DICOMweb) → C-STORE relay support (plan §5.2).

The platform is C-STORE-only; rather than add DICOMweb ingestion server-side,
the edge agent can expose a STOW-RS endpoint that **terminates DICOMweb at the
edge** and relays the parsed instances onward via C-STORE. No platform change.

This module owns the pure, testable bit — parsing a ``multipart/related``
``application/dicom`` body into raw DICOM part payloads. The HTTP server is wired
in ``agent.py`` using the stdlib so the dependency footprint stays tiny.
"""

from __future__ import annotations

import re


class StowParseError(ValueError):
    """Raised when a STOW-RS body cannot be parsed."""


def _extract_boundary(content_type: str) -> str:
    """Pull the multipart boundary token out of a Content-Type header."""
    # e.g. multipart/related; type="application/dicom"; boundary=abc123
    m = re.search(r'boundary="?([^";]+)"?', content_type, re.IGNORECASE)
    if not m:
        raise StowParseError("No boundary in Content-Type")
    return m.group(1).strip()


def parse_multipart_related(body: bytes, content_type: str) -> list[bytes]:
    """Return the raw payload bytes of each ``application/dicom`` part.

    Tolerant of CRLF/LF, optional preamble/epilogue, and per-part headers. A
    part with no recognisable header/body split is skipped rather than failing
    the whole request.
    """
    if "multipart/related" not in content_type.lower():
        raise StowParseError("Content-Type is not multipart/related")
    boundary = _extract_boundary(content_type)

    delimiter = b"--" + boundary.encode("utf-8")
    # Split on the boundary; first chunk is the preamble, last is the closing.
    segments = body.split(delimiter)
    parts: list[bytes] = []
    for seg in segments:
        # Closing delimiter is "--boundary--"; preamble is empty/whitespace.
        if seg in (b"", b"--", b"--\r\n", b"--\n"):
            continue
        seg = seg.lstrip(b"\r\n")
        if seg.startswith(b"--"):  # closing marker tail
            continue
        # Split headers from body on the first blank line.
        split = re.split(rb"\r\n\r\n|\n\n", seg, maxsplit=1)
        if len(split) != 2:
            continue
        headers, payload = split
        # Strip the trailing CRLF that precedes the next boundary.
        payload = payload.rstrip(b"\r\n")
        if not payload:
            continue
        # Only keep DICOM parts when a content-type header is present; if absent,
        # accept (some senders omit per-part headers).
        ctype_match = re.search(rb"content-type:\s*([^\r\n;]+)", headers, re.IGNORECASE)
        if ctype_match and b"application/dicom" not in ctype_match.group(1).lower():
            continue
        parts.append(payload)

    if not parts:
        raise StowParseError("No application/dicom parts found")
    return parts

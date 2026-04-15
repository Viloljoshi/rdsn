"""PACS Simulator Flask application.

Routes:
  GET  /                              — serve index.html
  POST /api/send                      — accept DICOM file(s), enqueue C-STORE
  GET  /api/queue                     — return send queue status
  GET  /api/studies                   — proxy to gateway GET /studies
  GET  /api/studies/<id>/anonymised   — proxy + stream anonymised DICOM download
  GET  /api/studies/<id>/restored     — proxy + stream restored DICOM download
  POST /api/studies/<id>/restore      — download anonymised then re-upload to /restore
  POST /api/webhook                   — receive study status event; broadcast to SSE clients

All gateway calls are made server-side. The browser only talks to this service.
Token expiry (401) triggers one silent re-authentication before failing.

Usage (Gunicorn entry point):
    gunicorn app.main:app --bind 0.0.0.0:3002 --workers 1 --threads 4
"""

import io
import json
import logging
import os
import threading
import zipfile

import pydicom
import requests
from flask import Flask, Response, jsonify, make_response, request, send_from_directory, stream_with_context

from . import auth, config, events as _events_mod, queue, scp, worklist as _worklist_mod

logger = logging.getLogger(__name__)

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

# DICOM tag set surfaced in the PHI-diff table. Order matches worklist.py
# header order so the frontend can zip(original, anonymised) without effort.
_DIFF_TAGS: tuple[str, ...] = (
    "PatientName",
    "PatientID",
    "PatientBirthDate",
    "PatientSex",
    "AccessionNumber",
    "StudyDate",
    "StudyTime",
    "StudyDescription",
    "Modality",
    "StudyInstanceUID",
    "SeriesInstanceUID",
    "SOPInstanceUID",
    "InstitutionName",
    "ReferringPhysicianName",
    "OperatorsName",
    "StationName",
)

# Per-study cache of parsed anonymised headers. Bounded; cleared on
# /api/worklist/reset.
_ANON_CACHE_MAX = 50
_anon_cache: "dict[str, dict]" = {}
_anon_cache_lock = threading.Lock()


def _anonymised_header_cache_get(study_uid: str) -> dict | None:
    with _anon_cache_lock:
        return _anon_cache.get(study_uid)


def _anonymised_header_cache_put(study_uid: str, payload: dict) -> None:
    with _anon_cache_lock:
        _anon_cache[study_uid] = payload
        if len(_anon_cache) > _ANON_CACHE_MAX:
            # Drop oldest insertion (dict preserves insertion order).
            oldest = next(iter(_anon_cache))
            del _anon_cache[oldest]


def _anonymised_header_cache_clear() -> None:
    with _anon_cache_lock:
        _anon_cache.clear()


def _parse_anonymised_tags(dcm_bytes: bytes) -> list[dict]:
    """Parse a DICOM byte payload and return the diff-relevant tag values.

    Returns a list of ``{"name": <tag>, "anonymised_value": <str|None>}``
    in ``_DIFF_TAGS`` order. Never raises — unreadable data yields all-None
    values so the UI can render an inline error rather than blow up.
    """
    out: list[dict] = [{"name": tag, "anonymised_value": None} for tag in _DIFF_TAGS]
    try:
        ds = pydicom.dcmread(io.BytesIO(dcm_bytes), stop_before_pixels=True)
    except Exception:
        return out
    for row in out:
        tag_name: str = row["name"]
        value = getattr(ds, tag_name, None)
        if value is None or value == "":
            row["anonymised_value"] = None
        else:
            try:
                row["anonymised_value"] = str(value)
            except Exception:
                row["anonymised_value"] = None
    return out


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 600 * 1024 * 1024  # 600 MB

    # -------------------------------------------------------------------------
    # Frontend
    # -------------------------------------------------------------------------

    @app.route("/")
    def index() -> Response:
        return send_from_directory(_STATIC_DIR, "index.html")

    # -------------------------------------------------------------------------
    # Send queue
    # -------------------------------------------------------------------------

    @app.route("/api/send", methods=["POST"])
    def send_files() -> Response:
        files = request.files.getlist("file")
        if not files or all(f.filename == "" for f in files):
            return jsonify({"error": "No files provided"}), 400

        queued = 0
        for f in files:
            if not f.filename:
                continue
            data = f.read()
            # If the upload is a ZIP archive, extract all files inside it
            # so users can drop their full study ZIP directly.  Files are
            # added atomically via add_study_files_batch to prevent the
            # worker from picking up a partial batch.
            fname_lower = f.filename.lower()
            if fname_lower.endswith(".zip") or data[:2] == b"PK":
                try:
                    batch: list[tuple[str, bytes]] = []
                    with zipfile.ZipFile(io.BytesIO(data)) as zf:
                        for entry in zf.namelist():
                            # Skip directories, macOS metadata, and dot-underscore files
                            if entry.endswith("/"):
                                continue
                            if entry.startswith("__MACOSX") or os.path.basename(entry).startswith("._"):
                                continue
                            entry_data = zf.read(entry)
                            if entry_data:
                                batch.append((os.path.basename(entry), entry_data))
                    queued += queue.add_study_files_batch(batch)
                    continue
                except zipfile.BadZipFile:
                    pass  # Not a valid ZIP — fall through and treat as a regular file
            queue.add_study_file(f.filename, data)
            queued += 1

        return jsonify({"queued": queued})

    # -------------------------------------------------------------------------
    # Worklist
    # -------------------------------------------------------------------------

    @app.route("/api/worklist")
    def get_worklist() -> Response:
        return jsonify({"studies": _worklist_mod.snapshot()})

    @app.route("/api/worklist/<path:study_uid>/anonymised-headers")
    def get_anonymised_headers(study_uid: str) -> Response:
        """Fetch the anonymised study ZIP from the gateway, parse the first
        DICOM entry's headers, and return them as JSON for the PHI-diff view.

        Cached per study_uid for the session.
        """
        entry = _worklist_mod.get(study_uid)
        if entry is None or not entry.get("alias_id"):
            return jsonify({"error": "anonymised_not_ready",
                            "message": "Study has not been anonymised yet"}), 404

        cached = _anonymised_header_cache_get(study_uid)
        if cached is not None:
            return jsonify(cached)

        result = _proxy_stream(f"/studies/{entry['alias_id']}/anonymised")
        if not isinstance(result, tuple):
            return result
        zip_bytes, _ = result

        try:
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                names = [n for n in zf.namelist() if not n.endswith("/")]
                if not names:
                    return jsonify({"error": "anonymised_zip_empty",
                                    "message": "Anonymised archive contains no files"}), 502
                # Prefer .dcm entries; fall back to first entry.
                target = next((n for n in names if n.lower().endswith(".dcm")), names[0])
                dcm_bytes = zf.read(target)
        except zipfile.BadZipFile:
            return jsonify({"error": "anonymised_zip_invalid",
                            "message": "Gateway returned non-ZIP payload"}), 502

        tags = _parse_anonymised_tags(dcm_bytes)
        payload = {"study_uid": study_uid, "alias_id": entry["alias_id"], "tags": tags}
        _anonymised_header_cache_put(study_uid, payload)
        return jsonify(payload)

    @app.route("/api/worklist/reset", methods=["POST"])
    def reset_worklist() -> Response:
        """Reset the local worklist AND call the gateway platform-wide demo reset.

        Calls gateway POST /admin/demo-reset first (with retry-on-401), then
        clears local in-process state regardless of the gateway outcome.

        Response body:
            {"ok": true, "platform_reset": true,  "stores": {...gateway result...}}
            {"ok": true, "platform_reset": false, "reason": "demo_mode_disabled"}
            {"ok": true, "platform_reset": false, "reason": "<error message>"}
        """
        platform_result: dict = {}
        platform_reset = False
        reason: str | None = None

        url = config.GATEWAY_URL + "/admin/demo-reset"
        for attempt in range(2):
            try:
                resp = requests.post(url, headers=_auth_headers(), timeout=30)
            except requests.RequestException as exc:
                reason = f"Gateway unreachable: {exc}"
                break
            if resp.status_code == 401 and attempt == 0:
                auth.reauthenticate()
                continue
            if resp.status_code == 404:
                reason = "demo_mode_disabled"
                break
            if resp.ok:
                platform_reset = True
                try:
                    platform_result = resp.json().get("reset", {})
                except Exception:
                    platform_result = {}
            else:
                reason = resp.text[:400]
            break

        # Always clear local state even if the gateway call failed.
        _worklist_mod.reset()
        scp.reset()
        _anonymised_header_cache_clear()

        if platform_reset:
            return jsonify({"ok": True, "platform_reset": True, "stores": platform_result})
        return jsonify({"ok": True, "platform_reset": False, "reason": reason})

    # -------------------------------------------------------------------------
    # Webhook receiver (called by backend services via publish_study_status)
    # -------------------------------------------------------------------------

    @app.route("/api/webhook", methods=["POST"])
    def receive_webhook() -> Response:
        payload = request.get_json(silent=True)
        if not payload:
            return jsonify({"error": "expected JSON body"}), 400
        _events_mod.broadcast(payload)
        try:
            _worklist_mod.apply_webhook(payload)
        except Exception:
            logger.debug("worklist.apply_webhook failed — ignoring", exc_info=True)
        return jsonify({"ok": True})

    # -------------------------------------------------------------------------
    # Gateway proxy helpers
    # -------------------------------------------------------------------------

    def _auth_headers() -> dict[str, str]:
        return {"Authorization": f"Bearer {auth.get_token()}"}

    def _proxy_stream(path: str) -> tuple[bytes, dict] | Response:
        """GET (streaming) from gateway; retry once on 401.

        Returns ``(bytes, headers)`` on success, or a ``Response`` with the
        correct HTTP error status on failure.
        """
        url = config.GATEWAY_URL + path
        for attempt in range(2):
            try:
                resp = requests.get(url, headers=_auth_headers(), timeout=120, stream=True)
            except requests.RequestException as exc:
                return make_response(jsonify({"error": f"Gateway unreachable: {exc}"}), 502)
            if resp.status_code == 401 and attempt == 0:
                auth.reauthenticate()
                continue
            if not resp.ok:
                return make_response(jsonify({"error": resp.text[:400]}), resp.status_code)
            data = resp.content
            headers = {
                "Content-Type": resp.headers.get("Content-Type", "application/octet-stream"),
                "Content-Disposition": resp.headers.get(
                    "Content-Disposition", "attachment; filename=study.dcm"
                ),
            }
            return data, headers
        return make_response(jsonify({"error": "Authentication failed"}), 401)

    # -------------------------------------------------------------------------
    # Anonymised DICOM passthrough — used by the row-detail "Download" button.
    # -------------------------------------------------------------------------

    @app.route("/api/studies/<alias_id>/anonymised")
    def download_anonymised(alias_id: str) -> Response:
        result = _proxy_stream(f"/studies/{alias_id}/anonymised")
        if not isinstance(result, tuple):
            return result
        body, headers = result
        return Response(body, status=200, headers=headers)

    # -------------------------------------------------------------------------
    # Server-Sent Events
    # -------------------------------------------------------------------------

    @app.route("/api/events")
    def sse_stream() -> Response:
        import queue as _queue_mod

        def stream():
            q = _queue_mod.Queue(maxsize=50)
            with _events_mod._sse_lock:
                _events_mod._sse_clients.append(q)
            try:
                while True:
                    try:
                        msg = q.get(timeout=15)
                        data = json.loads(msg)
                        event_type = data.get("type", "message")
                        yield f"event: {event_type}\ndata: {msg}\n\n"
                    except _queue_mod.Empty:
                        yield ": keepalive\n\n"
            except GeneratorExit:
                pass
            finally:
                with _events_mod._sse_lock:
                    try:
                        _events_mod._sse_clients.remove(q)
                    except ValueError:
                        pass

        return Response(
            stream_with_context(stream()),
            content_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )

    return app


app = create_app()

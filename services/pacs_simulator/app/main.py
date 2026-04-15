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
import zipfile

import requests
from flask import Flask, Response, jsonify, make_response, request, send_from_directory, stream_with_context

from . import auth, config, events as _events_mod, queue, scp

logger = logging.getLogger(__name__)

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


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

    @app.route("/api/queue")
    def get_queue() -> Response:
        return jsonify(queue.get_status())

    @app.route("/api/results")
    def get_results() -> Response:
        return jsonify(scp.get_results())

    # -------------------------------------------------------------------------
    # Webhook receiver (called by backend services via publish_study_status)
    # -------------------------------------------------------------------------

    @app.route("/api/webhook", methods=["POST"])
    def receive_webhook() -> Response:
        payload = request.get_json(silent=True)
        if not payload:
            return jsonify({"error": "expected JSON body"}), 400
        _events_mod.broadcast(payload)
        return jsonify({"ok": True})

    # -------------------------------------------------------------------------
    # Gateway proxy helpers
    # -------------------------------------------------------------------------

    def _auth_headers() -> dict[str, str]:
        return {"Authorization": f"Bearer {auth.get_token()}"}

    def _proxy_get(path: str, params: dict | None = None) -> Response:
        """GET from gateway; retry once on 401."""
        url = config.GATEWAY_URL + path
        for attempt in range(2):
            try:
                resp = requests.get(url, headers=_auth_headers(), params=params, timeout=30)
            except requests.RequestException as exc:
                return jsonify({"error": f"Gateway unreachable: {exc}"}), 502
            if resp.status_code == 401 and attempt == 0:
                auth.reauthenticate()
                continue
            if not resp.ok:
                return jsonify({"error": resp.text[:400]}), resp.status_code
            try:
                return jsonify(resp.json())
            except ValueError:
                return jsonify({"error": f"Gateway returned non-JSON response: {resp.text[:200]}"}), 502
        return jsonify({"error": "Authentication failed"}), 401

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
    # Studies proxy
    # -------------------------------------------------------------------------

    @app.route("/api/config/auto-send")
    def get_auto_send_config() -> Response:
        return _proxy_get("/config/auto-send")

    @app.route("/api/studies")
    def list_studies() -> Response:
        params = {}
        if "page" in request.args:
            params["page"] = request.args["page"]
        if "limit" in request.args:
            params["limit"] = request.args["limit"]
        return _proxy_get("/studies", params=params or None)

    @app.route("/api/studies/<alias_id>/anonymised")
    def download_anonymised(alias_id: str) -> Response:
        result = _proxy_stream(f"/studies/{alias_id}/anonymised")
        if not isinstance(result, tuple):
            return result
        body, headers = result
        return Response(body, status=200, headers=headers)

    @app.route("/api/studies/<alias_id>/restored")
    def download_restored(alias_id: str) -> Response:
        result = _proxy_stream(f"/studies/{alias_id}/restored")
        if not isinstance(result, tuple):
            return result
        body, headers = result
        return Response(body, status=200, headers=headers)

    @app.route("/api/studies/<alias_id>/restore", methods=["POST"])
    def send_back(alias_id: str) -> Response:
        """Download anonymised DICOM from gateway and re-upload it as the restored file."""
        # Step 1: download anonymised bytes
        result = _proxy_stream(f"/studies/{alias_id}/anonymised")
        if not isinstance(result, tuple):
            return result
        dicom_bytes, _ = result

        # Step 2: upload to restore endpoint
        url = config.GATEWAY_URL + f"/studies/{alias_id}/restore"
        for attempt in range(2):
            try:
                resp = requests.post(
                    url,
                    headers=_auth_headers(),
                    files={"file": ("restored.dcm", dicom_bytes, "application/octet-stream")},
                    timeout=120,
                )
            except requests.RequestException as exc:
                return jsonify({"error": f"Gateway unreachable: {exc}"}), 502
            if resp.status_code == 401 and attempt == 0:
                auth.reauthenticate()
                continue
            if not resp.ok:
                return jsonify({"error": resp.text[:400]}), resp.status_code
            try:
                return jsonify(resp.json()), resp.status_code
            except ValueError:
                return jsonify({"error": f"Restore response was not JSON: {resp.text[:200]}"}), 502

        return jsonify({"error": "Authentication failed"}), 401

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

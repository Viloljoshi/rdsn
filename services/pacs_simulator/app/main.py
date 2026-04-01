"""PACS Simulator Flask application.

Routes:
  GET  /                              — serve index.html
  POST /api/send                      — accept DICOM file(s), enqueue C-STORE
  GET  /api/queue                     — return send queue status
  GET  /api/studies                   — proxy to gateway GET /studies
  GET  /api/studies/<id>/anonymised   — proxy + stream anonymised DICOM download
  POST /api/studies/<id>/restore      — download anonymised then re-upload to /restore

All gateway calls are made server-side. The browser only talks to this service.
Token expiry (401) triggers one silent re-authentication before failing.

Usage (Gunicorn entry point):
    gunicorn app.main:app --bind 0.0.0.0:3002 --workers 1 --threads 4
"""

import logging
import os

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

from . import auth, config, queue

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
            if f.filename:
                queue.add_file(f.filename, f.read())
                queued += 1

        return jsonify({"queued": queued})

    @app.route("/api/queue")
    def get_queue() -> Response:
        return jsonify(queue.get_status())

    # -------------------------------------------------------------------------
    # Gateway proxy helpers
    # -------------------------------------------------------------------------

    def _auth_headers() -> dict:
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
            return jsonify(resp.json())
        return jsonify({"error": "Authentication failed"}), 401

    def _proxy_stream(path: str) -> tuple[bytes, int, dict] | Response:
        """GET (streaming) from gateway; retry once on 401. Returns (bytes, status, headers)."""
        url = config.GATEWAY_URL + path
        for attempt in range(2):
            try:
                resp = requests.get(url, headers=_auth_headers(), timeout=120, stream=True)
            except requests.RequestException as exc:
                return jsonify({"error": f"Gateway unreachable: {exc}"}), 502, {}
            if resp.status_code == 401 and attempt == 0:
                auth.reauthenticate()
                continue
            if not resp.ok:
                return jsonify({"error": resp.text[:400]}), resp.status_code, {}
            data = resp.content
            headers = {
                "Content-Type": resp.headers.get("Content-Type", "application/octet-stream"),
                "Content-Disposition": resp.headers.get(
                    "Content-Disposition", "attachment; filename=study.dcm"
                ),
            }
            return data, 200, headers
        return jsonify({"error": "Authentication failed"}), 401, {}

    # -------------------------------------------------------------------------
    # Studies proxy
    # -------------------------------------------------------------------------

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
        if isinstance(result, tuple) and len(result) == 3:
            body, status, headers = result
            if isinstance(body, Response):
                return body
            return Response(body, status=status, headers=headers)
        return result  # type: ignore[return-value]

    @app.route("/api/studies/<alias_id>/restore", methods=["POST"])
    def send_back(alias_id: str) -> Response:
        """Download anonymised DICOM from gateway and re-upload it as the restored file."""
        # Step 1: download anonymised bytes
        result = _proxy_stream(f"/studies/{alias_id}/anonymised")
        if isinstance(result, tuple) and len(result) == 3:
            body, status, _ = result
            if isinstance(body, Response):
                return body
            if status != 200:
                return Response(body, status=status)
            dicom_bytes = body
        else:
            return result  # type: ignore[return-value]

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
            return jsonify(resp.json()), resp.status_code

        return jsonify({"error": "Authentication failed"}), 401

    return app


app = create_app()

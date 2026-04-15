"""Flask application for the AI vendor simulator.

Exposes an HTTP API alongside the DICOM SCP (which starts at module import
time when AI_VENDOR_SCP_AUTOSTART=1).

Usage (Gunicorn entry point):
    gunicorn ai_vendor_simulator.app:app --bind 0.0.0.0:3003 --workers 1 --threads 4
"""

import os

from flask import Flask, jsonify, send_from_directory

from . import main as _main_module


def create_app() -> Flask:
    app = Flask(__name__, static_folder="static")

    @app.get("/api/status")
    def status():
        studies = _main_module.get_completed()
        studies = list(reversed(studies))  # newest first
        return jsonify({"studies": studies[:50]})

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    return app


app = create_app()

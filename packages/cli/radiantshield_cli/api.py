"""Gateway HTTP client.

Thin wrapper over ``httpx`` that:

* attaches the cached JWT as a Bearer token,
* transparently re-logs-in **once** on a 401 and retries (so long-running bulk
  runs survive token expiry),
* exposes the handful of endpoints the CLI needs (verified prefixes):
  ``/auth/token``, ``/health``, ``/studies`` (+ ``/anonymised`` / ``/restored``
  / ``/deliver``), ``/destinations``, ``/routing-rules``, ``/profiles``.

Endpoint prefixes were confirmed against the running gateway
(``/destinations`` and ``/profiles`` — NOT ``/ai-destinations`` /
``/anon-profiles``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import httpx

from . import auth
from .config import Config


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"[{status}] {message}")
        self.status = status
        self.message = message


class GatewayClient:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._token = auth.load_cached_token(cfg)
        self._client = httpx.Client(
            base_url=cfg.gateway_url.rstrip("/"),
            # connect + pool are bounded so a dead gateway fails fast.
            # read and write are unbounded: bulk studies can be many GB and
            # take minutes to upload/download over a real hospital network.
            timeout=httpx.Timeout(connect=10.0, read=None, write=None, pool=5.0),
        )

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GatewayClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ── core request with 401 refresh ─────────────────────────────────────────
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    def _request(self, method: str, path: str, *, _retry: bool = True, **kw: Any) -> httpx.Response:
        resp = self._client.request(method, path, headers=self._headers(), **kw)
        if resp.status_code == 401 and _retry:
            # Token missing/expired — re-login once and retry.
            self._token = auth.login(self.cfg, interactive=False)
            return self._request(method, path, _retry=False, **kw)
        return resp

    @staticmethod
    def _ok(resp: httpx.Response) -> httpx.Response:
        if resp.status_code >= 400:
            raise ApiError(resp.status_code, resp.text[:300])
        return resp

    # ── health / auth ─────────────────────────────────────────────────────────
    def health(self) -> bool:
        try:
            resp = self._client.get("/health/live", timeout=10.0)
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def ensure_token(self) -> None:
        if not self._token:
            self._token = auth.login(self.cfg, interactive=False)

    # ── studies ───────────────────────────────────────────────────────────────
    def list_studies(self, *, status: str | None = None, page: int = 1, limit: int = 100) -> dict:
        params: dict[str, Any] = {"page": page, "limit": limit}
        if status:
            params["status"] = status
        resp = self._ok(self._request("GET", "/studies", params=params))
        return resp.json()

    def iter_studies(self, *, status: str | None = None, page_size: int = 100) -> Iterator[dict]:
        """Yield every study, paging until a short page is returned."""
        page = 1
        while True:
            data = self.list_studies(status=status, page=page, limit=page_size)
            studies = data.get("studies", [])
            for s in studies:
                yield s
            if len(studies) < page_size:
                return
            page += 1

    def get_study(self, alias_id: str) -> dict:
        resp = self._ok(self._request("GET", f"/studies/{alias_id}"))
        return resp.json()

    def download_anonymised(self, alias_id: str, dest_path: str) -> int:
        return self._stream_to_file(f"/studies/{alias_id}/anonymised", dest_path)

    def download_restored(self, alias_id: str, dest_path: str) -> int:
        return self._stream_to_file(f"/studies/{alias_id}/restored", dest_path)

    def _stream_to_file(self, path: str, dest_path: str) -> int:
        """Stream a download to disk without buffering the whole ZIP in RAM."""
        total = 0
        # httpx streaming doesn't run our 401-retry wrapper; ensure a token first.
        self.ensure_token()
        with self._client.stream("GET", path, headers=self._headers()) as resp:
            if resp.status_code == 401:
                self._token = auth.login(self.cfg, interactive=False)
                resp.close()
                with self._client.stream("GET", path, headers=self._headers()) as resp2:
                    self._ok(resp2)
                    return self._drain(resp2, dest_path)
            self._ok(resp)
            total = self._drain(resp, dest_path)
        return total

    @staticmethod
    def _drain(resp: httpx.Response, dest_path: str) -> int:
        total = 0
        with open(dest_path, "wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=1 << 16):
                fh.write(chunk)
                total += len(chunk)
        return total

    def deliver(self, alias_id: str, *, ae: str, host: str, port: int) -> httpx.Response:
        body = {"destination_ae": ae, "destination_host": host, "destination_port": port}
        return self._ok(self._request("POST", f"/studies/{alias_id}/deliver", json=body))

    # ── edge proxy: report status + upload anonymised (PHI-free) ──────────────
    def report_status(self, event: dict) -> dict:
        """Push a study status + non-PHI metadata event to the platform dashboard.

        Stamps this CLI's configured name + input source onto every event (unless
        the caller already set them) so the dashboard can show which edge a study
        came from and tailor the pipeline (e.g. no "Returned to PACS" in local mode).
        """
        if self.cfg.cli_name and not event.get("cli_name"):
            event = {**event, "cli_name": self.cfg.cli_name}
        if getattr(self.cfg, "input_source", None) and not event.get("input_source"):
            event = {**event, "input_source": self.cfg.input_source}
        return self._ok(self._request("POST", "/edge/studies/status", json=event)).json()

    def upload_anonymised(self, alias_id: str, zip_path: Path) -> dict:
        """Stream the anonymised (PHI-free) study ZIP to the platform.

        Accepts a file path so the ZIP is streamed in chunks — never loaded
        into RAM — which allows arbitrarily large studies (15 GB+) without
        hitting memory limits or write timeouts.
        """
        with open(zip_path, "rb") as fh:
            files = {"file": (f"{alias_id}.zip", fh, "application/zip")}
            return self._ok(self._request("POST", f"/edge/studies/{alias_id}/anonymised", files=files)).json()

    # ── provisioning: destinations / rules / profiles ─────────────────────────
    def list_destinations(self) -> list[dict]:
        resp = self._ok(self._request("GET", "/destinations"))
        return resp.json().get("destinations", [])

    def create_destination(self, body: dict) -> dict:
        return self._ok(self._request("POST", "/destinations", json=body)).json()

    def delete_destination(self, dest_id: int) -> None:
        self._ok(self._request("DELETE", f"/destinations/{dest_id}"))

    def list_routing_rules(self) -> list[dict]:
        resp = self._ok(self._request("GET", "/routing-rules"))
        data = resp.json()
        rules = data.get("rules", data) if isinstance(data, dict) else data
        return rules if isinstance(rules, list) else []

    def create_routing_rule(self, body: dict) -> dict:
        return self._ok(self._request("POST", "/routing-rules", json=body)).json()

    def delete_routing_rule(self, rule_id: int) -> None:
        self._ok(self._request("DELETE", f"/routing-rules/{rule_id}"))

    def list_profiles(self) -> list[dict]:
        resp = self._ok(self._request("GET", "/profiles"))
        return resp.json().get("profiles", [])

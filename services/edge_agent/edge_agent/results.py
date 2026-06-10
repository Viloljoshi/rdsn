"""Result-poll → re-identify → deliver loop (outbound-only).

Polls central for de-identified AI results, downloads each (a ZIP of result SOPs),
re-identifies them locally against the vault, delivers to the local PACS, then acks
central. The ack — which advances central's status to ai_result_delivered — is sent
ONLY after local PACS delivery succeeds, so a crash between download and delivery
leaves the result pollable rather than lost.

A missing vault entry is unrecoverable (the result can never be re-identified) and is
logged loudly + marked failed — never silently dropped.

Idempotency note: re-delivery on retry re-sends the SOPs. Re-identified results keep
their SOPInstanceUID, so a conformant PACS treats a repeat as a no-op; a per-SOP
delivery ledger is a documented future hardening.
"""

import io
import logging
import zipfile

import requests

from shared.reidentify import reidentify_dicom

from .state import EdgeState, EdgeStatus

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = 120


class VaultMissingError(Exception):
    """Raised when a study's PHI vault entry is absent — result is unrecoverable."""


class ResultPoller:
    def __init__(
        self,
        *,
        state: EdgeState,
        vault,
        org_id: str,
        central_url: str,
        edge_token: str,
        deliver_fn,
        get_fn=requests.get,
        post_fn=requests.post,
    ):
        self._state = state
        self._vault = vault
        self._org_id = org_id
        self._central_url = central_url.rstrip("/")
        self._edge_token = edge_token
        self._deliver = deliver_fn
        self._get = get_fn
        self._post = post_fn

    @property
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._edge_token}"}

    def poll_once(self) -> int:
        """Poll central, process any ready results. Returns the count delivered."""
        resp = self._get(f"{self._central_url}/edge/results", headers=self._headers, timeout=_HTTP_TIMEOUT)
        resp.raise_for_status()
        results = resp.json().get("results", [])

        delivered = 0
        for item in results:
            alias_id = item["alias_id"]
            row = self._state.get_by_alias_id(alias_id)
            if row is None:
                continue  # not a study this edge knows about
            study_key = row["study_key"]
            # Claim (CAS) forwarded → result_pending so loops don't double-deliver.
            if not self._state.transition(study_key, EdgeStatus.FORWARDED, EdgeStatus.RESULT_PENDING):
                continue
            try:
                self._handle_one(alias_id)
            except VaultMissingError:
                logger.error(
                    "result: vault entry MISSING for alias=%s — result is unrecoverable, marking failed",
                    alias_id,
                )
                self._state.mark_failed(study_key, "vault entry missing — result unrecoverable")
                continue
            except Exception:
                logger.exception(
                    "result: delivery failed for alias=%s — leaving pollable for retry", alias_id
                )
                # Reset so it stays pollable; do NOT ack (result not yet delivered).
                self._state.transition(study_key, EdgeStatus.RESULT_PENDING, EdgeStatus.FORWARDED)
                continue
            # Delivered — ack central, then mark delivered locally.
            self._ack(alias_id)
            self._state.transition(study_key, EdgeStatus.RESULT_PENDING, EdgeStatus.DELIVERED)
            delivered += 1
            logger.info("result: alias=%s re-identified + delivered to local PACS", alias_id)
        return delivered

    def _handle_one(self, alias_id: str) -> None:
        result_files = self._download_results(alias_id)
        phi = self._vault.lookup(self._org_id, alias_id)
        if phi is None:
            raise VaultMissingError(alias_id)
        reidentified = [reidentify_dicom(b, phi) for b in result_files]
        self._deliver(reidentified)

    def _download_results(self, alias_id: str) -> list[bytes]:
        resp = self._get(
            f"{self._central_url}/edge/results/{alias_id}", headers=self._headers, timeout=_HTTP_TIMEOUT
        )
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            return [zf.read(name) for name in zf.namelist()]

    def _ack(self, alias_id: str) -> None:
        resp = self._post(
            f"{self._central_url}/edge/results/{alias_id}/ack", headers=self._headers, timeout=_HTTP_TIMEOUT
        )
        resp.raise_for_status()

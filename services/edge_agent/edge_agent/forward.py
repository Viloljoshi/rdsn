"""Forward-to-central loop (outbound-only).

Picks up 'anonymised' studies, POSTs their de-identified files to central's
POST /edge/studies with the edge JWT, and advances to 'forwarded' on success.
On any failure (incl. central unreachable) the study is reset to 'anonymised' so
the next cycle retries — a long bulk run survives central downtime without losing
studies. Only de-identified data crosses the wire: the form carries the alias UIDs
and Modality/BodyPart, and the staged files already have the real UID replaced by
the alias. The real StudyInstanceUID and PHI never leave the edge (they live only
in the local vault).
"""

import logging
import os

import requests

from .state import EdgeState, EdgeStatus

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = 120


class Forwarder:
    def __init__(
        self,
        *,
        state: EdgeState,
        staging_dir: str,
        central_url: str,
        edge_token: str,
        post_fn=requests.post,
    ):
        self._state = state
        self._staging_dir = staging_dir
        self._central_url = central_url.rstrip("/")
        self._edge_token = edge_token
        self._post = post_fn

    def forward_pending(self) -> int:
        """Forward all currently 'anonymised' studies. Returns the count forwarded."""
        forwarded = 0
        for row in self._state.list_by_status(EdgeStatus.ANONYMISED):
            study_key = row["study_key"]
            # Claim it (CAS) so concurrent loops/runs don't double-forward.
            if not self._state.transition(study_key, EdgeStatus.ANONYMISED, EdgeStatus.FORWARDING):
                continue
            try:
                self._forward_one(row)
            except Exception:
                logger.exception(
                    "forward: failed for alias=%s — resetting to anonymised for retry",
                    row["alias_id"],
                )
                # Reset so the next cycle retries (central may be temporarily down).
                self._state.transition(study_key, EdgeStatus.FORWARDING, EdgeStatus.ANONYMISED)
                continue
            self._state.transition(study_key, EdgeStatus.FORWARDING, EdgeStatus.FORWARDED)
            forwarded += 1
            logger.info("forward: alias=%s accepted by central", row["alias_id"])
        return forwarded

    def _forward_one(self, row: dict) -> None:
        alias_id = row["alias_id"]
        staging = os.path.join(self._staging_dir, alias_id)
        names = sorted(os.listdir(staging)) if os.path.isdir(staging) else []
        if not names:
            raise RuntimeError(f"no staged files for alias={alias_id}")

        # Only de-identified data: alias UIDs + non-PHI routing tags. No real UID/PHI.
        data = {
            "alias_id": alias_id,
            "alias_study_uid": row["alias_study_uid"],
            "modality": row.get("modality") or "",
            "body_part_examined": row.get("body_part") or "",
        }
        files = []
        try:
            for name in names:
                fh = open(os.path.join(staging, name), "rb")
                files.append(("files", (name, fh, "application/dicom")))
            resp = self._post(
                f"{self._central_url}/edge/studies",
                data=data,
                files=files,
                headers={"Authorization": f"Bearer {self._edge_token}"},
                timeout=_HTTP_TIMEOUT,
            )
            resp.raise_for_status()
        finally:
            for _, (_, fh, _) in files:
                fh.close()

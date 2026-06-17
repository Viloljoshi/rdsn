"""Canonical manifest hashing for integrity (chain-of-custody)."""

import hashlib
import json


def compute_manifest_hash(pairs: list[tuple[str, str]]) -> str:
    """Compute a canonical SHA-256 manifest hash over (sop_uid, file_sha256) pairs.

    Pairs are sorted by sop_uid before hashing so the digest is deterministic
    regardless of the order files were processed.

    Args:
        pairs: List of (sop_instance_uid, sha256_hex) tuples.

    Returns:
        Hex SHA-256 digest of the canonically serialised manifest.
    """
    sorted_pairs = sorted(pairs, key=lambda p: p[0])
    canonical = json.dumps(sorted_pairs, sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()

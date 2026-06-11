"""AES-256-GCM PHI crypto.

The implementation moved to ``radiantshield_anonymiser.crypto`` (the single
audited copy shared by the platform and the hospital-edge CLI). This module
re-exports it for backward compatibility — existing imports such as
``from shared.crypto import encrypt_phi, decrypt_phi`` keep working. New code
should import from ``radiantshield_anonymiser`` directly.
"""

from radiantshield_anonymiser.crypto import decrypt_phi, encrypt_phi  # noqa: F401

__all__ = ["encrypt_phi", "decrypt_phi"]

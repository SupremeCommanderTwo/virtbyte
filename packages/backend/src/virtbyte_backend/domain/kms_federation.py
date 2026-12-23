"""
Pure KMS AES-256-GCM envelope wrapping helpers and multi-site federation quorum evaluator.
"""

import base64
import hashlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

__all__ = [
    "FederationSiteSnapshot",
    "QuorumSummary",
    "evaluate_federation_quorum",
    "generate_wrapped_dek",
    "unwrap_dek_b64",
]

_NONCE_BYTES: Final[int] = 12

DEFAULT_EVALUATE_FEDERATION_QUORUM_MAX_LAG_SECONDS: Final = 60


@dataclass(frozen=True, slots=True)
class FederationSiteSnapshot:
    """
    Normalized status of one federated Virtbyte control-plane site.
    """

    name: str
    role: str
    status: str
    sync_lag_seconds: int
    cluster_count: int
    vm_count: int


@dataclass(frozen=True, slots=True)
class QuorumSummary:
    """
    Cluster-wide multi-site federation quorum and replication lag verdict.
    """

    total_sites: int
    online_sites: int
    primary_online: int
    witness_online: int
    has_quorum: bool
    healthy_replication: bool
    total_clusters: int
    total_vms: int
    verdict: str


def generate_wrapped_dek(master_secret: str) -> tuple[str, str]:
    """
    Generate a random 256-bit DEK, wrap it using AES-256-GCM under ``master_secret``,
    and return ``(wrapped_b64, sha256_hex)``.

    :param master_secret: backend KEK secret seed string.
    """
    dek = os.urandom(32)
    fingerprint = hashlib.sha256(dek).hexdigest()
    kek = hashlib.sha256(master_secret.encode("utf-8")).digest()

    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(kek).encrypt(nonce, dek, b"virtbyte-kms-dek-v1")
    wrapped_b64 = base64.b64encode(nonce + ciphertext).decode("ascii")
    return wrapped_b64, fingerprint


def unwrap_dek_b64(wrapped_b64: str, master_secret: str) -> str:
    """
    Decrypt a wrapped KMS DEK back into base64 bytes suitable for pushing to a host libvirt Secret.

    :param wrapped_b64: base64-encoded nonce + AES-GCM ciphertext.
    :param master_secret: backend KEK secret seed string.
    """
    raw = base64.b64decode(wrapped_b64.encode("ascii"))
    nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
    kek = hashlib.sha256(master_secret.encode("utf-8")).digest()
    dek = AESGCM(kek).decrypt(nonce, ciphertext, b"virtbyte-kms-dek-v1")
    return base64.b64encode(dek).decode("ascii")


def evaluate_federation_quorum(
    sites: Sequence[FederationSiteSnapshot],
    *,
    max_lag_seconds: int = DEFAULT_EVALUATE_FEDERATION_QUORUM_MAX_LAG_SECONDS,
) -> QuorumSummary:
    """
    Compute split-brain quorum status and total federated compute inventory across sites.

    :param sites: registered federation peer sites.
    :param max_lag_seconds: threshold above which secondary replication is considered degraded.
    :return: Split-brain quorum status and total federated compute inventory across sites.
    """
    total = len(sites)
    online = [s for s in sites if s.status == "ONLINE"]
    primary_online = sum(1 for s in online if s.role == "primary")
    witness_online = sum(1 for s in online if s.role == "witness")

    required_votes = (total // 2) + 1 if total > 0 else 0
    has_quorum = total == 0 or (len(online) >= required_votes and primary_online >= 1)

    lagging = [s.name for s in sites if s.role != "witness" and s.sync_lag_seconds > max_lag_seconds]
    healthy_rep = has_quorum and not lagging

    if total == 0:
        verdict = "Standalone mode (no federation peers configured)"
    elif not has_quorum:
        verdict = f"Quorum lost: {len(online)}/{total} sites online (primary online: {primary_online})"
    elif lagging:
        verdict = f"Quorum healthy, replication lagging on: {', '.join(lagging)}"
    else:
        verdict = f"Quorum healthy ({len(online)}/{total} online, witness={witness_online})"

    return QuorumSummary(
        total_sites=total,
        online_sites=len(online),
        primary_online=primary_online,
        witness_online=witness_online,
        has_quorum=has_quorum,
        healthy_replication=healthy_rep,
        total_clusters=sum(s.cluster_count for s in sites),
        total_vms=sum(s.vm_count for s in sites),
        verdict=verdict,
    )

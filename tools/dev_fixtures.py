"""
Populate development fixtures in PostgreSQL and prepare local PKI so the IDE Compose stack connects to the host agent.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
from pathlib import Path
from typing import Final

import dev_pki
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from dev_discovery import discover_libvirt_ide_env
from dev_seed import LOCAL_NODE_ID, seed_database

__all__ = [
    "DEFAULT_AGENT_URL",
    "DEFAULT_DB_URL",
    "LOCAL_NODE_ID",
    "discover_libvirt_ide_env",
    "ensure_local_runtime_dirs",
    "seed_database",
]

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_DB_URL: Final[str] = "postgresql+asyncpg://virtbyte:virtbyte-dev@127.0.0.1:5432/virtbyte"
DEFAULT_AGENT_URL: Final[str] = "https://127.0.0.1:8443"
PKI_FILES: Final[tuple[str, ...]] = (
    "ca.crt",
    "ca.key",
    "agent.crt",
    "agent.key",
    "backend.crt",
    "backend.key",
    "enrollment.crt",
    "enrollment.key",
    "issuer.crt",
    "issuer.key",
)


def ensure_local_runtime_dirs(*, pki_dir: Path, agent_state_dir: Path, refresh_pki: bool) -> bytes:
    """
    Ensure development mTLS PKI and private agent operation directory exist, returning agent cert SHA-256 bytes.

    :param pki_dir: directory containing ``ca.*``, ``agent.*``, ``backend.*``, ``enrollment.*`` and ``issuer.*``.
    :param agent_state_dir: directory mounted into the IDE agent container for operation journals.
    :param refresh_pki: regenerate the PKI bundle even if all files already exist.
    :return: 32-byte SHA-256 fingerprint of ``agent.crt`` DER bytes.
    """
    missing = [name for name in PKI_FILES if not (pki_dir / name).is_file()]
    if refresh_pki or missing:
        dev_pki.generate(pki_dir)

    agent_state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(agent_state_dir, 0o700)
    for subdir in ("operations", "backups", "ova"):
        target = agent_state_dir / subdir
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(target, 0o700)

    certificate = x509.load_pem_x509_certificate((pki_dir / "agent.crt").read_bytes())
    return certificate.fingerprint(hashes.SHA256())


def main() -> int:
    """
    CLI entry point to prepare PKI, run migrations, register the host node, and seed dev fixtures.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("VIRTBYTE_DATABASE_URL", DEFAULT_DB_URL))
    parser.add_argument("--pki-dir", type=Path, default=ROOT / ".local/pki")
    parser.add_argument("--agent-state-dir", type=Path, default=ROOT / ".local/ide-agent")
    parser.add_argument("--ide-env-file", type=Path, default=ROOT / ".local/ide.env")

    parser.add_argument(
        "--libvirt-uri",
        default=os.environ.get("VIRTBYTE_AGENT_LIBVIRT_URI", "qemu:///system"),
    )
    parser.add_argument("--skip-libvirt-discovery", action="store_true")

    parser.add_argument("--agent-url", default=DEFAULT_AGENT_URL)
    parser.add_argument("--node-name", default=socket.gethostname() or "local-kvm")
    parser.add_argument("--refresh-pki", action="store_true")
    args = parser.parse_args()

    agent_pin = ensure_local_runtime_dirs(
        pki_dir=args.pki_dir,
        agent_state_dir=args.agent_state_dir,
        refresh_pki=args.refresh_pki,
    )
    if not args.skip_libvirt_discovery:
        discovered = asyncio.run(discover_libvirt_ide_env(env_path=args.ide_env_file, libvirt_uri=args.libvirt_uri))
        if discovered is not None:
            pool_uuids, network_uuids = discovered
            print(f"Wrote {args.ide_env_file} with {len(pool_uuids)} pool(s) and {len(network_uuids)} network(s)")

    asyncio.run(
        seed_database(
            database_url=args.database_url,
            agent_pin=agent_pin,
            agent_url=args.agent_url,
            node_name=args.node_name,
        )
    )
    print(f"Seeded fixtures and registered node {args.node_name!r} at {args.agent_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

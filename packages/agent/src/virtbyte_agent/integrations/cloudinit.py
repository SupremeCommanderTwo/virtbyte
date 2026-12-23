"""
Build the NoCloud seed media for a VM from typed settings.

The documents are written as JSON, which is valid YAML, so no input can break out of
its value: nothing here concatenates user text into YAML. The ISO is built by xorriso
with a fixed timestamp, so a retry produces byte-identical media.
"""

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Final
from uuid import UUID

from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.commands import MAX_SEED_BYTES, CloudInitSpec

__all__ = ["SeedError", "build_seed", "find_xorriso", "network_config", "user_data"]

FIXED_EPOCH: Final[str] = "946684800"
FIXED_DATE: Final[str] = "2000010100000000"
TIMEOUT_SECONDS: Final[float] = 30.0
LABEL: Final[str] = "cidata"


class SeedError(VirtbyteError):
    """
    The seed media could not be built within its bounds.
    """


def find_xorriso() -> Path | None:
    """
    Return the ISO builder if it is installed.

    :return: The ISO builder if it is installed.
    """
    found = shutil.which("xorriso")
    return Path(found) if found else None


def user_data(spec: CloudInitSpec) -> str:
    """
    Return the NoCloud ``user-data`` document.

    The user gets passwordless sudo and key-only access; root login and SSH password
    authentication are disabled.

    :param spec: the validated settings.
    :return: The NoCloud ``user-data`` document.
    """
    document: dict[str, object] = {
        "hostname": spec.hostname,
        "manage_etc_hosts": True,
        "disable_root": True,
        "ssh_pwauth": False,
        "users": [
            {
                "name": spec.username,
                "sudo": "ALL=(ALL) NOPASSWD:ALL",
                "shell": "/bin/bash",
                "lock_passwd": True,
                "ssh_authorized_keys": spec.ssh_authorized_keys,
            }
        ],
    }
    if spec.timezone:
        document["timezone"] = spec.timezone
    if spec.dns_domain:
        document["fqdn"] = f"{spec.hostname}.{spec.dns_domain}"
    if spec.ntp_servers:
        document["ntp"] = {"enabled": True, "servers": spec.ntp_servers}
    if spec.packages:
        document["packages"] = spec.packages

    return "#cloud-config\n" + json.dumps(document, indent=2, sort_keys=True) + "\n"


def meta_data(vm_id: UUID, spec: CloudInitSpec) -> str:
    """
    Return the NoCloud ``meta-data`` document; the VM id is the instance id.

    :param vm_id: the platform's stable VM identity.
    :param spec: the validated settings.
    :return: The NoCloud ``meta-data`` document; the VM id is the instance id.
    """
    document = {"instance-id": str(vm_id), "local-hostname": spec.hostname}
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def network_config(spec: CloudInitSpec) -> str | None:
    """
    Return Netplan v2 ``network-config`` JSON when static or custom networking is set.

    :param spec: the validated settings.
    :return: Netplan v2 ``network-config`` JSON when static or custom networking is set.
    """
    if spec.network is None:
        return None
    net = spec.network
    iface: dict[str, object] = {"match": {"name": "e*"}, "dhcp4": net.dhcp4}

    if net.addresses:
        iface["addresses"] = net.addresses
    if net.gateway4 is not None:
        iface["routes"] = [{"to": "default", "via": net.gateway4}]
    if net.nameservers:
        iface["nameservers"] = {"addresses": net.nameservers}

    document = {"version": 2, "ethernets": {"primary": iface}}
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


async def build_seed(xorriso: Path, vm_id: UUID, spec: CloudInitSpec) -> bytes:
    """
    Build the ``cidata`` ISO.

    :param xorriso: the builder binary.
    :param vm_id: the platform's stable VM identity.
    :param spec: the validated settings.
    :raises SeedError: if the builder fails, times out or the media is too large.
    :return: The ``cidata`` ISO.
    """
    net_doc = network_config(spec)
    with tempfile.TemporaryDirectory(prefix="virtbyte-seed-") as directory:
        root = Path(directory)
        (root / "user-data").write_text(user_data(spec), encoding="utf-8")
        (root / "meta-data").write_text(meta_data(vm_id, spec), encoding="utf-8")
        files = ["user-data", "meta-data"]
        if net_doc is not None:
            (root / "network-config").write_text(net_doc, encoding="utf-8")
            files.append("network-config")

        for name in files:
            os.utime(root / name, (int(FIXED_EPOCH), int(FIXED_EPOCH)))

        target = root / "seed.iso"
        await _run(xorriso, root, target, files)
        data = await asyncio.to_thread(target.read_bytes)
    if not 0 < len(data) <= MAX_SEED_BYTES:
        raise SeedError("the seed media is empty or too large")
    return data


async def _run(xorriso: Path, root: Path, target: Path, files: list[str] | None = None) -> None:
    """
    Run xorriso over the seed documents.

    :param xorriso: the builder binary.
    :param root: the directory holding ``user-data``, ``meta-data`` and optional ``network-config``.
    :param target: the ISO to create.
    :param files: seed file names to include; defaults to user-data and meta-data.
    :raises SeedError: if it fails or times out.
    """
    sources = files if files is not None else ["user-data", "meta-data"]
    process = await asyncio.create_subprocess_exec(
        str(xorriso),
        "-as",
        "mkisofs",
        "-quiet",
        "-V",
        LABEL,
        "-J",
        "-r",
        # Every timestamp is fixed, so a retry builds byte-identical media.
        f"--modification-date={FIXED_DATE}",
        "-o",
        str(target),
        *sources,
        cwd=root,
        env={"PATH": os.defpath, "SOURCE_DATE_EPOCH": FIXED_EPOCH},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            status = await process.wait()
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise SeedError("xorriso timed out") from error
    if status != 0:
        raise SeedError(f"xorriso exited with status {status}")

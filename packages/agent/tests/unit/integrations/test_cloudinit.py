"""
Cloud-init seed media: safe documents and deterministic ISO.
"""

import base64
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import pytest

from virtbyte_agent.integrations.cloudinit import SeedError, build_seed, meta_data, user_data
from virtbyte_contracts.commands import CloudInitSpec

KEY = (
    "ssh-ed25519 "
    + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
    + " ops@example"
)
VM = UUID(int=42)


def list_iso(iso: Path) -> str:
    return subprocess.run(["xorriso", "-indev", str(iso), "-ls"], capture_output=True, text=True, check=True).stdout


def spec(**changes: object) -> CloudInitSpec:
    fields: dict[str, object] = {"hostname": "guest-01", "username": "ops", "ssh_authorized_keys": [KEY]}
    return CloudInitSpec(**(fields | changes))


def test_user_data_is_key_only_with_sudo_and_no_root_or_password_login() -> None:
    text = user_data(spec())

    assert text.startswith("#cloud-config\n")
    document = json.loads(text.removeprefix("#cloud-config\n"))
    assert document["hostname"] == "guest-01"
    assert document["ssh_pwauth"] is False and document["disable_root"] is True
    [user] = document["users"]
    assert user["name"] == "ops" and user["lock_passwd"] is True
    assert user["sudo"] == "ALL=(ALL) NOPASSWD:ALL"
    assert user["ssh_authorized_keys"] == [KEY]


def test_the_instance_id_is_the_stable_vm_identity() -> None:
    document = json.loads(meta_data(VM, spec()))

    assert document == {"instance-id": str(VM), "local-hostname": "guest-01"}


@pytest.mark.parametrize(
    "bad",
    [
        {"hostname": "Bad_Host"},
        {"hostname": "-x"},
        {"hostname": "a" * 64},
        {"username": "Root"},
        {"username": "1abc"},
        {"ssh_authorized_keys": []},
        {"ssh_authorized_keys": [KEY] * 9},
        {"ssh_authorized_keys": [f'command="rm -rf /" {KEY}']},
        {"ssh_authorized_keys": [KEY + "\nssh-ed25519 AAAA"]},
        {"ssh_authorized_keys": ["ssh-rsa AAAAB3NzaC1yc2E"]},
    ],
)
def test_unsafe_settings_never_reach_the_documents(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        spec(**bad)


@pytest.mark.skipif(shutil.which("xorriso") is None, reason="xorriso is required")
async def test_the_iso_is_a_cidata_volume_with_both_documents_and_repeats_exactly(tmp_path: Path) -> None:
    xorriso = Path(shutil.which("xorriso") or "")

    first = await build_seed(xorriso, VM, spec())
    second = await build_seed(xorriso, VM, spec())
    other = await build_seed(xorriso, UUID(int=43), spec())

    assert first == second
    assert hashlib.sha256(first).digest() != hashlib.sha256(other).digest()
    iso = tmp_path / "seed.iso"
    iso.write_bytes(first)
    listing = list_iso(iso)
    assert "'meta-data'" in listing and "'user-data'" in listing
    assert b"CIDATA" in first.upper()
    assert len(first) <= 1 << 20


async def test_a_failing_builder_is_reported(tmp_path: Path) -> None:
    broken = tmp_path / "xorriso"
    broken.write_text("#!/bin/sh\nexit 3\n")
    broken.chmod(0o700)

    with pytest.raises(SeedError, match="status 3"):
        await build_seed(broken, VM, spec())


def test_user_data_includes_optional_customization_fields() -> None:
    text = user_data(
        spec(
            timezone="Europe/Berlin",
            dns_domain="prod.internal",
            ntp_servers=["pool.ntp.org"],
            packages=["qemu-guest-agent", "curl"],
        )
    )

    document = json.loads(text.removeprefix("#cloud-config\n"))
    assert document["timezone"] == "Europe/Berlin"
    assert document["fqdn"] == "guest-01.prod.internal"
    assert document["ntp"] == {"enabled": True, "servers": ["pool.ntp.org"]}
    assert document["packages"] == ["qemu-guest-agent", "curl"]

"""
The sandbox around qemu-img, and the store's own safety.
"""

import os
import shutil
from pathlib import Path

import pytest
from harness import LocalBackend
from image_support import MIB, needs_sandbox, qemu, raw_image

from virtbyte_backend.integrations.image_store import ImageStore, StoreError
from virtbyte_backend.integrations.image_tool import (
    ImageTool,
    ToolFailedError,
    ToolTimeoutError,
    missing_sandbox_tools,
    resolve_sandbox_mode,
)
from virtbyte_backend.integrations.sandbox_policy import landlock_abi_version
from virtbyte_backend.main import create_app
from virtbyte_backend.settings import ConfigurationError

pytestmark = needs_sandbox


def tool(timeout: float = 30.0) -> ImageTool:
    return ImageTool(bubblewrap=Path("/usr/bin/bwrap"), qemu_img=Path("/usr/bin/qemu-img"), timeout=timeout)


async def test_the_tool_describes_an_image_in_its_workspace(tmp_path: Path) -> None:
    qemu("create", "-f", "qcow2", str(tmp_path / "a.qcow2"), "4M")

    report = await tool().info(tmp_path, "a.qcow2")

    assert (report["format"], report["virtual-size"]) == ("qcow2", 4 * MIB)


async def test_the_sandbox_cannot_see_files_outside_the_workspace(tmp_path: Path) -> None:
    secret = tmp_path / "outside" / "secret.img"
    secret.parent.mkdir()
    secret.write_bytes(raw_image())
    workspace = tmp_path / "work"
    workspace.mkdir()
    (workspace / "source").symlink_to(secret)

    with pytest.raises(ToolFailedError):
        await tool().info(workspace, "source")


async def test_the_sandbox_hides_the_home_directory_and_configuration(tmp_path: Path) -> None:
    probe = tool()
    # qemu-img is asked to open paths that exist on the host but not in the sandbox.
    for host_path in ("/etc/passwd", str(Path.home())):
        with pytest.raises(ToolFailedError):
            await probe.info(tmp_path, host_path)


async def test_a_tool_that_outruns_its_deadline_is_killed(tmp_path: Path) -> None:
    (tmp_path / "big.raw").write_bytes(b"\0" * (64 * MIB))

    with pytest.raises(ToolTimeoutError):
        await tool(timeout=0.001).info(tmp_path, "big.raw")


def test_the_store_requires_an_absolute_private_directory(tmp_path: Path) -> None:
    with pytest.raises(StoreError):
        ImageStore(Path("relative"))
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)
    with pytest.raises(StoreError):
        ImageStore(loose)


def test_the_store_never_resolves_outside_its_root(tmp_path: Path) -> None:
    store = ImageStore(tmp_path / "images")

    with pytest.raises(StoreError):
        store.absolute("../../etc/passwd")
    assert os.stat(tmp_path / "images").st_mode & 0o777 == 0o700


async def test_the_backend_refuses_to_start_without_the_sandbox(imaged: LocalBackend, tmp_path: Path) -> None:
    settings = imaged.services.settings.model_copy(update={"bubblewrap_path": tmp_path / "missing-bwrap"})

    app = create_app(settings, collect=False)

    with pytest.raises(ConfigurationError, match="missing-bwrap"):
        async with app.router.lifespan_context(app):
            pass


async def test_container_sandbox_describes_image_without_bwrap(tmp_path: Path) -> None:
    if not shutil.which("qemu-img") or not shutil.which("prlimit") or landlock_abi_version() < 1:
        pytest.skip("qemu-img, prlimit, and Landlock ABI >= 1 are required")

    qemu("create", "-f", "qcow2", str(tmp_path / "c.qcow2"), "4M")
    container_tool = ImageTool(qemu_img=Path("/usr/bin/qemu-img"), sandbox_mode="container", timeout=30.0)

    report = await container_tool.info(tmp_path, "c.qcow2")

    assert (report["format"], report["virtual-size"]) == ("qcow2", 4 * MIB)


async def test_container_sandbox_blocks_outside_files_when_landlock_supported(tmp_path: Path) -> None:
    if not shutil.which("qemu-img") or not shutil.which("prlimit") or landlock_abi_version() < 1:
        pytest.skip("qemu-img, prlimit, and Landlock ABI >= 1 are required")

    secret = tmp_path / "outside" / "secret.img"
    secret.parent.mkdir()
    secret.write_bytes(raw_image())
    workspace = tmp_path / "work"
    workspace.mkdir()
    (workspace / "source").symlink_to(secret)
    container_tool = ImageTool(qemu_img=Path("/usr/bin/qemu-img"), sandbox_mode="container", timeout=30.0)

    with pytest.raises(ToolFailedError):
        await container_tool.info(workspace, "source")


def test_sandbox_mode_resolution_and_tool_checks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    assert resolve_sandbox_mode("bwrap") == "bwrap"
    assert resolve_sandbox_mode("container") == "container"

    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    assert resolve_sandbox_mode("auto") == "container"

    qemu_bin = tmp_path / "qemu-img"
    prlimit_bin = tmp_path / "prlimit"
    qemu_bin.write_text("", encoding="utf-8")
    prlimit_bin.write_text("", encoding="utf-8")
    missing_bwrap = tmp_path / "missing-bwrap"

    assert missing_sandbox_tools("container", bubblewrap=missing_bwrap, qemu_img=qemu_bin, prlimit=prlimit_bin) == []
    assert missing_sandbox_tools("bwrap", bubblewrap=missing_bwrap, qemu_img=qemu_bin, prlimit=prlimit_bin) == [
        str(missing_bwrap)
    ]

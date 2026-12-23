"""
Slice 16 hardening: cross-process HMAC console grants, Linux seccomp BPF, Landlock & image sandbox wiring.
"""

import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
from console_support import rig
from harness import LocalBackend

from virtbyte_backend.domain.console_access import ConsoleCredentials, ConsoleWorker
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.integrations import sandbox_exec
from virtbyte_backend.integrations.image_tool import ImageTool
from virtbyte_backend.integrations.sandbox_policy import (
    build_seccomp_denylist_bpf,
    landlock_abi_version,
)
from virtbyte_backend.models import DEFAULT_PROJECT_ID, ConsoleSession
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.console import ConsoleService

SYS_PTRACE_BY_ARCH = {"x86_64": 101, "aarch64": 117}


async def test_console_service_cross_process_hmac_redeem(local: LocalBackend, pki: Path, tmp_path: Path) -> None:
    secret = "console-cluster-hmac-key"
    wrong_secret = "wrong-hmac-key"
    policy = local.app.state.policy
    clock = local.services.clock

    async with rig(local, pki, tmp_path) as chain:
        worker_b_id = uuid4()
        async with local.services.database.transaction() as session:
            worker_a = ConsoleService(
                session, Admission(session, policy, clock), ConsoleWorker(clock, uuid4(), secret=secret)
            )
            worker_wrong = ConsoleService(
                session, Admission(session, policy, clock), ConsoleWorker(clock, uuid4(), secret=wrong_secret)
            )
            worker_b = ConsoleService(
                session, Admission(session, policy, clock), ConsoleWorker(clock, worker_b_id, secret=secret)
            )

            granted_ok = await worker_a.grant(
                VmRef(DEFAULT_PROJECT_ID, chain.vm_id),
                actor="admin",
                browser="browser-cookie-1",
            )
            granted_bad = await worker_a.grant(
                VmRef(DEFAULT_PROJECT_ID, chain.vm_id),
                actor="admin",
                browser="browser-cookie-2",
            )

            assert (
                await worker_wrong.attach(
                    DEFAULT_PROJECT_ID,
                    granted_bad.session.id,
                    ConsoleCredentials("admin", granted_bad.ticket, "browser-cookie-2"),
                )
                is None
            )

            redeemed = await worker_b.attach(
                DEFAULT_PROJECT_ID,
                granted_ok.session.id,
                ConsoleCredentials("admin", granted_ok.ticket, "browser-cookie-1"),
            )
            replay = await worker_b.attach(
                DEFAULT_PROJECT_ID,
                granted_ok.session.id,
                ConsoleCredentials("admin", granted_ok.ticket, "browser-cookie-1"),
            )

            stored = await session.get(ConsoleSession, granted_ok.session.id)

        assert redeemed is not None
        assert redeemed.id == granted_ok.session.id
        assert replay is None
        assert stored is not None
        assert stored.redeemed_by_backend_id == worker_b_id


def test_seccomp_denylist_blocks_ptrace_in_child_process() -> None:
    arch = platform.machine()
    if arch not in SYS_PTRACE_BY_ARCH:
        pytest.skip("unsupported architecture for seccomp denylist")

    bpf = build_seccomp_denylist_bpf()
    assert bpf is not None and len(bpf) % 8 == 0

    probe = (
        "import ctypes\n"
        "from virtbyte_backend.integrations.sandbox_policy import build_seccomp_denylist_bpf, install_seccomp_filter\n"
        "bpf = build_seccomp_denylist_bpf()\n"
        "assert bpf is not None\n"
        "install_seccomp_filter(bpf)\n"
        "libc = ctypes.CDLL('libc.so.6', use_errno=True)\n"
        f"rc = libc.syscall({SYS_PTRACE_BY_ARCH[arch]}, 0, 0, 0, 0)\n"
        "assert rc == -1 and ctypes.get_errno() == 1\n"
    )
    completed = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr


def test_landlock_filesystem_confinement_blocks_writes_outside_workspace(tmp_path: Path) -> None:
    if landlock_abi_version() < 1:
        pytest.skip("kernel lacks Landlock ABI >= 1")

    workspace = tmp_path / "work"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()

    probe = (
        "from pathlib import Path\n"
        "from virtbyte_backend.integrations.sandbox_policy import restrict_filesystem\n"
        f"assert restrict_filesystem(Path({str(workspace)!r}))\n"
        f"Path({str(workspace / 'ok.txt')!r}).write_text('ok', encoding='utf-8')\n"
        "try:\n"
        f"    Path({str(outside / 'no.txt')!r}).write_text('no', encoding='utf-8')\n"
        "except PermissionError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('write outside workspace succeeded under Landlock')\n"
    )
    completed = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
    assert (workspace / "ok.txt").read_text(encoding="utf-8") == "ok"
    assert not (outside / "no.txt").exists()


async def test_image_tool_attaches_seccomp_bpf_fd_when_supported(tmp_path: Path) -> None:
    record_file = tmp_path / "recorded.json"
    fake_bwrap = tmp_path / "fake-bwrap"
    fake_bwrap.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "argv = sys.argv[1:]\n"
        "bpf_len = 0\n"
        "if '--seccomp' in argv:\n"
        "    fd = int(argv[argv.index('--seccomp') + 1])\n"
        "    bpf_len = len(os.read(fd, 4096))\n"
        f"open({str(record_file)!r}, 'w').write(json.dumps({{'argv': argv, 'bpf_len': bpf_len}}))\n"
        "print(json.dumps({'format': 'qcow2', 'virtual-size': 1024}))\n",
        encoding="utf-8",
    )
    fake_bwrap.chmod(0o755)

    tool = ImageTool(bubblewrap=fake_bwrap, qemu_img=Path("qemu-img"))
    work = tmp_path / "work"
    work.mkdir()
    (work / "disk.qcow2").write_bytes(b"")

    info = await tool.info(work, "disk.qcow2")

    assert info["format"] == "qcow2"
    recorded = json.loads(record_file.read_text(encoding="utf-8"))
    expected_bpf = build_seccomp_denylist_bpf()
    if expected_bpf is not None:
        assert "--seccomp" in recorded["argv"]
        assert recorded["bpf_len"] == len(expected_bpf)
    else:
        assert "--seccomp" not in recorded["argv"]


@pytest.mark.parametrize(
    ("bpf", "landlock", "problem"),
    [
        (None, True, "seccomp policy unavailable"),
        (b"filter", False, "Landlock filesystem confinement is unavailable"),
        (b"filter", OSError("Landlock denied"), "Landlock denied"),
        (b"filter", True, "seccomp installation denied"),
    ],
)
def test_container_runner_refuses_incomplete_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bpf: bytes | None,
    landlock: bool | OSError,
    problem: str,
) -> None:
    """
    Verify that unavailable or failed kernel policies prevent execution of the image tool.
    """
    execve = Mock()
    restrict = Mock(side_effect=landlock) if isinstance(landlock, OSError) else Mock(return_value=landlock)
    install = Mock(side_effect=OSError("seccomp installation denied"))
    monkeypatch.setattr(os, "execve", execve)
    monkeypatch.setattr(os, "chdir", Mock())
    monkeypatch.setattr(sandbox_exec, "build_seccomp_denylist_bpf", Mock(return_value=bpf))
    monkeypatch.setattr(sandbox_exec, "restrict_filesystem", restrict)
    monkeypatch.setattr(sandbox_exec, "install_seccomp_filter", install)

    result = sandbox_exec.main(["sandbox_exec", str(tmp_path), sys.executable, "info"])

    assert result == 1
    assert problem in capsys.readouterr().err
    execve.assert_not_called()
    if bpf is None or landlock is not True:
        install.assert_not_called()


def test_container_runner_executes_only_after_both_policies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """
    Verify that the runner installs both isolation policies before replacing its process.
    """
    trace = Mock()
    trace.build.return_value = b"filter"
    trace.restrict.return_value = True
    monkeypatch.setattr(os, "chdir", trace.chdir)
    monkeypatch.setattr(os, "execve", trace.execve)
    monkeypatch.setattr(sandbox_exec, "build_seccomp_denylist_bpf", trace.build)
    monkeypatch.setattr(sandbox_exec, "restrict_filesystem", trace.restrict)
    monkeypatch.setattr(sandbox_exec, "install_seccomp_filter", trace.install)

    executable = str(Path(sys.executable).resolve())
    sandbox_exec.main(["sandbox_exec", str(tmp_path), executable, "info"])

    assert trace.mock_calls == [
        call.chdir(tmp_path.resolve()),
        call.build(),
        call.restrict(tmp_path.resolve()),
        call.install(b"filter"),
        call.execve(executable, [executable, "info"], {"PATH": "/usr/bin"}),
    ]

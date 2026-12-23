"""
Run ``qemu-img`` on untrusted images inside a bubblewrap sandbox.

The image bytes are attacker-controlled, and qemu-img parses complex formats, so it
never runs in the backend's own context: no network, no access to the home
directory, certificates, configuration or other workspaces, only the one workspace
writable, a fixed operation, and CPU, file-size and descriptor limits. If the sandbox
cannot be started the operation fails; it never falls back to running unconfined.
This replaces the Rust helper's Landlock and seccomp isolation with namespaces.
"""

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from virtbyte_backend.integrations.sandbox_policy import build_seccomp_denylist_bpf
from virtbyte_contracts import VirtbyteError

__all__ = [
    "ImageTool",
    "SandboxMode",
    "ToolError",
    "ToolFailedError",
    "ToolTimeoutError",
    "is_running_in_container",
    "missing_sandbox_tools",
    "resolve_sandbox_mode",
]

type SandboxMode = Literal["bwrap", "container"]

MAX_OUTPUT_BYTES: Final[int] = 1 << 20
CPU_SECONDS: Final[int] = 60
FILE_BYTES: Final[int] = 3 << 30
DESCRIPTORS: Final[int] = 64
ADDRESS_SPACE: Final[int] = 8 << 30
READ_CHUNK: Final[int] = 64 << 10
WORK: Final[str] = "/work"
SANDBOX_PATH: Final[str] = "/usr/bin"


class ToolError(VirtbyteError):
    """
    The sandboxed tool could not run to a usable answer.
    """


class ToolTimeoutError(ToolError):
    """
    The tool outran its deadline and was killed.
    """


class ToolFailedError(ToolError):
    """
    The tool ran and reported failure; ``code`` is its exit status.
    """

    def __init__(self, code: int, output: str) -> None:
        """
        Describe the failure.

        :param code: the tool's exit status.
        :param output: the standard output it produced, which may be a report.
        """
        super().__init__(f"qemu-img exited with status {code}")
        self.code = code
        self.output = output


@dataclass(frozen=True, slots=True)
class ImageTool:
    """
    Inspects, checks and normalizes images in a sandbox.
    """

    qemu_img: Path
    bubblewrap: Path | None = None
    prlimit: Path = Path("/usr/bin/prlimit")
    timeout: float = 300.0
    enable_seccomp: bool = True
    sandbox_mode: SandboxMode = "bwrap"
    python_executable: Path = Path(sys.executable)

    async def info(self, workspace: Path, name: str) -> dict[str, object]:
        """
        Describe an image, letting qemu-img probe its format.

        :param workspace: the directory holding the file; the only writable tree.
        :param name: the file name inside it.
        :raises ToolError: if the tool fails, times out or answers with junk.
        :return: An image, letting qemu-img probe its format.
        """
        output = await self._run(workspace, "info", "--output=json", name)
        return _json(output)

    async def check(self, workspace: Path, name: str, image_format: str) -> dict[str, object]:
        """
        Check an image's consistency without repairing it.

        :param workspace: the directory holding the file.
        :param name: the file name inside it.
        :param image_format: ``raw`` or ``qcow2``, fixed by the caller.
        :raises ToolFailedError: if corruption or leaks are reported.
        :raises ToolError: if the tool fails to run or answers with junk.
        """
        output = await self._run(workspace, "check", "-f", image_format, "--output=json", name)
        return _json(output)

    async def convert(self, workspace: Path, source: str, source_format: str, target: str) -> None:
        """
        Write a self-contained qcow2 copy of an image.

        :param workspace: the directory holding both files.
        :param source: the source file name.
        :param source_format: ``raw`` or ``qcow2``, fixed by the caller.
        :param target: the file name to create.
        :raises ToolError: if the conversion fails or times out.
        """
        await self._run(workspace, "convert", "-f", source_format, "-O", "qcow2", "-o", "compat=1.1", source, target)

    async def _run(self, workspace: Path, *arguments: str) -> str:
        """
        Run qemu-img in the configured sandbox and return its standard output.

        :param workspace: bound read-write at ``/work``.
        :param arguments: the fixed qemu-img operation and its arguments.
        :raises ToolTimeoutError: if the deadline passes.
        :raises ToolFailedError: if it exits unsuccessfully.
        """
        if self.sandbox_mode == "container":
            command, pass_fds, seccomp_read_fd = self._container_command(workspace, *arguments)
        else:
            command, pass_fds, seccomp_read_fd = self._bwrap_command(workspace, *arguments)

        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=_subprocess_env(self.sandbox_mode),
                pass_fds=pass_fds,
                start_new_session=True,
            )
        finally:
            if seccomp_read_fd is not None:
                os.close(seccomp_read_fd)

        try:
            async with asyncio.timeout(self.timeout):
                output = await _read_limited(process)
                status = await process.wait()
        except TimeoutError as error:
            _kill(process)
            await process.wait()
            raise ToolTimeoutError("qemu-img timed out") from error
        except ToolError:
            _kill(process)
            await process.wait()
            raise

        if status != 0:
            raise ToolFailedError(status, output)

        return output

    def _bwrap_command(self, workspace: Path, *arguments: str) -> tuple[list[str], tuple[int, ...], int | None]:
        """
        Build a ``prlimit`` + ``bwrap`` command with optional seccomp BPF descriptor.

        :param workspace: host directory mounted read-write inside bubblewrap.
        :param arguments: ``qemu-img`` subcommand arguments.
        :return: A ``prlimit`` + ``bwrap`` command with optional seccomp BPF descriptor.
        """
        if self.bubblewrap is None:
            raise ToolError("bubblewrap path is required in bwrap sandbox mode")

        bpf = build_seccomp_denylist_bpf() if self.enable_seccomp else None
        seccomp_read_fd: int | None = None
        if bpf is not None:
            seccomp_read_fd, seccomp_write_fd = os.pipe()
            os.set_inheritable(seccomp_read_fd, True)
            os.write(seccomp_write_fd, bpf)
            os.close(seccomp_write_fd)

        seccomp_args = ("--seccomp", str(seccomp_read_fd)) if seccomp_read_fd is not None else ()
        command = [
            *_prlimit_prefix(self.prlimit),
            str(self.bubblewrap),
            *("--unshare-all", "--die-with-parent", "--new-session"),
            *seccomp_args,
            *("--ro-bind", "/usr", "/usr"),
            *("--symlink", "usr/lib", "/lib"),
            *("--symlink", "usr/lib64", "/lib64"),
            *("--proc", "/proc", "--dev", "/dev"),
            *("--bind", str(workspace), WORK, "--chdir", WORK),
            *("--clearenv", "--setenv", "PATH", SANDBOX_PATH),
            str(self.qemu_img),
            *arguments,
        ]
        pass_fds = (seccomp_read_fd,) if seccomp_read_fd is not None else ()
        return command, pass_fds, seccomp_read_fd

    def _container_command(self, workspace: Path, *arguments: str) -> tuple[list[str], tuple[int, ...], int | None]:
        """
        Build a ``prlimit`` + ``sandbox_exec`` command for container environments without userns.

        :param workspace: workspace path passed to Landlock confinement.
        :param arguments: ``qemu-img`` subcommand arguments.
        :return: A ``prlimit`` + ``sandbox_exec`` command for container environments without userns.
        """
        command = [
            *_prlimit_prefix(self.prlimit),
            str(self.python_executable),
            "-m",
            "virtbyte_backend.integrations.sandbox_exec",
            str(workspace),
            str(self.qemu_img),
            *arguments,
        ]
        return command, (), None


def is_running_in_container() -> bool:
    """
    Return whether the process appears to run inside an OCI container or Kubernetes pod.

    :return: Whether the process appears to run inside an OCI container or Kubernetes pod.
    """
    return (
        Path("/.dockerenv").is_file()
        or Path("/run/.containerenv").is_file()
        or bool(os.environ.get("KUBERNETES_SERVICE_HOST"))
    )


def resolve_sandbox_mode(configured: Literal["auto", "bwrap", "container"]) -> SandboxMode:
    """
    Resolve ``configured`` into a concrete image sandbox mode.

    :param configured: configured mode (``auto``, ``bwrap``, or ``container``).
    :return: ``configured`` into a concrete image sandbox mode.
    """
    if configured == "auto":
        return "container" if is_running_in_container() else "bwrap"

    return configured


def missing_sandbox_tools(
    mode: SandboxMode, *, bubblewrap: Path, qemu_img: Path, prlimit: Path = Path("/usr/bin/prlimit")
) -> list[str]:
    """
    Return any required external binaries missing for ``mode``.

    :param mode: resolved image sandbox mode.
    :param bubblewrap: path to ``bwrap``.
    :param qemu_img: path to ``qemu-img``.
    :param prlimit: path to ``prlimit``.
    :return: Any required external binaries missing for ``mode``.
    """
    required = (qemu_img, prlimit) if mode == "container" else (bubblewrap, qemu_img)
    return [str(tool) for tool in required if not tool.is_file()]


def _prlimit_prefix(prlimit: Path) -> tuple[str, ...]:
    """
    Return resource-limit wrapper arguments for ``qemu-img`` invocations.

    :param prlimit: path to the ``prlimit`` binary.
    :return: Resource-limit wrapper arguments for ``qemu-img`` invocations.
    """
    return (
        str(prlimit),
        f"--cpu={CPU_SECONDS}",
        f"--fsize={FILE_BYTES}",
        f"--nofile={DESCRIPTORS}",
        f"--as={ADDRESS_SPACE}",
    )


def _subprocess_env(mode: SandboxMode) -> dict[str, str]:
    """
    Build a minimal environment for launching the sandbox wrapper.

    :param mode: concrete sandbox mode.
    :return: A minimal environment for launching the sandbox wrapper.
    """
    env = {"PATH": os.defpath}
    if mode == "container" and "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]

    return env


async def _read_limited(process: asyncio.subprocess.Process) -> str:
    """
    Read standard output, refusing more than the limit.

    :param process: the running tool.
    :raises ToolError: if it writes too much.
    :return: Standard output, refusing more than the limit.
    """
    if process.stdout is None:
        raise ToolError("qemu-img has no output pipe")

    received = bytearray()
    # layout-while: Drain asynchronous subprocess output until EOF, checking the byte budget.
    while chunk := await process.stdout.read(READ_CHUNK):
        received.extend(chunk)
        if len(received) > MAX_OUTPUT_BYTES:
            raise ToolError("qemu-img wrote too much output")

    return received.decode("utf-8", errors="replace")


def _kill(process: asyncio.subprocess.Process) -> None:
    """
    Kill the tool's whole process group.

    :param process: the tool, started in its own session.
    """
    try:
        os.killpg(process.pid, 9)
    except ProcessLookupError:
        return


def _json(output: str) -> dict[str, object]:
    """
    Parse the tool's JSON report.

    :param output: its standard output.
    :raises ToolError: if it is not a JSON object.
    """
    try:
        document = json.loads(output)
    except ValueError as error:
        raise ToolError("qemu-img answered with invalid JSON") from error

    if not isinstance(document, dict):
        raise ToolError("qemu-img answered with an unexpected document")

    return document

"""
Execute ``qemu-img`` in a Landlock + seccomp-bpf + resource-limited process without user namespaces.

Used inside containers and Kubernetes pods where unprivileged user namespaces (``bwrap``)
are blocked by container security policies.
"""

import os
import sys
from pathlib import Path

from virtbyte_backend.integrations.sandbox_policy import (
    build_seccomp_denylist_bpf,
    install_seccomp_filter,
    restrict_filesystem,
)

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    """
    Apply filesystem Landlock, seccomp-bpf, and clean env, then exec ``qemu-img``.

    :param argv: command-line arguments ``[prog, workspace, qemu_img, *qemu_args]``.
    :return: non-zero exit code if invocation or sandbox setup fails.
    """
    args = sys.argv if argv is None else argv
    if len(args) < 4:
        sys.stderr.write("usage: sandbox_exec <workspace> <qemu_img> <args...>\n")
        return 2

    try:
        workspace = Path(args[1]).resolve(strict=True)
        qemu_img = Path(args[2]).resolve(strict=True)
        os.chdir(workspace)
        _apply_sandbox(workspace)
        os.execve(str(qemu_img), [str(qemu_img), *args[3:]], {"PATH": "/usr/bin"})  # noqa: S606
    except OSError as error:
        sys.stderr.write(f"sandbox_exec: {error}\n")

    return 1


def _apply_sandbox(workspace: Path) -> None:
    """
    Require both kernel isolation policies before executing an image tool.

    :param workspace: the only directory allowed writable access.
    :raises OSError: if either isolation policy is unavailable or cannot be installed.
    """
    bpf = build_seccomp_denylist_bpf()
    if not bpf:
        raise OSError("seccomp policy unavailable for this architecture")

    if not restrict_filesystem(workspace):
        raise OSError("Landlock filesystem confinement is unavailable")

    install_seccomp_filter(bpf)


if __name__ == "__main__":
    raise SystemExit(main())

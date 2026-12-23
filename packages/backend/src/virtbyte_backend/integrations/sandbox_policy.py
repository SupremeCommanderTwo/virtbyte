"""
Linux Landlock and seccomp-bpf kernel isolation helpers for untrusted image validation.
"""

import ctypes
import ctypes.util
import errno
import os
import platform
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "build_seccomp_denylist_bpf",
    "install_seccomp_filter",
    "landlock_abi_version",
    "restrict_filesystem",
]

# Classic BPF opcodes (linux/filter.h) & seccomp action constants (linux/seccomp.h)
BPF_LD: Final[int] = 0x00
BPF_W: Final[int] = 0x00
BPF_ABS: Final[int] = 0x20
BPF_JMP: Final[int] = 0x05
BPF_JEQ: Final[int] = 0x10
BPF_K: Final[int] = 0x00
BPF_RET: Final[int] = 0x06

SECCOMP_RET_ALLOW: Final[int] = 0x7FFF0000
SECCOMP_RET_ERRNO: Final[int] = 0x00050000
AUDIT_ARCH_X86_64: Final[int] = 0xC000003E
AUDIT_ARCH_AARCH64: Final[int] = 0xC00000B7

PR_SET_NO_NEW_PRIVS: Final[int] = 38
PR_SET_SECCOMP: Final[int] = 22
SECCOMP_MODE_FILTER: Final[int] = 2

# Linux Landlock syscalls & access rights
LANDLOCK_CREATE_RULESET_VERSION: Final[int] = 1 << 0
LANDLOCK_RULE_PATH_BENEATH: Final[int] = 1
O_PATH = getattr(os, "O_PATH", 0x200000)

READ_RIGHTS: Final[int] = (
    (1 << 0)  # execute
    | (1 << 2)  # read file
    | (1 << 3)  # read dir
)
WRITE_RIGHTS: Final[int] = (
    (1 << 1)  # write file
    | (1 << 4)  # remove dir
    | (1 << 5)  # remove file
    | (1 << 6)  # make char
    | (1 << 7)  # make dir
    | (1 << 8)  # make reg
    | (1 << 9)  # make sock
    | (1 << 10)  # make fifo
    | (1 << 11)  # make block
    | (1 << 12)  # make sym
)

_ARCH_MAP: dict[str, tuple[int, tuple[int, ...], tuple[int, int, int]]] = {
    "x86_64": (
        AUDIT_ARCH_X86_64,
        # ptrace=101, mount=165, umount2=166, swapon=167, swapoff=168, reboot=169, init_module=175,
        # finit_module=313, kexec_load=246, unshare=272, setns=308, bpf=321
        (101, 165, 166, 167, 168, 169, 175, 246, 272, 308, 313, 321),
        (444, 445, 446),
    ),
    "aarch64": (
        AUDIT_ARCH_AARCH64,
        (117, 40, 39, 224, 225, 142, 105, 104, 97, 268, 280),
        (444, 445, 446),
    ),
}


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [
        ("len", ctypes.c_uint16),
        ("filter", ctypes.POINTER(_SockFilter)),
    ]


class _LandlockRulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _LandlockPathBeneathAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def landlock_abi_version() -> int:
    """
    Return the running kernel's Landlock ABI version, or ``0`` if unavailable.

    :return: The running kernel's Landlock ABI version, or ``0`` if unavailable.
    """
    spec = _ARCH_MAP.get(platform.machine())
    if spec is None:
        return 0

    libc = _libc()
    sys_create = spec[2][0]
    abi = int(libc.syscall(sys_create, 0, 0, LANDLOCK_CREATE_RULESET_VERSION))
    return abi if abi > 0 else 0


def restrict_filesystem(
    workspace: Path, *, readonly_paths: tuple[Path, ...] = (Path("/usr"), Path("/lib"), Path("/lib64"))
) -> bool:
    """
    Confine the current process using Linux Landlock so it can only write inside ``workspace``.

    :param workspace: sole directory granted write/create/unlink access.
    :param readonly_paths: host directories permitted read/execute only.
    :return: ``True`` if Landlock restricted the process, ``False`` if kernel lacks Landlock.
    :raises OSError: if Landlock is supported yet rule installation fails.
    """
    spec = _ARCH_MAP.get(platform.machine())
    abi = landlock_abi_version()
    if spec is None or abi < 1:
        return False

    libc = _libc()
    sys_create, sys_add, sys_restrict = spec[2]
    attr = _LandlockRulesetAttr(handled_access_fs=READ_RIGHTS | WRITE_RIGHTS)
    ruleset_fd = int(libc.syscall(sys_create, ctypes.byref(attr), ctypes.sizeof(attr), 0))
    if ruleset_fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))

    try:
        _add_landlock_path(libc, sys_add, ruleset_fd, _LandlockPathRule(workspace, READ_RIGHTS | WRITE_RIGHTS))
        for ro_path in readonly_paths:
            if ro_path.exists():
                _add_landlock_path(libc, sys_add, ruleset_fd, _LandlockPathRule(ro_path, READ_RIGHTS))

        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))

        if libc.syscall(sys_restrict, ruleset_fd, 0) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
    finally:
        os.close(ruleset_fd)

    return True


def build_seccomp_denylist_bpf() -> bytes | None:
    """
    Build a classic BPF program blocking high-risk syscalls on x86_64/aarch64 Linux.

    :return: raw BPF instruction bytes ready for ``bwrap --seccomp <fd>`` or ``prctl``.
    """
    spec = _ARCH_MAP.get(platform.machine())
    if spec is None:
        return None

    arch_id, blocked, _ = spec

    # Load arch from seccomp_data.arch (offset 4); reject mismatched ABI with EPERM.
    insns: list[tuple[int, int, int, int]] = [
        (BPF_LD | BPF_W | BPF_ABS, 0, 0, 4),
        (BPF_JMP | BPF_JEQ | BPF_K, 1, 0, arch_id),
        (BPF_RET | BPF_K, 0, 0, SECCOMP_RET_ERRNO | errno.EPERM),
        # Load syscall nr from seccomp_data.nr (offset 0)
        (BPF_LD | BPF_W | BPF_ABS, 0, 0, 0),
    ]
    for index, nr in enumerate(blocked):
        remaining = len(blocked) - index - 1
        insns.append((BPF_JMP | BPF_JEQ | BPF_K, remaining + 1, 0, nr))

    insns.append((BPF_RET | BPF_K, 0, 0, SECCOMP_RET_ALLOW))
    insns.append((BPF_RET | BPF_K, 0, 0, SECCOMP_RET_ERRNO | errno.EPERM))
    return b"".join(struct.pack("HBBI", *op) for op in insns)


def install_seccomp_filter(bpf_bytes: bytes) -> None:
    """
    Apply a compiled seccomp BPF filter to the calling Linux process.

    :param bpf_bytes: raw ``sock_filter`` byte sequence from :func:`build_seccomp_denylist_bpf`.
    :raises OSError: if the kernel rejects the filter.
    """
    libc = _libc()
    count = len(bpf_bytes) // 8
    filter_arr = (_SockFilter * count).from_buffer_copy(bpf_bytes)
    prog = _SockFprog(len=count, filter=filter_arr)

    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))

    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(prog), 0, 0) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _libc() -> ctypes.CDLL:
    """
    Load the host C runtime with syscall errno capture enabled.

    :return: The host C runtime with syscall errno capture enabled.
    """
    return ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)


@dataclass(frozen=True, slots=True)
class _LandlockPathRule:
    """
    Directory path and its permitted Landlock access rights.
    """

    path: Path
    rights: int


def _add_landlock_path(libc: ctypes.CDLL, sys_add: int, ruleset_fd: int, access: _LandlockPathRule) -> None:
    """
    Open ``path`` with ``O_PATH`` and register one Landlock path rule.

    :param libc: loaded C library.
    :param sys_add: ``landlock_add_rule`` syscall number.
    :param ruleset_fd: active Landlock ruleset descriptor.
    :param access: target path and allowed access bitmask.
    """
    fd = os.open(access.path, O_PATH | os.O_CLOEXEC)
    try:
        rule = _LandlockPathBeneathAttr(allowed_access=access.rights, parent_fd=fd)
        added = libc.syscall(sys_add, ruleset_fd, LANDLOCK_RULE_PATH_BENEATH, ctypes.byref(rule), 0)
        if added != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
    finally:
        os.close(fd)

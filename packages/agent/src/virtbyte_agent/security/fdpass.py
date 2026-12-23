"""
UNIX domain socket ``SCM_RIGHTS`` file-descriptor passing for VNC console isolation.

Passing a pre-connected socket FD avoids opening any loopback TCP listener and lets
a privileged libvirt/broker helper hand a non-path-addressable descriptor to the relay.
"""

import array
import asyncio
import socket
from pathlib import Path
from typing import Final

__all__ = ["FdTransferError", "open_fd_stream", "open_passed_fd", "open_unix_stream", "recv_fd", "send_fd"]

CONTROL_BYTE: Final[bytes] = b"V"


class FdTransferError(OSError):
    """
    No valid file descriptor arrived over the ancillary socket message.
    """


def send_fd(sock: socket.socket, fd: int, payload: bytes = CONTROL_BYTE) -> int:
    """
    Send open file descriptor ``fd`` over UNIX socket ``sock`` via ``SCM_RIGHTS``.

    :param sock: connected ``AF_UNIX`` socket.
    :param fd: open file descriptor to transfer.
    :param payload: non-empty control payload byte required by ancillary transfer.
    """
    fds = array.array("i", [fd])
    return sock.sendmsg([payload], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, fds)])


def recv_fd(sock: socket.socket) -> socket.socket:
    """
    Receive one passed file descriptor from ``sock`` and wrap it as a non-blocking socket.

    :param sock: connected ``AF_UNIX`` socket.
    :raises FdTransferError: if no descriptor was delivered.
    """
    fds = array.array("i")
    _msg, ancdata, _flags, _addr = sock.recvmsg(16, socket.CMSG_SPACE(fds.itemsize))
    for level, kind, data in ancdata:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds.frombytes(data[: len(data) - (len(data) % fds.itemsize)])
    if not fds:
        raise FdTransferError("no file descriptor in ancillary message")

    received = socket.socket(fileno=fds[0])
    received.setblocking(False)
    return received


async def open_fd_stream(fd: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    Wrap an already-open socket file descriptor (for example from libvirt FD passing) as asyncio streams.

    :param fd: connected socket file descriptor owned by the caller.
    """
    passed = socket.socket(fileno=fd)
    passed.setblocking(False)
    try:
        return await asyncio.open_connection(sock=passed)
    except BaseException:
        passed.close()
        raise


async def open_passed_fd(broker_path: Path) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    Connect to a local ``SCM_RIGHTS`` broker socket, receive a console FD and wrap it in asyncio streams.

    :param broker_path: UNIX socket path of the FD-passing broker.
    """

    def _connect_and_recv() -> socket.socket:
        """
        Connect to the broker and receive the passed socket descriptor.

        :raises OSError: If connecting or receiving fails.
        :return: Socket received from the broker.
        """
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(broker_path))
            return recv_fd(client)

    passed = await asyncio.to_thread(_connect_and_recv)
    try:
        return await asyncio.open_connection(sock=passed)
    except BaseException:
        passed.close()
        raise


async def open_unix_stream(socket_path: Path) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """
    Open an asyncio stream directly to a libvirt VNC UNIX socket.

    :param socket_path: host path of the libvirt VNC UNIX socket.
    """
    return await asyncio.open_unix_connection(str(socket_path))

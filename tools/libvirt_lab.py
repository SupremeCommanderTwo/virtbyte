"""
Isolated libvirt session shared by the live labs.
"""

import asyncio
import os
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.xml.network import Network, NetworkBridge, NetworkForward
from libvirtpy.xml.storage.pool import Pool, PoolTarget

__all__ = ["create_resources", "lab_session"]


@asynccontextmanager
async def lab_session(root: Path, libvirtd: str, idle_seconds: int) -> AsyncIterator[AsyncLibvirtClient]:
    """
    Run a temporary session daemon and release each acquired resource on exit.

    :param root: short working directory for Unix socket paths.
    :param libvirtd: daemon executable.
    :param idle_seconds: inactivity timeout in seconds.
    :yields: The connected client for the isolated libvirt daemon.
    """
    cfg_dir, cache_dir, run_dir = root / "c", root / "k", root / "r"
    for directory in (cfg_dir, cache_dir, run_dir):
        directory.mkdir(mode=0o700)

    env = dict(
        os.environ,
        HOME=str(root),
        XDG_CONFIG_HOME=str(cfg_dir),
        XDG_CACHE_HOME=str(cache_dir),
        XDG_RUNTIME_DIR=str(run_dir),
    )
    async with AsyncExitStack() as stack:
        _set_runtime_dir(stack, run_dir)
        proc = await _start_daemon(libvirtd, idle_seconds, env)
        stack.push_async_callback(_stop, proc)
        await _wait_for_socket(run_dir / "libvirt" / "libvirt-sock")

        client = await AsyncLibvirtClient.open("qemu:///session", reconnect=False)
        stack.push_async_callback(client.close)
        try:
            yield client
        finally:
            for domain in await client.list_domains():
                await client.undefine_domain(domain)


async def create_resources(
    client: AsyncLibvirtClient, pool_dir: Path, pool_name: str, network_name: str
) -> tuple[Pool, Network]:
    """
    Create a directory pool and a bridge on loopback.

    :param client: isolated libvirt session.
    :param pool_dir: fresh storage directory.
    :param pool_name: lab pool name.
    :param network_name: lab bridge network name.
    """
    await asyncio.to_thread(pool_dir.mkdir)
    pool = await client.define_pool(Pool(type="dir", name=pool_name, target=PoolTarget(path=str(pool_dir))))
    await client.start_pool(pool)

    net = await client.define_network(
        Network(name=network_name, forward=NetworkForward(mode="bridge"), bridge=NetworkBridge(name="lo"))
    )
    await client.start_network(net)
    return pool, net


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """
    Reap the daemon even if it did not complete startup.

    :param proc: lab daemon.
    """
    with suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 10)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


def _set_runtime_dir(stack: AsyncExitStack, directory: Path) -> None:
    """
    Set the session runtime directory and restore the previous environment on exit.

    :param stack: cleanup stack owning the session lease.
    :param directory: temporary libvirt runtime directory.
    """
    previous = os.environ.get("XDG_RUNTIME_DIR")
    if previous is None:
        stack.callback(os.environ.pop, "XDG_RUNTIME_DIR", None)
    else:
        stack.callback(os.environ.__setitem__, "XDG_RUNTIME_DIR", previous)

    os.environ["XDG_RUNTIME_DIR"] = str(directory)


async def _start_daemon(libvirtd: str, idle_seconds: int, env: dict[str, str]) -> asyncio.subprocess.Process:
    """
    Start the isolated libvirt session daemon.

    :param libvirtd: daemon executable.
    :param idle_seconds: inactivity timeout.
    :param env: isolated subprocess environment.
    """
    return await asyncio.create_subprocess_exec(
        libvirtd,
        f"--timeout={idle_seconds}",
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def _wait_for_socket(sock: Path) -> None:
    """
    Wait until ``libvirtd`` creates its UNIX socket.

    :param sock: expected ``libvirt-sock`` path.
    """
    deadline = time.monotonic() + 10.0
    # layout-while: Poll socket creation until the monotonic startup deadline.
    while time.monotonic() < deadline:
        if await asyncio.to_thread(sock.exists):
            return
        await asyncio.sleep(0.05)

    raise TimeoutError(f"libvirtd did not create {sock}")

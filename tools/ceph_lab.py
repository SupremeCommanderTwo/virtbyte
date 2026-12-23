#!/usr/bin/env python3
"""
Ceph / RBD environment probe for Virtbyte hosts.

Reports whether ``ceph``, ``rbd``, and Python ``rados`` bindings are available on this
machine; Ceph/RBD verification requires an external Ceph cluster or container lab.
"""

import importlib.util
import shutil
import subprocess

__all__ = ["main", "probe_ceph_support"]


def probe_ceph_support() -> dict[str, object]:
    """
    Check local Ceph/RBD tooling and optional ``rados`` Python module availability.
    """
    ceph_bin = shutil.which("ceph")
    rbd_bin = shutil.which("rbd")
    rados_spec = importlib.util.find_spec("rados")
    cluster_fsid: str | None = None

    if ceph_bin is not None:
        result = subprocess.run([ceph_bin, "fsid"], capture_output=True, text=True, check=False, timeout=5)  # noqa: S603
        if result.returncode == 0:
            cluster_fsid = result.stdout.strip() or None

    return {
        "ceph_cli": ceph_bin,
        "rbd_cli": rbd_bin,
        "python_rados": rados_spec is not None,
        "cluster_fsid": cluster_fsid,
    }


def main() -> None:
    """
    Print local Ceph/RBD capability status and exit cleanly.
    """
    status = probe_ceph_support()
    print(f"Ceph probe: {status}")
    if not status["python_rados"]:
        print("NOTE: Slice 15 (Ceph/RBD) requires librados bindings and a Ceph cluster (see PLAN.md).")


if __name__ == "__main__":
    main()

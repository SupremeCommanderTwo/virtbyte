"""
Shared node registration for backend HTTP tests.
"""

from uuid import UUID

from harness import LocalBackend

from virtbyte_backend.models import DEFAULT_CLUSTER_ID, Node


async def add_node(local: LocalBackend, name: str = "kvm1") -> UUID:
    node = Node(
        cluster_id=DEFAULT_CLUSTER_ID,
        name=name,
        endpoint="https://127.0.0.1:8443",
        certificate_sha256=name.encode().ljust(32, b"x"),
    )
    async with local.services.database.transaction() as session:
        session.add(node)
    return node.id

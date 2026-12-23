"""
Project security groups and host link bond management coordinator.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import (
    InvalidRequestError,
    NetworkingConflictError,
    NodeUnavailableError,
    ProjectNotFoundError,
    SecurityGroupNotFoundError,
    VirtualNetworkNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import HostBond, Node, SecurityGroup
from virtbyte_backend.repositories.networking import NetworkingRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.networking import HostBondCreate, HostBondView, SecurityGroupCreate, SecurityGroupView
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.networking.port import NetworkAgentPort, require_agent, require_network_host
from virtbyte_contracts.networking import HostBondCreateSpec, SecurityGroupSpec, SecurityRuleSpec

__all__ = ["SecurityAndBondCoordinator"]


class SecurityAndBondCoordinator:
    """
    Handles security group CRUD/nwfilter sync and host Linux bond CRUD.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agent: NetworkAgentPort | None,
    ) -> None:
        """
        Bind repositories and host agent port.

        :param session: shared request database session.
        :param admission: node freshness checker.
        :param agent: optional agent mTLS client.
        """
        self._repo = NetworkingRepository(session)
        self._nodes = NodeRepository(session)
        self._projects = ProjectRepository(session)
        self._admission = admission
        self._agent = agent

    async def list_security_groups(
        self,
        project_id: UUID,
        *,
        visible_to_user_id: UUID | None = None,
        shared_ids: set[UUID] | None = None,
    ) -> list[SecurityGroupView]:
        """
        Return security groups defined in ``project_id`` visible to the caller.

        :param project_id: project UUID.
        :param visible_to_user_id: optional user UUID restricting visibility when scoped to own.
        :param shared_ids: explicit ACL-shared security group UUIDs.
        :return: Security groups defined in ``project_id`` visible to the caller.
        """
        rows = await self._repo.list_security_groups(
            project_id,
            visible_to_user_id=visible_to_user_id,
            shared_ids=shared_ids,
        )
        return [SecurityGroupView.of(group) for group in rows]

    async def create_security_group(
        self,
        project_id: UUID,
        *,
        body: SecurityGroupCreate,
        owner_user_id: UUID | None = None,
    ) -> SecurityGroupView:
        """
        Create a project security group containing typed directional rules.

        :param project_id: project UUID.
        :param body: the requested operation parameters.
        :param owner_user_id: optional creator user UUID recorded as owner.
        """
        if await self._projects.get(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        if await self._repo.security_group_name_taken(project_id, body.name):
            raise NetworkingConflictError(f"security group {body.name} already exists")

        group = SecurityGroup(
            project_id=project_id,
            owner_user_id=owner_user_id,
            name=body.name,
            description=body.description,
            rules=[rule.model_dump(mode="json") for rule in body.rules],
        )
        await self._repo.add_security_group(group)
        return SecurityGroupView.of(group)

    async def delete_security_group(self, project_id: UUID, group_id: UUID) -> None:
        """
        Delete a project security group.

        :param project_id: project UUID.
        :param group_id: security group UUID.
        """
        group = await self._repo.lock_security_group(project_id, group_id)
        if group is None:
            raise SecurityGroupNotFoundError(str(group_id))

        await self._repo.delete_security_group(group)

    async def apply_security_group_to_node(self, project_id: UUID, group_id: UUID, node_id: UUID) -> SecurityGroupView:
        """
        Compile a project security group and push its nwfilter definition onto ``node_id``.

        :param project_id: project UUID.
        :param group_id: security group UUID.
        :param node_id: destination host node UUID.
        """
        group = await self._repo.lock_security_group(project_id, group_id)
        if group is None:
            raise SecurityGroupNotFoundError(str(group_id))

        node = await require_network_host(self._nodes, self._admission, node_id)
        spec = SecurityGroupSpec(
            name=group.name,
            rules=[SecurityRuleSpec.model_validate(rule) for rule in (group.rules or [])],
        )
        agent = require_agent(self._agent)
        try:
            await agent.define_security_group(node.endpoint, pin=node.certificate_sha256, spec=spec)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        return SecurityGroupView.of(group)

    async def list_bonds(self, *, node_id: UUID | None = None) -> list[HostBondView]:
        """
        List managed host link bonds across nodes or on one node.

        :param node_id: optional host node UUID filter.
        :return: The list of managed host link bonds across nodes or on one node.
        """
        return [HostBondView.of(bond) for bond in await self._repo.list_bonds(node_id=node_id)]

    async def create_bond(self, body: HostBondCreate) -> HostBondView:
        """
        Validate, push to the host agent, and record a Linux link bond interface.

        :param body: host bond configuration request.
        """
        node = await require_network_host(self._nodes, self._admission, body.node_id)
        if await self._repo.find_bond_by_node_and_name(node.id, body.name) is not None:
            raise NetworkingConflictError(f"bond {body.name} already exists on node")

        try:
            spec = HostBondCreateSpec(
                name=body.name,
                mode=body.mode,
                members=body.members,
                mtu=body.mtu,
                miimon_ms=body.miimon_ms,
                ipv4_cidr=body.ipv4_cidr,
            )
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error

        agent = require_agent(self._agent)
        try:
            applied = await agent.define_bond(node.endpoint, pin=node.certificate_sha256, spec=spec)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        bond = HostBond(
            cluster_id=node.cluster_id,
            node_id=node.id,
            name=applied.name,
            mode=spec.mode,
            members=spec.members,
            mtu=spec.mtu,
            miimon_ms=spec.miimon_ms,
            ipv4_cidr=spec.ipv4_cidr,
            state="ACTIVE" if applied.active else "INACTIVE",
        )
        await self._repo.add_bond(bond)
        return HostBondView.of(bond)

    async def delete_bond(self, bond_id: UUID) -> None:
        """
        Destroy a managed host link bond on its agent and delete its record.

        :param bond_id: host bond UUID.
        """
        bond = await self._repo.lock_bond(bond_id)
        if bond is None:
            raise VirtualNetworkNotFoundError(str(bond_id))

        node = await self._nodes.get(bond.node_id)
        await _delete_remote_bond(self._agent, node, bond.name)

        await self._repo.delete_bond(bond)


async def _delete_remote_bond(agent: NetworkAgentPort | None, node: Node | None, name: str) -> None:
    """
    Delete bond interface ``name`` from ``node`` when an active agent channel exists.

    :param agent: optional agent mTLS port.
    :param node: host node row, if found.
    :param name: Linux bond interface name.
    """
    if agent is None or node is None:
        return

    if node.revoked:
        return

    try:
        await agent.delete_bond(node.endpoint, pin=node.certificate_sha256, name=name)
    except AgentError as error:
        raise NodeUnavailableError(str(error)) from error

"""
Application service for cluster-wide Distributed Virtual Switches, Port Groups, and host reconciliation.
"""

import contextlib
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.vds import validate_portgroup_input
from virtbyte_backend.errors import ClusterNotFoundError, DuplicateError, InvalidRequestError, NetworkingConflictError
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import DistributedPortGroup, DistributedSwitch, DistributedSwitchHostState, Node
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.vds import VdsRepository
from virtbyte_backend.schemas.vds import (
    DistributedPortGroupCreate,
    DistributedPortGroupUpdate,
    DistributedPortGroupView,
    DistributedSwitchCreate,
    DistributedSwitchHostStateView,
    DistributedSwitchReconcileResult,
    DistributedSwitchUpdate,
    DistributedSwitchView,
)
from virtbyte_backend.services import vds_helpers
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.networking.port import NetworkAgentPort
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN
from virtbyte_contracts.networking import VirtualNetworkCreateSpec

__all__ = ["VdsService"]


class VdsService:
    """
    Manages cluster-wide vDS definitions, port groups, and per-host libvirt network reconciliation.
    """

    # layout-parameters: vDS needs its transaction, admission, network transport, freshness policy and clock.
    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agents: NetworkAgentPort | None,
        policy: FreshnessPolicy,
        clock: Clock,
    ) -> None:
        """
        Bind database repositories, freshness policy, and agent transport.

        :param session: request database session.
        :param admission: node freshness verifier.
        :param agents: optional mTLS agent port.
        :param policy: node online/offline freshness policy.
        :param clock: current UTC clock.
        """
        self._vds = VdsRepository(session)
        self._clusters = ClusterRepository(session)
        self._audit = AuditRepository(session)

        self._admission = admission
        self._agents = agents
        self._policy = policy
        self._clock = clock

    async def list_switches(self, *, cluster_id: UUID | None = None) -> list[DistributedSwitchView]:
        """
        List distributed virtual switches with their port groups and host reconciliation states.

        :param cluster_id: optional cluster UUID filter.
        :return: The list of distributed virtual switches with their port groups and host reconciliation states.
        """
        switches = await self._vds.list_switches(cluster_id=cluster_id)
        return await self._hydrate_switches(switches)

    async def create_switch(self, body: DistributedSwitchCreate, *, audit: AuditContext) -> DistributedSwitchView:
        """
        Create a cluster vDS (and initial port groups), then optionally reconcile active hosts immediately.

        :param body: vDS creation specification.
        :param audit: actor and request correlation ID.

        """
        if await self._clusters.get(body.cluster_id) is None:
            raise ClusterNotFoundError(str(body.cluster_id))

        portgroups_in = body.portgroups or [DistributedPortGroupCreate(name="default-vm", is_default=True)]
        for pg in portgroups_in:
            vds_helpers.validate_pg_create(pg)

        switch = vds_helpers.switch_model_from_create(body)
        try:
            await self._vds.add_switch(switch)
        except DuplicateError as error:
            raise NetworkingConflictError(str(error)) from error

        for idx, pg_req in enumerate(portgroups_in):
            is_default = pg_req.is_default or (idx == 0 and not any(item.is_default for item in portgroups_in))
            if is_default:
                await self._vds.clear_default_portgroup(switch.id)

            await self._vds.add_portgroup(vds_helpers.pg_model_from_create(switch.id, pg_req, force_default=is_default))

        self._audit_vds(switch, "vds.create", audit=audit, name=switch.name, bridge=switch.bridge_name)
        if body.reconcile_immediately and self._agents is not None:
            await self.reconcile_switch(switch.id, audit=audit)

        [hydrated] = await self._hydrate_switches([switch])
        return hydrated

    async def update_switch(
        self, switch_id: UUID, body: DistributedSwitchUpdate, *, audit: AuditContext
    ) -> DistributedSwitchView:
        """
        Update vDS properties (MTU, bridge/uplink, L2 security policies) and increment its version.

        :param switch_id: target vDS UUID.
        :param body: fields to update.
        :param audit: actor and request correlation ID.

        """
        switch = await self._require_switch(switch_id)
        vds_helpers.apply_switch_update(switch, body)
        self._audit_vds(switch, "vds.update", audit=audit, version=switch.version)
        [hydrated] = await self._hydrate_switches([switch])
        return hydrated

    async def delete_switch(self, switch_id: UUID, *, audit: AuditContext) -> None:
        """
        Remove a vDS libvirt network from reconciled cluster hosts and delete the switch record.

        :param switch_id: target vDS UUID.
        :param audit: actor and request correlation ID.

        """
        switch = await self._require_switch(switch_id)
        states = await self._vds.list_host_states([switch.id])
        nodes_by_id = {node.id: node for node in await self._vds.cluster_nodes(switch.cluster_id)}

        if self._agents is not None:
            for st in states:
                node = nodes_by_id.get(st.node_id)
                if node is None or st.libvirt_network_uuid is None:
                    continue

                with contextlib.suppress(AgentError):
                    await self._agents.delete_network(
                        node.endpoint, pin=node.certificate_sha256, network_uuid=st.libvirt_network_uuid
                    )

        self._audit_vds(switch, "vds.delete", audit=audit, name=switch.name)
        await self._vds.delete_switch(switch)

    async def add_portgroup(
        self, switch_id: UUID, body: DistributedPortGroupCreate, *, audit: AuditContext
    ) -> DistributedPortGroupView:
        """
        Add a port group to ``switch_id`` and increment switch version so hosts mark as needing sync.

        :param switch_id: target vDS UUID.
        :param body: port group VLAN, QoS, and RX-filter settings.
        :param audit: actor and request correlation ID.

        """
        switch = await self._require_switch(switch_id)
        vds_helpers.validate_pg_create(body)
        if body.is_default:
            await self._vds.clear_default_portgroup(switch.id)

        pg = vds_helpers.pg_model_from_create(switch.id, body, force_default=body.is_default)
        try:
            await self._vds.add_portgroup(pg)
        except DuplicateError as error:
            raise NetworkingConflictError(str(error)) from error

        switch.version += 1
        self._audit_vds(switch, "vds.portgroup.add", audit=audit, portgroup=pg.name, version=switch.version)
        return DistributedPortGroupView.of(pg)

    async def update_portgroup(
        self, switch_id: UUID, portgroup_id: UUID, body: DistributedPortGroupUpdate, *, audit: AuditContext
    ) -> DistributedPortGroupView:
        """
        Modify a port group's VLAN or QoS policies and increment switch version.

        :param switch_id: vDS UUID.
        :param portgroup_id: port group UUID.
        :param body: port group update payload.
        :param audit: actor and request correlation ID.

        """
        switch = await self._require_switch(switch_id)
        pg = await self._require_pg(switch.id, portgroup_id)

        vds_helpers.apply_pg_update(pg, body)
        try:
            validate_portgroup_input(vds_helpers.pg_input_from_model(pg))
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error

        if body.is_default:
            await self._vds.clear_default_portgroup(switch.id)
            pg.is_default = True

        switch.version += 1
        self._audit_vds(switch, "vds.portgroup.update", audit=audit, portgroup_id=str(pg.id), version=switch.version)
        return DistributedPortGroupView.of(pg)

    async def delete_portgroup(self, switch_id: UUID, portgroup_id: UUID, *, audit: AuditContext) -> None:
        """
        Remove a port group from ``switch_id`` and increment switch version.

        :param switch_id: vDS UUID.
        :param portgroup_id: port group UUID.
        :param audit: actor and request correlation ID.

        """
        switch = await self._require_switch(switch_id)
        pg = await self._require_pg(switch.id, portgroup_id)

        await self._vds.delete_portgroup(pg)
        switch.version += 1
        self._audit_vds(
            switch, "vds.portgroup.delete", audit=audit, portgroup_id=str(portgroup_id), version=switch.version
        )

    async def reconcile_switch(self, switch_id: UUID, *, audit: AuditContext) -> DistributedSwitchReconcileResult:
        """
        Push the vDS libvirt definition with all port groups to every node in ``switch.cluster_id``.

        :param switch_id: target vDS UUID.
        :param audit: actor and request correlation ID.

        """
        switch = await self._require_switch(switch_id)
        portgroups = await self._vds.list_portgroups([switch.id])
        spec = vds_helpers.compile_switch_spec(switch, portgroups)

        nodes = await self._vds.cluster_nodes(switch.cluster_id)
        now = self._clock()
        views: list[DistributedSwitchHostStateView] = []
        synced = 0
        failed = 0

        for node in nodes:
            state = await self._reconcile_node(switch, node, spec, now)
            if state.status == "SYNCED":
                synced += 1
            else:
                failed += 1

            views.append(
                DistributedSwitchHostStateView.build(
                    node=node,
                    node_status=vds_helpers.node_status_label(node, now, self._policy),
                    switch_version=switch.version,
                    state=state,
                )
            )

        self._audit_vds(switch, "vds.reconcile", audit=audit, synced=synced, failed=failed)
        return DistributedSwitchReconcileResult(
            switch_id=switch.id,
            switch_version=switch.version,
            synced_count=synced,
            failed_count=failed,
            host_states=views,
        )

    async def _reconcile_node(
        self, switch: DistributedSwitch, node: Node, spec: VirtualNetworkCreateSpec, now: datetime
    ) -> DistributedSwitchHostState:
        """
        Apply a compiled vDS spec onto one cluster node and update its sync state row.

        :param switch: distributed switch being reconciled.
        :param node: cluster member node.
        :param spec: compiled ``VirtualNetworkCreateSpec``.
        :param now: current UTC timestamp.
        """
        row = await self._vds.find_host_state(switch.id, node.id)
        if row is None:
            row = DistributedSwitchHostState(switch_id=switch.id, node_id=node.id)

        if self._agents is None:
            row.status = "FAILED"
            row.last_error = "agent client is not configured"
            await self._vds.save_host_state(row)
            return row

        try:
            self._admission.require_fresh(node)
            if CAPABILITY_NETWORK_ADMIN not in (node.capabilities or []):
                raise InvalidRequestError(f"node lacks capability '{CAPABILITY_NETWORK_ADMIN}'")

            applied = await self._agents.define_network(node.endpoint, pin=node.certificate_sha256, spec=spec)
            row.libvirt_network_uuid = applied.network_uuid
            row.reconciled_version = switch.version

            row.status = "SYNCED"
            row.last_error = None
            row.last_synced_at = now
        except (AgentError, VirtbyteError) as error:
            row.status = "FAILED"
            row.last_error = str(error)

        await self._vds.save_host_state(row)
        return row

    async def _hydrate_switches(self, switches: list[DistributedSwitch]) -> list[DistributedSwitchView]:
        """
        Attach port groups and live cluster node sync views to each switch in ``switches``.

        :param switches: ORM distributed switch rows.
        """
        if not switches:
            return []

        switch_ids = [sw.id for sw in switches]
        pgs = await self._vds.list_portgroups(switch_ids)
        states = await self._vds.list_host_states(switch_ids)
        cluster_ids = {sw.cluster_id for sw in switches}
        nodes_by_cluster: dict[UUID, list[Node]] = {cid: await self._vds.cluster_nodes(cid) for cid in cluster_ids}

        return vds_helpers.build_switch_views(
            switches,
            inventory=vds_helpers.SwitchInventory(pgs, states, nodes_by_cluster),
            now=self._clock(),
            policy=self._policy,
        )

    async def _require_switch(self, switch_id: UUID) -> DistributedSwitch:
        """
        Fetch a switch by ID or raise ``InvalidRequestError``.

        :param switch_id: target vDS UUID.
        :return: A switch by ID or raise ``InvalidRequestError``.
        """
        switch = await self._vds.get_switch(switch_id)
        if switch is None:
            raise InvalidRequestError(f"distributed switch {switch_id} not found")

        return switch

    async def _require_pg(self, switch_id: UUID, portgroup_id: UUID) -> DistributedPortGroup:
        """
        Fetch a port group scoped to ``switch_id`` or raise ``InvalidRequestError``.

        :param switch_id: target vDS UUID.
        :param portgroup_id: target port group UUID.
        :return: A port group scoped to ``switch_id`` or raise ``InvalidRequestError``.
        """
        pg = await self._vds.get_portgroup(switch_id, portgroup_id)
        if pg is None:
            raise InvalidRequestError("port group not found on this distributed switch")

        return pg

    def _audit_vds(self, switch: DistributedSwitch, action: str, *, audit: AuditContext, **details: object) -> None:
        """
        Record a cluster-level management audit event for a vDS operation.

        :param switch: affected distributed switch.
        :param action: audit action identifier.
        :param audit: actor and request correlation ID.

        :param details: structured extra audit fields.
        """
        self._audit.management(
            ManagementAuditTarget(cluster_id=switch.cluster_id), action, audit, {"switch_id": str(switch.id), **details}
        )

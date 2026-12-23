import type {
  MyQuotasOverview,
  NetworkItem,
  NodeCapacityView,
  PlacementCapacityView,
  PoolCapacityView,
  PoolItem,
  UserQuotaStatusView,
} from "../api/types";
import { formatBytes } from "./format";
import { translate, type Locale } from "./i18n";

const MIB = 1024 ** 2;

/** A pool and a network on the same node, as a form offers it. */
export interface PlacementPair {
  key: string;
  pool: string;
  network: string;
  nodeId: string;
  nodeName: string;
  poolName: string;
  networkName: string;
  availableBytes: number;
  label: string;
}

export interface PlacementPairEvaluation {
  fit: boolean;
  reason: string | null;
  node: NodeCapacityView | undefined;
  pool: PoolCapacityView | undefined;
}

/** Every pool/network pair a VM can use: both must be on the same node. */
export function placementPairs(pools: PoolItem[], networks: NetworkItem[], locale: Locale = "en"): PlacementPair[] {
  return pools.flatMap((pool) =>
    networks
      .filter((network) => network.node_id === pool.node_id)
      .map((network) => ({
        key: `${pool.id}:${network.id}`,
        pool: pool.id,
        network: network.id,
        nodeId: pool.node_id,
        nodeName: pool.node_name,
        poolName: pool.name,
        networkName: network.name,
        availableBytes: pool.available_bytes,
        label: translate(locale, "coreUi.placement.pairLabel", {
          node: pool.node_name,
          pool: pool.name,
          free: formatBytes(pool.available_bytes, locale),
          network: network.name,
        }),
      }))
  );
}

/** Evaluate whether one node can run a new VM with the given compute size and flags. */
export function evaluateNodeComputeFit(
  node: NodeCapacityView,
  capacity: PlacementCapacityView,
  opts: {
    vcpus: number;
    memoryMib: number;
    fromImage?: boolean;
    cloudInit?: boolean;
    requireRetainedDisks?: boolean;
    locale?: Locale;
  }
): string | null {
  const locale = opts.locale ?? "en";
  if (!node.online) return translate(locale, "coreUi.placement.nodeOffline");
  if (node.maintenance) return translate(locale, "coreUi.placement.nodeMaintenance");
  if (!node.can_provision) return translate(locale, "coreUi.placement.agentNoProvision");
  if (opts.fromImage && !node.can_receive_images) return translate(locale, "coreUi.placement.agentNoImages");
  if (opts.cloudInit && !node.can_cloud_init) return translate(locale, "coreUi.placement.agentNoCloudInit");
  if (opts.requireRetainedDisks && !node.can_retained_disks) return translate(locale, "coreUi.placement.nodeNoRetainedDisks");
  if (capacity.require_kvm && !node.kvm) return translate(locale, "coreUi.placement.nodeNoKvm");
  if (node.architecture !== capacity.supported_architecture) {
    return translate(locale, "coreUi.placement.unsupportedArch", { arch: node.architecture });
  }
  if (opts.memoryMib * MIB > node.available_memory_bytes) {
    return translate(locale, "coreUi.placement.notEnoughMemory", {
      node: node.name,
      free: formatBytes(node.available_memory_bytes, locale),
    });
  }
  if (opts.vcpus > node.available_vcpus) {
    return translate(locale, "coreUi.placement.notEnoughCpus", {
      node: node.name,
      free: node.available_vcpus,
      need: opts.vcpus,
    });
  }
  return null;
}

/** Evaluate a single (node, pool, network) placement candidate against live capacity facts. */
export function evaluatePlacementPair(
  pair: PlacementPair,
  capacity: PlacementCapacityView,
  opts: {
    vcpus: number;
    memoryMib: number;
    diskBytes: number;
    fromImage: boolean;
    cloudInit: boolean;
    requiredPoolId: string | null;
    locale?: Locale;
  }
): PlacementPairEvaluation {
  const locale = opts.locale ?? "en";
  const node = capacity.nodes.find((n) => n.id === pair.nodeId);
  const pool = capacity.pools.find((p) => p.id === pair.pool);
  const network = capacity.networks.find((n) => n.id === pair.network);

  if (!node || !pool || !network) {
    return { fit: false, reason: translate(locale, "coreUi.placement.pairUnavailable"), node, pool };
  }
  if (opts.requiredPoolId && pair.pool !== opts.requiredPoolId) {
    return { fit: false, reason: translate(locale, "coreUi.placement.poolMismatchRetained"), node, pool };
  }

  const nodeReason = evaluateNodeComputeFit(node, capacity, {
    vcpus: opts.vcpus,
    memoryMib: opts.memoryMib,
    fromImage: opts.fromImage,
    cloudInit: opts.cloudInit,
    requireRetainedDisks: Boolean(opts.requiredPoolId),
    locale,
  });
  if (nodeReason) return { fit: false, reason: nodeReason, node, pool };

  if (!pool.supported || !pool.running) {
    return { fit: false, reason: translate(locale, "coreUi.placement.poolInactive"), node, pool };
  }
  if (!network.active) {
    return { fit: false, reason: translate(locale, "coreUi.placement.networkInactive"), node, pool };
  }
  if (pool.free_bytes < opts.diskBytes) {
    return {
      fit: false,
      reason: translate(locale, "coreUi.placement.poolNotEnoughSpace", {
        pool: pool.name,
        free: formatBytes(pool.free_bytes, locale),
        need: formatBytes(opts.diskBytes, locale),
      }),
      node,
      pool,
    };
  }
  return { fit: true, reason: null, node, pool };
}

/** Return active personal quotas that apply to a resource in a given project. */
export function relevantUserQuotas(myQuotas: MyQuotasOverview | undefined, projectId: string): UserQuotaStatusView[] {
  if (!myQuotas) return [];
  return [
    myQuotas.global_quota,
    myQuotas.project_quotas?.find((q) => q.project_id === projectId),
  ].filter((q): q is UserQuotaStatusView => Boolean(q));
}

/** Evaluate whether an existing VM can grow/change CPU or memory on its current node and quota. */
export function evaluateResizeRefusal(opts: {
  capacity: PlacementCapacityView | undefined;
  vm: { node_id: string; vcpus: number; memory_bytes: number; owner_user_id?: string | null };
  targetVcpus: number;
  targetMemoryMib: number;
  projectUsage?: { used_vcpus: number; max_vcpus: number; used_memory_bytes: number; max_memory_bytes: number };
  myQuotas?: MyQuotasOverview;
  projectId: string;
  locale?: Locale;
}): string | null {
  const { capacity, vm, targetVcpus, targetMemoryMib, projectUsage, myQuotas, projectId, locale = "en" } = opts;

  if (!Number.isFinite(targetVcpus) || targetVcpus < 1) {
    return translate(locale, "coreUi.placement.resizeMinVcpus");
  }
  if (!Number.isFinite(targetMemoryMib) || targetMemoryMib < 64) {
    return translate(locale, "coreUi.placement.resizeMinMemory");
  }

  const targetMemBytes = targetMemoryMib * MIB;

  if (projectUsage) {
    const otherVcpus = Math.max(0, projectUsage.used_vcpus - vm.vcpus);
    const otherMem = Math.max(0, projectUsage.used_memory_bytes - vm.memory_bytes);
    if (otherVcpus + targetVcpus > projectUsage.max_vcpus) {
      return translate(locale, "coreUi.placement.resizeProjectVcpuQuota", {
        max: Math.max(0, projectUsage.max_vcpus - otherVcpus),
      });
    }
    if (otherMem + targetMemBytes > projectUsage.max_memory_bytes) {
      return translate(locale, "coreUi.placement.resizeProjectMemoryQuota", {
        max: formatBytes(Math.max(0, projectUsage.max_memory_bytes - otherMem), locale),
      });
    }
  }

  if (myQuotas && (!vm.owner_user_id || !myQuotas.user_id || vm.owner_user_id === myQuotas.user_id)) {
    const deltaVcpus = targetVcpus - vm.vcpus;
    const deltaMem = targetMemBytes - vm.memory_bytes;
    for (const q of relevantUserQuotas(myQuotas, projectId)) {
      if (deltaVcpus > 0 && q.max_vcpus != null && q.used.vcpus + deltaVcpus > q.max_vcpus) {
        return translate(locale, "coreUi.placement.resizeUserVcpuQuota", {
          used: q.used.vcpus,
          max: q.max_vcpus,
        });
      }
      if (deltaMem > 0 && q.max_memory_bytes != null && q.used.memory_bytes + deltaMem > q.max_memory_bytes) {
        return translate(locale, "coreUi.placement.resizeUserMemoryQuota", {
          used: formatBytes(q.used.memory_bytes, locale),
          max: formatBytes(q.max_memory_bytes, locale),
        });
      }
    }
  }

  const node = capacity?.nodes.find((n) => n.id === vm.node_id);
  if (node) {
    if (!node.online) {
      return translate(locale, "coreUi.placement.resizeHostOffline", { node: node.name });
    }
    const maxVcpus = node.available_vcpus + vm.vcpus;
    const maxMem = node.available_memory_bytes + vm.memory_bytes;
    if (targetMemBytes > maxMem) {
      return translate(locale, "coreUi.placement.resizeHostMemory", {
        node: node.name,
        max: formatBytes(maxMem, locale),
      });
    }
    if (targetVcpus > maxVcpus) {
      return translate(locale, "coreUi.placement.resizeHostVcpus", {
        node: node.name,
        max: maxVcpus,
      });
    }
  }

  return null;
}

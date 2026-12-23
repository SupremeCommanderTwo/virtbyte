# VM inventory and events

Discovery is read-only. A domain libvirt reports is an *observation*, not an adopted
or managed VM; adoption comes with the task engine (Phase 4).

## How the inventory is built

Each successful poll of a node reconciles `discovered_vms` for that node inside the
same transaction as the node's observation, under the node's row lock:

- a new domain is stored and a `vm.discovered` event recorded;
- a domain that is gone from a **complete** scan is deleted and a `vm.removed` event
  recorded (with its name, so it stays identifiable);
- a changed power state records `vm.state_changed` with `previous` and `current`;
  name, vCPU and memory changes update the row silently;
- a scan whose hypervisor collector failed changes nothing: a failure is never read
  as "the host has no VMs". The VMs of such a node are returned with `stale: true`.

An empty, successful scan does remove every VM of the node. A domain UUID repeated
within one scan keeps its last entry; the same UUID on two nodes (shared storage) is
two rows, because a row is "this node reports this domain".

Node connectivity changes are events too: `node.connection_lost` on the first failed
poll after contact, `node.connection_restored` on the next success. Consecutive
failures record nothing more. Offline/suspect are derived from time and have no event.

After upgrading from Phase 2 the first poll records `vm.discovered` for every VM, as
no rows existed before.

## API (platform admins only)

- `GET /api/v1/vms?cluster_id&node_id&state&q&limit&after` — across clusters unless
  filtered. `q` is a case-insensitive substring of the name; `%` and `_` are literal.
  Ordered by inventory id; `next_after` is the cursor.
- `GET /api/v1/vms/{id}`.
- `GET /api/v1/events?cluster_id&node_id&kind&limit&before` — newest first;
  `next_before` is the cursor.

## Retention

Events are pruned after each polling round to `VIRTBYTE_EVENT_RETENTION_DAYS`
(default 30, 1 to 3650). The `discovered_vms` table holds only the current state.

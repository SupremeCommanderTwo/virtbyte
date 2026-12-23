# Adoption, power actions and durable tasks

Phase 4 lets the platform take responsibility for an **existing libvirt guest**
(adoption) and start or gracefully shut it down. It creates no domains, disks or
networks.

## Enable an agent deliberately

Guest changes are off by default. Give the agent libvirt write access, then set:

```text
VIRTBYTE_AGENT_ALLOW_VM_ACTIONS=true
VIRTBYTE_AGENT_STATE_DIR=...            # an enrolled identity; the journal goes to <state>/operations
# or, with manually provisioned certificates:
VIRTBYTE_AGENT_NODE_ID=<node uuid>
VIRTBYTE_AGENT_OPERATION_STATE_DIR=...  # durable, private (0700), owned by the agent user
```

The agent then serves `POST /v1/commands` and lists `vm-actions-v1` in its
observations. The backend refuses adoption and actions for a node without that
capability, without fresh contact (online or degraded), or revoked. Starts are also
refused while the node is in maintenance; shutdowns are not. Never share a journal
between nodes or delete it to get past an ownership check.

## Flow

1. **Adopt** (platform admin): on *Virtual machines*, choose **Adopt…** and a project.
   The backend, under the project's row lock, checks quota (VMs, vCPUs, memory; counts
   stopped and pending VMs too), that no managed VM owns the guest, and that the node
   reported it; then commits the VM, its reservation, a `claim` task, the idempotency
   record and an event in one transaction. Response: `202` with the task.
2. The **claim** command makes the agent verify the guest exists and bind
   `vm_id ↔ guest ↔ project ↔ node` in its SQLite journal. Power is untouched.
3. **Start / graceful shutdown** (project operator or admin): `POST .../vms/{vm}/actions`
   with `expected_generation`. The response records *intent*; the task shows the
   outcome. A shutdown waits up to 10 s for the guest, then reports `waiting-for-guest`
   and is retried; it depends on the guest cooperating. Paused, crashed and unknown
   guests are refused, never resumed or forced.

Every mutation requires `Idempotency-Key` (1-128 chars) plus the CSRF proof. The key is
scoped to project, actor and operation; the same key and body returns the original task
(`replayed: true`), a different body is `409`. A stale `expected_generation` is `409`.
A VM has at most one unfinished task (a database index enforces it).

## Delivery and failure semantics

The backend pushes commands (the Rust agent pulled them). The **task engine** claims due
tasks with `FOR UPDATE SKIP LOCKED` and a 45 s lease, sends the command over pinned
mTLS (the pin is verified at the end of the handshake, before any byte is sent), and
records the answer. No transaction spans a call to an agent.

- The command and its id never change across deliveries. The agent journals the command
  *before* touching libvirt; a finished command answers again from the journal, an
  interrupted one is re-examined against the actual power state. Equal generations need
  the same command id; older generations and reused ids with other content are refused.
  There is no exactly-once claim.
- `succeeded` is accepted only with the expected power state (running after a start,
  off after a shutdown). Anything else, or an answer for a different command, is treated
  as retryable and never completes the task.
- `retryable` (libvirt error, timeout, guest not yet off, agent unreachable) waits with
  exponential backoff and jitter (max 60 s). A timeout does not prove nothing happened.
- After 8 deliveries, or when the 5 minute deadline passes before a delivery, the task is
  **held**: it stays `WAITING` with `requires_operator`, keeps excluding other tasks for
  that VM and its reservation, and is never delivered again automatically. The UI shows
  *Recovery required*. It does not mean the guest stopped or failed.
- `failed` (guest missing, not claimed, stale generation, refused state) is final. A failed
  claim keeps its reservation: the only record of ownership is not released automatically.
- Late or duplicate answers (after a lease was reclaimed) are ignored.
- Maintenance leaves queued starts undelivered (`PENDING`) until it ends; their deadline
  keeps running, so one that waits too long is held at the next claim.

## Administrator retry

`POST .../tasks/{task}/retry` with `{"expected_generation", "reason"}` repeats a held
**start or shutdown** after the cause was repaired. Platform authority is rechecked under
lock. In one transaction the held task becomes `SUPERSEDED` (history kept), the VM
generation advances and a successor task with `retry_of` and the reason is created. It
cannot change the operation or target, and each task gets at most one successor.
Superseding is replaced intent, not proof that the earlier execution stopped.

## Not implemented

Cancellation, force-stop, deletion, releasing reservations of failed adoptions, moving a
VM between nodes/projects, desired-state drift reconciliation, journal archival (the
journal stops at 100,000 commands), RBD identity checks (Phase 5). The task engine runs
in every backend replica; `SKIP LOCKED` keeps tasks from being claimed twice, but leases
and a single agent's one-at-a-time executor are the only fencing.

## Validation

`uv run pytest` covers the journal, executor, engine, API and quotas with libvirtpy's
fake daemon and real TLS. The claim path was also run read-only against the host's
real libvirtd (existing guests were claimed in a throwaway journal, nothing started or
stopped). Start and shutdown have not been run against a real hypervisor.

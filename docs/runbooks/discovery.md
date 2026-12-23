# Host Discovery, Registration & Operator Recovery Runbook

## 1. Host Registration (`node register`)
For hosts with pre-provisioned mTLS certificates (outside single-use invitations):

```bash
uv run virtbyte-backend node register <cluster-id> <node-name> https://<host>:8443 --cert /path/to/agent.crt
```

Or via HTTP (`POST /api/v1/nodes/register`, platform admin + CSRF required).

## 2. Certificate Replacement & Renewal
- **Operator replacement** (`node replace-certificate` or `POST /api/v1/nodes/{node_id}/certificate`):
  ```bash
  uv run virtbyte-backend node replace-certificate <node-id> --version <config-version> --cert /path/to/new-agent.crt
  ```
- **Agent-initiated renewal** (`virtbyte-agent renew` -> `POST /agent/v1/renew`):
  Proves possession of the currently trusted private key matching `certificate_sha256`, receives a fresh 30-day leaf certificate from `NodeIssuer`, and atomically swaps `certificate.pem` (and optionally `key.pem` with `--rotate-key`).

## 3. Held-Task Operator Recovery
When delivery retries exhaust or a task is ambiguous (`requires_operator = true`):
- List held tasks: `uv run virtbyte-backend tasks held` (or `GET /api/v1/nodes/tasks/held`).
- Retry safe `start`/`shutdown` tasks after host verification:
  ```bash
  uv run virtbyte-backend tasks retry <task-id> --reason "verified guest state on host"
  ```
- Retire unrecoverable held tasks to unblock the VM:
  ```bash
  uv run virtbyte-backend tasks fail <task-id> --reason "abandoned after manual intervention"
  ```

## 4. Discovery & Reconciliation Limits
- The collector polls active nodes every `collector_interval_seconds`; stale or failing scans never overwrite good inventory.
- `ReconciliationService` compares `ManagedVm` desired state against `DiscoveredVm` observations, surfacing `POWER_MISMATCH`, `MISSING_DOMAIN`, `SIZE_MISMATCH`, and `UNEXPECTED_DOMAIN` drift on `GET /vms` and queueing bounded repairs via `POST /api/v1/projects/{project_id}/vms/{vm_id}/reconcile`.

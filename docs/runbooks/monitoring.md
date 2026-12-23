# Monitoring

The backend exposes aggregate Prometheus metrics at `GET /metrics`. Prometheus stores the
series and Grafana draws them. Metrics never authorize placement, ownership or recovery:
PostgreSQL stays the source of truth.

## Enable

```bash
mkdir -p deploy/secrets
openssl rand -hex 32 > deploy/secrets/metrics.token && chmod 0444 deploy/secrets/metrics.token
openssl rand -hex 12 > deploy/secrets/grafana.password
docker compose -f deploy/compose.yaml -f deploy/compose.monitoring.yaml \
  --env-file deploy/.env up -d
```

Prometheus (`127.0.0.1:59090`) and Grafana (`127.0.0.1:53000`, user `admin`, the password
file) bind to loopback only; put authentication in front before exposing them. Grafana is
provisioned with the `virtbyte-prometheus` datasource and the **Virtbyte control plane**
dashboard (17 panels) in the **Virtbyte** folder. Prometheus keeps 15 days or about 2 GB and
loads eight alert rules (`deploy/monitoring/alerts.yml`).

Natively, set `VIRTBYTE_METRICS_TOKEN_FILE` to a file owned by the service account with
mode 0600 (64 hex characters) and point Prometheus' `authorization.credentials_file` at a
copy it can read. Rotate by replacing the file and restarting both.

## Access control

`/metrics` is `404` unless a token file is configured, `404` for a `Host` not in
`VIRTBYTE_METRICS_ALLOWED_HOSTS` (default loopback; compose adds `backend`) and `401`
without `Authorization: Bearer <token>`. Cookies and OIDC sessions never open it. The
token is compared in constant time and never appears in a label, URL or log. A token file
must be a regular file (no symlink), at most 128 bytes, either owned by the service
account with mode 0600, or (`VIRTBYTE_METRICS_TOKEN_MOUNTED=true`) an orchestrator-mounted
file nobody else can write.

## Snapshot semantics

Each scrape reads PostgreSQL in one repeatable-read, read-only transaction, so the numbers
agree with each other. At most two scrapes run at once, each statement is limited to 1.5 s
and the whole collection to 3 s. Overload, a database failure or a timeout is a `503`
(Prometheus marks the target down); a stale cache or zero-filled answer is never served.

| Metric | Meaning |
| --- | --- |
| `virtbyte_nodes{state}` | Nodes by connectivity state |
| `virtbyte_nodes_maintenance` | Non-revoked nodes excluded from new placement |
| `virtbyte_node_observations{collector,state}` | Host and hypervisor data: fresh, stale or missing |
| `virtbyte_observed_vms{state}` | Guests observed on nodes with fresh hypervisor data |
| `virtbyte_host_memory_bytes`, `virtbyte_host_memory_available_bytes` | Memory of fresh hosts only |
| `virtbyte_host_cpu_cores`, `..._measured_cores`, `..._busy_cores` | CPU coverage and usage; absent usage is not idle |
| `virtbyte_tasks{kind,status}` | Retained tasks (a gauge, not a counter) |
| `virtbyte_tasks_recovery_required` | Tasks held for an operator |
| `virtbyte_task_expired_leases` | Running tasks whose lease expired (their effect is unknown) |
| `virtbyte_task_oldest_active_age_seconds` | Oldest unfinished task, holds excluded |
| `virtbyte_reserved_vcpus`, `..._memory_bytes`, `..._disk_bytes` | What managed VMs and disks still reserve |
| `virtbyte_images{state}` | Image versions by state |
| `virtbyte_metrics_collection_duration_seconds` | Snapshot time |
| `virtbyte_http_requests_total{method,route,status_class}` | Responses, by route **template** |
| `virtbyte_http_response_duration_seconds{method,route}` | Time to headers, a histogram |
| `virtbyte_http_in_flight`, `virtbyte_http_abandoned_requests_total` | Requests in progress, and dropped ones |

Labels are bounded: states, kinds, collectors, a fixed method list, route templates
(`/api/v1/nodes/{node_id}`, `unmatched` for the rest) and status classes. Host names, ids,
projects, users, paths and error text never become labels. HTTP counters are per process
and reset on restart, so alert on rates. WebSocket traffic (consoles) is not measured.

## Verified

With the real stack (Prometheus 3.15.1, Grafana 13.3.0, the backend image, PostgreSQL 17):
the target is `up`, `promtool check config` passes with all eight rules, Grafana provisions
the datasource and the dashboard, and every one of the dashboard's 17 expressions
evaluates against Prometheus. Automated tests cover authentication, trusted hosts,
freshness, revoked and stale nodes, label bounds, failure as 503, the concurrency limit and
the request metrics. Rates and quantiles need traffic and two scrapes to show data.
Detailed host and libvirt exporters, notification routing and long-term rollups are not
included: prefer the standard node and libvirt exporters for those.

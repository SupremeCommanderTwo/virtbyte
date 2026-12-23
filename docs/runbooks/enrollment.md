# Clusters, nodes and guided enrollment

Port of the Rust enrollment and inventory runbooks with one architectural change: **the
backend polls the agents** (backend → agent over mutual TLS) instead of agents pushing
reports. Agents therefore need an address the backend can reach; they need no outbound
route to the backend except once, to enroll.

## Model

- A **cluster** is an inventory boundary, not an HA group. The `Default` cluster exists
  from the first migration.
- A **node** is a host running the agent. Its identity is the SHA-256 of its certificate
  (the *pin*), never its name. The backend refuses a connection that chains to the node CA
  but presents any other certificate.
- Only **platform admins** may use these APIs; project members never see host inventory.
  Mutations need the CSRF proof of `GET /auth/session`.

## How the pieces trust each other

| Direction | Server proves itself with | Client proves itself with |
| --- | --- | --- |
| Agent → backend enrollment listener | A leaf certificate the agent **pins** by fingerprint | A single-use invitation token |
| Backend → agent | A certificate issued by the node issuer, **pinned** per node | The backend client certificate (agent trusts `agent_client_ca`) |

The issuer is a restricted intermediate: critical `CA:TRUE, pathlen:0`, `keyCertSign`, EKU
limited to `serverAuth`, not self-signed, currently valid, and matching its key. The backend
refuses to start enrollment otherwise, and refuses to issue within an hour of its expiry.
The backend ignores the CSR's subject and extensions: it assigns the node UUID itself, adds
the agent URL's host as a SAN plus `urn:virtbyte:node:<uuid>`, and issues for 30 days
(never past the issuer). Only ECDSA P-256 and Ed25519 keys are accepted.

## Configuration

Set each group completely or not at all (partial groups fail startup):

```text
# guided enrollment
VIRTBYTE_NODE_ISSUER_CERT / VIRTBYTE_NODE_ISSUER_KEY   restricted intermediate (above)
VIRTBYTE_AGENT_CLIENT_CA        public CA agents use to verify the backend client certificate
VIRTBYTE_ENROLLMENT_CERT / _KEY TLS identity of the enrollment listener (its fingerprint is the pin)
VIRTBYTE_ENROLLMENT_HOST / _PORT, VIRTBYTE_ENROLLMENT_LOCAL_URL, VIRTBYTE_ENROLLMENT_PUBLIC_URL
VIRTBYTE_AGENT_LOCAL_URL        where a "this server" agent listens (default https://127.0.0.1:8443)

# polling
VIRTBYTE_NODE_CA                CA that must have signed every agent certificate
VIRTBYTE_AGENT_CLIENT_CERT / _KEY   the backend's client identity
VIRTBYTE_COLLECTOR_INTERVAL_SECONDS (10), _TIMEOUT_SECONDS (10), _CONCURRENCY (16)

# freshness, measured from backend receipt time (10 <= suspect < offline <= 86400)
VIRTBYTE_NODE_SUSPECT_SECONDS=30   VIRTBYTE_NODE_OFFLINE_SECONDS=60
```

`uv run python tools/dev_pki.py .local/pki` writes a development PKI (`ca`, `issuer`,
`enrollment`, `backend`, and a hand-provisioned `agent`). `virtbyte-backend serve` runs the
browser API on 127.0.0.1:8000 and, when enrollment is configured, the TLS enrollment
listener. Apply the schema first with `virtbyte-backend migrate`.

## Adding a host

1. **Clusters → Add node.** Choose the cluster, a name, and *This server* or *Remote host*
   (a remote host needs the HTTPS URL the backend will call, and may not be loopback).
2. Compare the shown server fingerprint with the one you trust, and run the printed command
   as the user that will own the agent identity. Paste the token at the hidden prompt:
   `virtbyte-agent enroll --endpoint URL --server-pin sha256:… --state-dir DIR`.
3. Start the agent with `VIRTBYTE_AGENT_STATE_DIR=DIR`. The node shows *Awaiting first
   report*, then *Online* or *Degraded* after the first successful poll.

The token is valid for 15 minutes, exists only in the browser's memory and the agent's
process, and is stored as a SHA-256 hash. At most 100 unused invitations may exist per cluster.
The agent checks the pin **before** sending the token. Its state directory must be owned by
the current user, mode 0700 and not a symlink; files are 0600 and written atomically, and
`enrollment.json` is written last. A retry with the same state directory, endpoint, pin and
token recovers the same certificate even if the first reply was lost. A consumed token can
never admit another key; a revoked node cannot recover through its old enrollment.

## Freshness and states

`joining` (never reported) · `online` · `degraded` (a collector or the connection reported
an error) · `suspect` (silent ≥ suspect) · `offline` (silent ≥ offline) · `revoked`. A failed
poll keeps the last observation, marked stale; each collector's data is marked stale on its own.

## Maintenance intent

`POST /api/v1/nodes/{id}/maintenance` with `{enabled, reason, expected_version}`. It records
intent only (no draining, evacuation or fencing). The node row is locked, the version and
revocation checked, the version incremented and an audit row written in one transaction; a
stale version returns 409. Concurrent changes with one version let exactly one win.

## Revocation

`virtbyte-backend node list` and `node revoke NODE_UUID` (audited). A revoked node is no
longer polled and rejects configuration changes. There is no automatic certificate renewal:
re-enroll before the 30-day leaf expires.

## Differences from the Rust version

No session epochs or report sequences (nothing is pushed); `nodes` gained `endpoint`,
`last_attempt_at` and `connection_error`; the old `node_audit` table is folded into
`management_audit`; the manual `node register` / `replace-certificate` commands are not ported;
`GET /v1/vms` and VM filters arrive in Phase 3 (the observed domains are already stored).

## Verification

`uv run pytest` covers the issuer (invalid issuers, wrong key, expiry, CSR types, tampering),
admission (replay, expiry, revocation, 8 concurrent admissions admit exactly one), freshness,
maintenance (version conflicts under concurrency, audit), the collector (bounded, resilient),
mTLS pinning against a real TLS server, and an end-to-end run: invite → pinned enrollment →
poll over mTLS → node visible, plus pin mismatch, interrupted enrollment and offline/recovery.
It uses libvirtpy's fake daemon, so **libvirt-derived fields were checked by hand against this
machine's libvirtd** (driver, KVM support, three domains) but are not in the automated run.
Not verified: multi-host networking, a remote agent, or Windows/other-distribution hosts.

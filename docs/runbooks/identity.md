# Browser identity and project roles

Port of the Rust runbook; behaviour is the same unless noted.

Authentication is delegated to an OIDC provider (Keycloak in development). The backend
uses authorization code + PKCE S256 and validates the ID token: signature (RS256, PS256,
ES256, EdDSA), issuer, audience, expiry, nonce, authorized party and access-token hash
when present. Login state is bound to the browser that started it and is consumed once.
Provider requests have a 5 s deadline, a 1 MiB body limit and never follow redirects.
Discovery and the JWKS are read on every sign-in, so key rotation needs no restart.

PostgreSQL stores immutable `(issuer, subject)` identities and SHA-256 hashes of random
256-bit session cookies. Cookies are HttpOnly, SameSite=Lax and Secure on HTTPS origins.
A session ends at the ID token expiry or after eight hours. There is no refresh token:
expiry needs a new sign-in. Logout ends the Virtbyte session only. Every browser
mutation, logout included, needs a CSRF proof (`X-CSRF-Token` plus a matching `Origin`);
`GET /auth/session` returns the proof. Responses under `/auth/` are `no-store`.

## Modes

`VIRTBYTE_AUTH_MODE=local` (default): the local OS operator has platform authority and
only loopback `Host` headers are served. `oidc` is explicit and fails closed:

```text
VIRTBYTE_AUTH_MODE=oidc
VIRTBYTE_OIDC_ISSUER=https://identity.example/realms/virtbyte
VIRTBYTE_OIDC_CLIENT_ID=virtbyte
VIRTBYTE_OIDC_CLIENT_SECRET=<only for a confidential client>
VIRTBYTE_PUBLIC_ORIGIN=http://localhost:8000
VIRTBYTE_CSRF_SECRET=<shared by replicas; random per process if unset>
```

Register exactly `<public-origin>/auth/callback`. The issuer and public origin must
use HTTPS for non-loopback deployments. HTTP is available for loopback development.

## Administration

Sign in once to register the identity, then use the CLI with database access:

```bash
virtbyte-backend migrate
virtbyte-backend identity users
virtbyte-backend identity set-user USER_UUID --admin      # --disabled blocks the user
virtbyte-backend identity set-member USER_UUID PROJECT_UUID --role viewer
```

`set-user` ends the user's sessions; `set-member` without `--role` removes the
membership and applies on the next request. Each change writes an `identity_events` row
in the same transaction.

| Role | Access |
| --- | --- |
| Platform admin | Every project, project creation, and (later phases) clusters and nodes |
| Project admin / operator | Assigned projects and, later, their VM operations |
| Viewer | Read-only access to assigned projects |

An unassigned project returns 404, the same as a missing one. Project lists are filtered
by membership in SQL before the page limit applies.

## Verification

`uv run pytest` starts a throwaway PostgreSQL (needs `initdb` and `pg_ctl` on `PATH`)
and a fake OIDC provider that signs real tokens. It covers invalid signature, nonce,
issuer, audience, expiry, authorized party and access-token hash, browser binding,
callback replay, guessed state, disabled users, session expiry, CSRF logout, authority
changes, scoped pagination, membership revocation, local mode and audit actors.
**Not yet verified against a real Keycloak**; do that before relying on the flow.

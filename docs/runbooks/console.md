# VNC console

A browser opens a guest's graphical console through two WebSocket hops:
browser → backend → agent → the guest's VNC port on the host's loopback. noVNC (1.7.0,
from npm, bundled by the build; no runtime CDN) draws it in the browser. Neither the
backend nor the agent interprets the RFB protocol: they copy binary frames.

## Enable a host

```text
VIRTBYTE_AGENT_ALLOW_VM_ACTIONS=true
VIRTBYTE_AGENT_ALLOW_CONSOLE=true       # advertises vm-console-vnc-v1
```

The agent refuses to start with consoles but without guest actions: it relays only VMs
its journal has bound. Provisioned VMs get `graphics: vnc` on `127.0.0.1` with an
auto-assigned port by default (choose `graphics: none` to forbid a console).

## Authority and flow

1. `POST /api/v1/projects/{p}/vms/{vm}/console` (CSRF, no body) requires the **vm.console**
   resource permission. The VM must be an active managed VM, the last scan must
   show the guest running or paused, and its node must be fresh and advertise the
   capability. A node relays at most 8 live grants. The answer holds the session id, the
   stream path, 30 seconds to connect and 600 seconds maximum. The ticket is **only** in
   a `Set-Cookie`: `HttpOnly`, `SameSite=Strict`, `Secure` over HTTPS, scoped to that
   session's path, and the response is `no-store`. The database keeps hashes only.
2. `GET .../console-sessions/{id}/stream` is the WebSocket. Before the upgrade is
   accepted the backend checks the `Origin`, who is signed in, that the ticket cookie and
   the browser's own session cookie match the hashes it stored, that the grant is
   unused, unexpired and bound to the actor. A grant issued by another replica also
   requires a valid shared signing tag. Redemption is one
   atomic `UPDATE ... RETURNING`: a second try, a copied id or a ticket from another
   browser gets 403. A backend restart invalidates every grant.
3. The backend connects to the agent over pinned mTLS. The upgrade request carries
   nothing secret; the pin is checked as soon as the connection is up and **only then**
   is the grant (the real authority) sent. The agent checks it against its journal (the
   VM is bound here with exactly that guest, project and node, is not deleted, and the
   grant is not older than the VM's current intent), reads the live VNC port from
   libvirt, requires the guest to be running or paused and its display to listen on
   loopback, and connects to `127.0.0.1` only. It never connects anywhere the backend
   names. The browser upgrade is accepted only after the agent says yes, so a refusal
   is a plain 403 to the browser.
4. Every five seconds the backend re-authenticates the browser and re-checks the actor,
   resource permission, VM identity, node, pinned destination and grant. An established
   console remains open across routine task generations and metadata changes. Access
   revocation, guest replacement, node changes or grant expiration close the session.
   A session also ends at ten minutes, at 1 GiB, at a frame over 64 KiB, or when either
   end hangs up. The agent runs at most 4 sessions, the backend 64.

Audit events (`console.grant`, `console.close`) name the actor and VM, never what was
seen or typed. Grants are not durable tasks and have no idempotency key; expired grants
older than a day are pruned on admission. Cross-replica grant redemption requires a
shared console signing secret.

## Residual risk

For a guest whose display listens on loopback TCP, local host processes may also reach
that port. The agent supports libvirt graphics file-descriptor connections and configured
local socket or broker endpoints. The hypervisor host remains a trust boundary.

## Validation

Automated tests drive the real chain over sockets: a browser WebSocket client, the
backend, the mTLS agent (real certificates and pin) and a fake VNC server, plus the
agent's relay alone. They cover single use, binding to the actor and browser, origin,
expiry, process restart, role limits, per-node capacity, ending on a VM change, agent
refusals, a wrong pin never receiving the grant, oversized frames and the grant lifetime.

On a throwaway private libvirtd the agent opened the console of a real QEMU guest
(emulated, started from a persistent definition): libvirt reported the live VNC port,
and the first frame through the relay was QEMU's own `RFB 003.008`. The real-libvirt
test also keeps that connection open through a completed VM task. Browser tests exercise
VNC keyboard input, serial input and console continuity during stale observations.

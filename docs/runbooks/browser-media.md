# Browser-backed ISO media

Platform administrators can select a local ISO from the VM console or the VM's CD-ROM,
disk move and OVA management panel. The platform-provisioned VM must have an empty
installation CD-ROM. Running or paused VMs can also attach media through a supported
existing SCSI controller.

## Boot from a browser ISO

1. Open the console of a stopped VM and select a local, bootable ISO.
2. Wait until the control reports that the ISO is attached for the next boot. The VM
   remains stopped until a start is requested.
3. Press **Start** in the same browser session. The agent starts the guest with a
   temporary configuration containing the read-only ISO at first boot priority.
   Both firmware-level and device-level boot priorities are supported.
4. Connect to the console once the VM is running. Keep the browser open while the
   guest reads the ISO.
5. Eject the media and restart the guest when installation is complete. A subsequent
   power-off and start uses the original persistent boot configuration.

On a running or paused VM, select an ISO to mount it live. The live medium is removed
when the browser disconnects or an administrator ejects it.

## Transport and resource ownership

The browser sends session-bound CSRF proof and uses the same-origin WebSocket with normal
session authorization. The backend checks the project and VM, expected generation, node
freshness, administrative permission and idle task state. It connects only to the enrolled
agent using mandatory mutual TLS and the pinned certificate. The agent checks the durable
VM binding before mounting. Authorization is rechecked during the relay. The agent reserves the individual VM while media is staged, attached or being ejected. The associated start command may
consume a staged session. Other durable commands wait for the media reservation to be
released. The agent exposes an
unpredictably named read-only NBD export on host loopback only, and the VM uses a typed libvirt
network CD-ROM. No browser-facing agent endpoint or storage upload is created.

Only requested ranges of the browser file are read. The relay uses bounded binary frames,
one outstanding range per medium, bounded WebSocket buffers, per-session and aggregate
backpressure, and an agent-local bounded LRU cache. The temporary boot configuration and attached optical medium apply to the live guest.
Ejection restores the prior empty drive or detaches a live-added drive. If an agent is forcibly
killed before cleanup, the next authorized mount recognizes and replaces its stale private
loopback media. Restarting the VM also clears that live-only attachment.

## Configuration

Set `VIRTBYTE_AGENT_ALLOW_VM_ACTIONS=true`, `VIRTBYTE_AGENT_ALLOW_ONLINE_OPS=true` and
`VIRTBYTE_AGENT_ALLOW_BROWSER_ISO=true` in the agent environment file. The last flag is
opt-in per host. For Compose, set the corresponding variables in `.env`, or chart values
for the DaemonSet. Restart the affected agent and let the next observation advertise the
browser ISO capability. For the backend, `VIRTBYTE_VIRTUAL_MEDIA_ENABLED=true` is the default.
The following settings are read from the deployment configuration, outside the database.

| Backend environment variable | Default | Meaning |
| --- | --- | --- |
| `VIRTBYTE_VIRTUAL_MEDIA_MAX_SESSIONS` | 8 | Concurrent sessions per backend process |
| `VIRTBYTE_VIRTUAL_MEDIA_SESSION_RATE_MIB` | 10 | MiB/s per browser session |
| `VIRTBYTE_VIRTUAL_MEDIA_TOTAL_RATE_MIB` | 50 | Aggregate MiB/s per backend process |
| `VIRTBYTE_VIRTUAL_MEDIA_BUFFER_FRAMES` | 4 | Bounded incoming WebSocket frame queue |
| `VIRTBYTE_VIRTUAL_MEDIA_SESSION_SECONDS` | 14400 | Maximum session lifetime |

| Agent environment variable | Default | Meaning |
| --- | --- | --- |
| `VIRTBYTE_AGENT_BROWSER_ISO_MAX_SESSIONS` | 8 | Concurrent media sessions per host |
| `VIRTBYTE_AGENT_BROWSER_ISO_CHUNK_KIB` | 256 | Browser read request size cap, up to 1024 KiB |
| `VIRTBYTE_AGENT_BROWSER_ISO_CACHE_MIB` | 32 | Cache capacity per medium, 0 to disable |
| `VIRTBYTE_AGENT_BROWSER_ISO_BUFFER_FRAMES` | 4 | Bounded incoming WebSocket frame queue |
| `VIRTBYTE_AGENT_BROWSER_ISO_READ_TIMEOUT_SECONDS` | 30 | Deadline for each requested browser range |
| `VIRTBYTE_AGENT_BROWSER_ISO_IDLE_TIMEOUT_SECONDS` | 600 | End a session without browser responses |

For larger deployments, the aggregate rate limit is local to each backend process; size the
sum of limits for active control-plane replicas according to network capacity. No CD/DVD
burning or writable media is enabled. Browser ISO files are limited to 64 GiB and must have
a positive 512-byte-aligned file size.

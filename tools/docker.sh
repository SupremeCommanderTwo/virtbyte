#!/usr/bin/env bash
# The local Docker stack (deploy/compose.local.yaml). Never changes host libvirt.
#
#   tools/docker.sh init                 create .local/docker once: secrets, PKI, agent state
#   tools/docker.sh up -d --build        any other arguments go to `docker compose`
#
# The agent service joins once .local/docker/agent/enrollment.json exists.
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
state="$root/.local/docker"
backend_files=(ca.crt backend.crt backend.key issuer.crt issuer.key enrollment.crt enrollment.key)

init() {
  if [[ -e "$state" ]]; then
    echo "Refusing to replace $state: it holds the database password and the agent identity." >&2
    exit 1
  fi
  umask 077
  mkdir -p "$state/pki" "$state/backend-pki" "$state/agent"
  (cd "$root" && uv run --quiet python tools/dev_pki.py "$state/pki")
  for file in "${backend_files[@]}"; do cp "$state/pki/$file" "$state/backend-pki/$file"; done

  local socket_dir=${LIBVIRT_RUN_DIR:-/run/libvirt}
  {
    printf 'VIRTBYTE_UID=%s\nVIRTBYTE_GID=%s\n' "$(id -u)" "$(id -g)"
    printf 'LIBVIRT_GID=%s\nLIBVIRT_RUN_DIR=%s\n' "$(libvirt_gid "$socket_dir")" "$socket_dir"
    printf 'POSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'POSTGRES_PORT=55433\nHTTP_PORT=8080\nENROLLMENT_PORT=8444\nAGENT_PORT=8443\n'
    if [[ -e /dev/kvm ]]; then printf 'KVM_GID=%s\n' "$(stat -c '%g' /dev/kvm)"; fi
    printf '\n# Agent opt-ins (see docs/runbooks/docker.md). The default is observe-only.\n'
    printf '# VIRTBYTE_ALLOW_VM_ACTIONS=true\n# VIRTBYTE_ALLOW_PROVISIONING=true\n'
    printf '# VIRTBYTE_APPROVED_STORAGE_POOLS=<libvirt pool uuid>\n# VIRTBYTE_APPROVED_NETWORKS=<libvirt network uuid>\n'
    printf '# VIRTBYTE_ALLOW_FORCE_STOP=true\n# VIRTBYTE_ALLOW_CONSOLE=true\n# VIRTBYTE_ALLOW_SNAPSHOTS=true\n'
    printf '# VIRTBYTE_ALLOW_VM_DELETION=true\n# VIRTBYTE_ALLOW_RETAINED_CLEANUP=true\n'
  } > "$state/compose.env"
  echo "Initialized $state. Next: tools/docker.sh up -d --build"
}

# The group libvirt's polkit rule admits, else the group of its socket.
libvirt_gid() {
  local group
  group=$(getent group libvirt | cut -d: -f3 || true)
  if [[ -n "$group" ]]; then echo "$group"; return; fi
  if [[ -S "$1/libvirt-sock" ]]; then stat -c '%g' "$1/libvirt-sock"; return; fi
  echo "No libvirt group or socket found; set LIBVIRT_GID in $state/compose.env." >&2
  id -g
}

if [[ ${1:-} == init ]]; then
  init
  exit 0
fi

if [[ ! -f "$state/compose.env" ]]; then
  echo 'Run tools/docker.sh init first.' >&2
  exit 1
fi

args=(--env-file "$state/compose.env" -f "$root/deploy/compose.local.yaml")
if grep -q '^KVM_GID=' "$state/compose.env"; then
  args+=(-f "$root/deploy/compose.local.kvm.yaml")
fi
if [[ -f "$state/keycloak/virtbyte-realm.json" ]]; then
  args+=(-f "$root/deploy/compose.local.oidc.yaml")
fi
if [[ -d "$state/ceph" ]]; then
  args+=(-f "$root/deploy/compose.local.ceph.yaml")
fi
if [[ -f "$state/agent/enrollment.json" ]]; then
  export COMPOSE_PROFILES=${COMPOSE_PROFILES:-node}
fi
exec docker compose "${args[@]}" "$@"

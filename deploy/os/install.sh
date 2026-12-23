#!/usr/bin/env bash
# Idempotent Plain OS installer for Virtbyte (systemd).
# Run from the repository root (or packaged bundle) as root:
#   sudo bash deploy/os/install.sh --role all-in-one --enrollment-host kvm01.example.com
#   sudo bash deploy/os/install.sh --role control-plane --enrollment-host ctrl.example.com
#   sudo bash deploy/os/install.sh --role agent

set -euo pipefail

ROLE=""
PREFIX="/opt/virtbyte"
ETC_DIR="/etc/virtbyte"
SYSTEMD_DIR="/etc/systemd/system"
SKIP_BUILD=false
INSTALL_DEPS=true
INSTALL_NGINX=false
ENABLE_SERVICES=false
ENROLLMENT_HOSTS=()

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

usage() {
  cat <<'EOF'
Usage: install.sh --role <all-in-one|control-plane|agent> [options]

Options:
  --role <role>               Deployment role: all-in-one, control-plane, or agent
  --prefix <dir>              Install root (default: /opt/virtbyte)
  --etc-dir <dir>             Config directory (default: /etc/virtbyte)
  --systemd-dir <dir>         Systemd unit dir (default: /etc/systemd/system)
  --enrollment-host <host>    DNS/IP SAN added to generated enrollment cert (repeatable)
  --with-nginx                Install deploy/nginx/plain-os.conf to /etc/nginx/conf.d/virtbyte.conf
  --skip-build                Reuse existing venv/frontend under --prefix
  --no-os-deps                Skip apt/dnf OS package installation
  --enable                    Reload systemd and enable units after install
  -h, --help                  Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --role)
      ROLE="${2:-}"
      shift 2
      ;;
    --prefix)
      PREFIX="${2:-}"
      shift 2
      ;;
    --etc-dir)
      ETC_DIR="${2:-}"
      shift 2
      ;;
    --systemd-dir)
      SYSTEMD_DIR="${2:-}"
      shift 2
      ;;
    --enrollment-host)
      ENROLLMENT_HOSTS+=("${2:-}")
      shift 2
      ;;
    --with-nginx)
      INSTALL_NGINX=true
      shift
      ;;
    --skip-build)
      SKIP_BUILD=true
      shift
      ;;
    --no-os-deps)
      INSTALL_DEPS=false
      shift
      ;;
    --enable)
      ENABLE_SERVICES=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$ROLE" in
  all-in-one|control-plane|agent) ;;
  *)
    echo "Error: --role must be all-in-one, control-plane, or agent" >&2
    usage >&2
    exit 2
    ;;
esac

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Error: install.sh must be run as root" >&2
  exit 1
fi

wants_control_plane() {
  [[ "$ROLE" == "all-in-one" || "$ROLE" == "control-plane" ]]
}

wants_agent() {
  [[ "$ROLE" == "all-in-one" || "$ROLE" == "agent" ]]
}

install_os_packages() {
  $INSTALL_DEPS || return 0
  if command -v apt-get >/dev/null 2>&1; then
    local pkgs=(util-linux)
    wants_control_plane && pkgs+=(qemu-utils bubblewrap xorriso)
    wants_agent && pkgs+=(qemu-utils xorriso libvirt-daemon-system qemu-kvm)
    $INSTALL_NGINX && pkgs+=(nginx)
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${pkgs[@]}"
  elif command -v dnf >/dev/null 2>&1; then
    local pkgs=(util-linux)
    wants_control_plane && pkgs+=(qemu-img bubblewrap xorriso)
    wants_agent && pkgs+=(qemu-img xorriso libvirt qemu-kvm)
    $INSTALL_NGINX && pkgs+=(nginx)
    dnf install -y "${pkgs[@]}"
  else
    echo "Warning: neither apt-get nor dnf found; install OS runtime packages manually." >&2
  fi
}

ensure_accounts() {
  if wants_control_plane && ! id -u virtbyte >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/virtbyte --shell /usr/sbin/nologin virtbyte
  fi
  if wants_agent; then
    if ! id -u virtbyte-agent >/dev/null 2>&1; then
      useradd --system --user-group --home-dir /var/lib/virtbyte-agent --shell /usr/sbin/nologin virtbyte-agent
    fi
    if getent group libvirt >/dev/null 2>&1; then
      usermod -aG libvirt virtbyte-agent
    fi
  fi
}

install_runtime() {
  $SKIP_BUILD && return 0
  command -v uv >/dev/null 2>&1 || {
    echo "Error: uv is required to build the Python virtualenv (or pass --skip-build)." >&2
    exit 1
  }

  mkdir -p "$PREFIX"
  if wants_control_plane; then
    (
      cd "$REPO_ROOT"
      UV_PROJECT_ENVIRONMENT="$PREFIX/venv" UV_LINK_MODE=copy \
        uv sync --frozen --no-dev --package virtbyte-backend --no-editable
    )

    if [[ -d "$REPO_ROOT/frontend/out" ]]; then
      rm -rf "$PREFIX/frontend"
      mkdir -p "$PREFIX/frontend"
      cp -a "$REPO_ROOT/frontend/out/." "$PREFIX/frontend/"
    elif command -v pnpm >/dev/null 2>&1; then
      pnpm -C "$REPO_ROOT/frontend" install --frozen-lockfile
      pnpm -C "$REPO_ROOT/frontend" build
      rm -rf "$PREFIX/frontend"
      mkdir -p "$PREFIX/frontend"
      cp -a "$REPO_ROOT/frontend/out/." "$PREFIX/frontend/"
    else
      echo "Warning: frontend/out not found and pnpm missing; copy frontend build to $PREFIX/frontend manually." >&2
    fi
  fi

  if wants_agent; then
    (
      cd "$REPO_ROOT"
      UV_PROJECT_ENVIRONMENT="$PREFIX/agent-venv" UV_LINK_MODE=copy \
        uv sync --frozen --no-dev --package virtbyte-agent --no-editable
    )
  fi
}

install_config_and_units() {
  mkdir -p "$ETC_DIR"
  chmod 0755 "$ETC_DIR"

  if wants_control_plane; then
    install -d -m 0700 -o virtbyte -g virtbyte /var/lib/virtbyte /var/lib/virtbyte/images
    install -d -m 0750 -o root -g virtbyte "$ETC_DIR/pki"

    if [[ ! -f "$ETC_DIR/backend.env" ]]; then
      install -m 0640 -o root -g virtbyte "$REPO_ROOT/deploy/examples/backend.env" "$ETC_DIR/backend.env"
    fi

    if [[ ! -f "$ETC_DIR/pki/node-ca.crt" && -x "$PREFIX/venv/bin/python" ]]; then
      local host_args=()
      local host
      for host in "${ENROLLMENT_HOSTS[@]}"; do
        host_args+=(--enrollment-host "$host")
      done
      "$PREFIX/venv/bin/python" "$REPO_ROOT/tools/pki_bootstrap.py" \
        --out "$ETC_DIR/pki" \
        "${host_args[@]}"
      chown root:virtbyte "$ETC_DIR/pki"/*.key "$ETC_DIR/pki/metrics.token"
      chmod 0640 "$ETC_DIR/pki/backend.key" "$ETC_DIR/pki/issuer.key" "$ETC_DIR/pki/enrollment.key" "$ETC_DIR/pki/metrics.token"
      chmod 0600 "$ETC_DIR/pki/node-ca.key"
    fi

    install -m 0644 "$REPO_ROOT/deploy/systemd/virtbyte-backend.service" "$SYSTEMD_DIR/virtbyte-backend.service"
    install -m 0644 "$REPO_ROOT/deploy/systemd/virtbyte-migrate.service" "$SYSTEMD_DIR/virtbyte-migrate.service"

    if $INSTALL_NGINX && [[ -d /etc/nginx/conf.d ]]; then
      if [[ ! -f /etc/nginx/conf.d/virtbyte.conf ]]; then
        install -m 0644 "$REPO_ROOT/deploy/nginx/plain-os.conf" /etc/nginx/conf.d/virtbyte.conf
      fi
    fi
  fi

  if wants_agent; then
    install -d -m 0700 -o virtbyte-agent -g virtbyte-agent /var/lib/virtbyte-agent
    if [[ ! -f "$ETC_DIR/agent.env" ]]; then
      install -m 0640 -o root -g virtbyte-agent "$REPO_ROOT/deploy/examples/agent.env" "$ETC_DIR/agent.env"
    fi
    install -m 0644 "$REPO_ROOT/deploy/systemd/virtbyte-agent.service" "$SYSTEMD_DIR/virtbyte-agent.service"
  fi
}

finalize_systemd() {
  $ENABLE_SERVICES || return 0
  systemctl daemon-reload
  if wants_control_plane; then
    systemctl enable virtbyte-backend.service
  fi
  if wants_agent; then
    systemctl enable virtbyte-agent.service
  fi
}

install_os_packages
ensure_accounts
install_runtime
install_config_and_units
finalize_systemd

cat <<EOF
Virtbyte install complete (role: $ROLE).
Next steps:
  1. Review $ETC_DIR/*.env and configure PostgreSQL, OIDC, and VIRTBYTE_PUBLIC_ORIGIN.
  2. If control-plane: move $ETC_DIR/pki/node-ca.key offline, run 'systemctl start virtbyte-migrate', then 'systemctl enable --now virtbyte-backend'.
  3. If agent: run '$PREFIX/agent-venv/bin/virtbyte-agent enroll ...' (run as virtbyte-agent or chown /var/lib/virtbyte-agent), then 'systemctl enable --now virtbyte-agent'.
EOF

#!/usr/bin/env bash
# Build Plain OS .deb and .rpm packages for Virtbyte control-plane (backend+frontend)
# and hypervisor agent separately.
set -euo pipefail

TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${TARGET:-all}"
COMMON_ARGS=()
CP_ARGS=()

usage() {
  cat <<'EOF'
Usage: build_packages.sh [options]

Options:
  --target <all|control-plane|agent>   Which component(s) to package separately (default: all)
  --packager <all|deb|rpm>             Package format(s) to build (default: all)
  --version <ver>                      Package version (default: VIRTBYTE_VERSION or 0.1.0)
  --arch <arch>                        Target architecture (default: VIRTBYTE_ARCH or amd64)
  --out-dir <dir>                      Output directory (default: dist/packages)
  --skip-frontend-build                Reuse existing frontend/out for control-plane build
  -h, --help                           Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      TARGET="${2:-}"
      shift 2
      ;;
    --packager|--version|--arch|--out-dir)
      COMMON_ARGS+=("$1" "${2:-}")
      shift 2
      ;;
    --skip-frontend-build)
      CP_ARGS+=("$1")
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

case "$TARGET" in
  all)
    bash "$TOOLS_DIR/build_control_plane_packages.sh" "${COMMON_ARGS[@]}" "${CP_ARGS[@]}"
    bash "$TOOLS_DIR/build_agent_packages.sh" "${COMMON_ARGS[@]}"
    ;;
  control-plane)
    bash "$TOOLS_DIR/build_control_plane_packages.sh" "${COMMON_ARGS[@]}" "${CP_ARGS[@]}"
    ;;
  agent)
    bash "$TOOLS_DIR/build_agent_packages.sh" "${COMMON_ARGS[@]}"
    ;;
  *)
    echo "Error: --target must be all, control-plane, or agent" >&2
    usage >&2
    exit 2
    ;;
esac

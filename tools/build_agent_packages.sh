#!/usr/bin/env bash
# Build Plain OS .deb and .rpm packages for the Virtbyte hypervisor agent only.
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib_packages.sh"

USAGE="$(cat <<'EOF'
Usage: build_agent_packages.sh [options]

Options:
  --packager <all|deb|rpm>   Package format(s) to build (default: all)
  --version <ver>            Package version (default: VIRTBYTE_VERSION or 0.1.0)
  --arch <arch>              Target architecture (default: VIRTBYTE_ARCH or amd64)
  --out-dir <dir>            Output directory (default: dist/packages)
  -h, --help                 Show this help
EOF
)"

parse_package_args false "$USAGE" "$@"
require_package_tools

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

echo "==> Staging agent Python environment (virtbyte-agent + virtbyte-contracts)"
stage_python_package "virtbyte-agent" "$STAGE_DIR"

run_nfpm_packagers "deploy/os/nfpm-agent.yaml" "virtbyte-agent" "$STAGE_DIR"

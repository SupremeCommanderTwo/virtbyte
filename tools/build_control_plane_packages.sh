#!/usr/bin/env bash
# Build Plain OS .deb and .rpm packages for the Virtbyte control plane (backend + frontend).
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib_packages.sh"

USAGE="$(cat <<'EOF'
Usage: build_control_plane_packages.sh [options]

Options:
  --packager <all|deb|rpm>   Package format(s) to build (default: all)
  --version <ver>            Package version (default: VIRTBYTE_VERSION or 0.1.0)
  --arch <arch>              Target architecture (default: VIRTBYTE_ARCH or amd64)
  --out-dir <dir>            Output directory (default: dist/packages)
  --skip-frontend-build      Reuse existing frontend/out without rebuilding
  -h, --help                 Show this help
EOF
)"

parse_package_args true "$USAGE" "$@"
require_package_tools

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

echo "==> Staging control-plane Python environment (virtbyte-backend + virtbyte-contracts)"
stage_python_package "virtbyte-backend" "$STAGE_DIR"

if ! $SKIP_FRONTEND_BUILD || [[ ! -d "$REPO_ROOT/frontend/out" ]]; then
  command -v pnpm >/dev/null 2>&1 || { echo "Error: pnpm not found" >&2; exit 1; }
  echo "==> Building static frontend bundle"
  pnpm -C "$REPO_ROOT/frontend" install --frozen-lockfile
  pnpm -C "$REPO_ROOT/frontend" build
fi

mkdir -p "$STAGE_DIR/frontend"
cp -a "$REPO_ROOT/frontend/out/." "$STAGE_DIR/frontend/"

run_nfpm_packagers "deploy/os/nfpm-control-plane.yaml" "virtbyte-control-plane" "$STAGE_DIR"

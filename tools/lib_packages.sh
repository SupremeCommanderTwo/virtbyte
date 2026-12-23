#!/usr/bin/env bash
# Shared helpers for building Virtbyte Plain OS .deb and .rpm packages.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${OUT_DIR:-$REPO_ROOT/dist/packages}"
VIRTBYTE_VERSION="${VIRTBYTE_VERSION:-0.1.0}"
VIRTBYTE_ARCH="${VIRTBYTE_ARCH:-amd64}"
PACKAGERS=("deb" "rpm")
SKIP_FRONTEND_BUILD=false

parse_package_args() {
  local allow_skip_frontend="$1"
  local usage_text="$2"
  shift 2

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --packager)
        case "${2:-}" in
          all) PACKAGERS=("deb" "rpm") ;;
          deb|rpm) PACKAGERS=("$2") ;;
          *) echo "Error: --packager must be all, deb, or rpm" >&2; exit 2 ;;
        esac
        shift 2
        ;;
      --version)
        VIRTBYTE_VERSION="${2:-}"
        shift 2
        ;;
      --arch)
        VIRTBYTE_ARCH="${2:-}"
        shift 2
        ;;
      --out-dir)
        OUT_DIR="${2:-}"
        shift 2
        ;;
      --skip-frontend-build)
        if [[ "$allow_skip_frontend" == "true" ]]; then
          SKIP_FRONTEND_BUILD=true
          shift
        else
          echo "Unknown option: $1" >&2
          echo "$usage_text" >&2
          exit 2
        fi
        ;;
      -h|--help)
        echo "$usage_text"
        exit 0
        ;;
      *)
        echo "Unknown option: $1" >&2
        echo "$usage_text" >&2
        exit 2
        ;;
    esac
  done
}

require_package_tools() {
  if ! command -v nfpm >/dev/null 2>&1 && [[ -x "${HOME:-}/go/bin/nfpm" ]]; then
    export PATH="${HOME}/go/bin:${PATH}"
  fi
  command -v uv >/dev/null 2>&1 || { echo "Error: uv not found" >&2; exit 1; }
  command -v nfpm >/dev/null 2>&1 || { echo "Error: nfpm not found (https://nfpm.goreleaser.com)" >&2; exit 1; }
}

stage_python_package() {
  local pkg="$1"
  local stage_dir="$2"
  (
    cd "$REPO_ROOT"
    uv venv --relocatable --python 3.14 "$stage_dir/venv"
    UV_PROJECT_ENVIRONMENT="$stage_dir/venv" UV_LINK_MODE=copy \
      uv sync --frozen --no-dev --package "$pkg" --no-editable \
        --reinstall-package "$pkg" --reinstall-package virtbyte-contracts
    # Native packages require the target distribution's Python 3.14 interpreter.
    ln -sfn /usr/bin/python3.14 "$stage_dir/venv/bin/python"
    sed -i 's|^home = .*|home = /usr/bin|' "$stage_dir/venv/pyvenv.cfg"
  )
}

run_nfpm_packagers() {
  local manifest_rel="$1"
  local pkg_prefix="$2"
  local stage_dir="$3"
  local rendered_cfg="$stage_dir/$(basename "$manifest_rel")"

  export STAGE_DIR="$stage_dir"
  export VIRTBYTE_VERSION VIRTBYTE_ARCH
  mkdir -p "$OUT_DIR"

  python3 - "$REPO_ROOT/$manifest_rel" "$rendered_cfg" <<'PY'
import os, pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
rendered = re.sub(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}",
    lambda m: os.environ.get(m.group(1)) or (m.group(2) if m.group(2) is not None else ""),
    text,
)
pathlib.Path(sys.argv[2]).write_text(rendered, encoding="utf-8")
PY

  for packager in "${PACKAGERS[@]}"; do
    echo "==> Packaging $pkg_prefix ($packager)"
    (
      cd "$REPO_ROOT"
      nfpm package \
        --config "$rendered_cfg" \
        --packager "$packager" \
        --target "$OUT_DIR"
    )
  done

  ls -lh "$OUT_DIR"/"$pkg_prefix"*
}

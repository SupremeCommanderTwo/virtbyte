#!/usr/bin/env bash
# Validate the Virtbyte Helm chart locally and in CI across deployment variants.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CHART_DIR="${CHART_DIR:-$REPO_ROOT/deploy/helm/virtbyte}"
PACKAGE_OUT=""

usage() {
  cat <<'EOF'
Usage: validate_helm.sh [options]

Options:
  --package [dir]   Package the Helm chart into <dir> (default: dist/charts)
  -h, --help        Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --package)
      if [[ -n "${2:-}" && "${2:-}" != -* ]]; then
        PACKAGE_OUT="$2"
        shift 2
      else
        PACKAGE_OUT="$REPO_ROOT/dist/charts"
        shift
      fi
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

command -v helm >/dev/null 2>&1 || {
  echo "Error: helm not found in PATH" >&2
  exit 1
}

render_and_check() {
  local profile="$1"
  shift
  local rendered
  rendered="$(mktemp)"
  trap 'rm -f "$rendered"' RETURN

  echo "==> helm lint ($profile)"
  helm lint --strict "$CHART_DIR" "$@"

  echo "==> helm template ($profile)"
  helm template virtbyte "$CHART_DIR" "$@" > "$rendered"

  if [[ ! -s "$rendered" ]]; then
    echo "Error: rendered output for $profile is empty" >&2
    exit 1
  fi

  if grep -q '<no value>' "$rendered"; then
    echo "Error: '<no value>' detected in rendered manifests for $profile" >&2
    exit 1
  fi

  if command -v python3 >/dev/null 2>&1 && python3 -c "import yaml" >/dev/null 2>&1; then
    python3 -c '
import sys, yaml
with open(sys.argv[1], encoding="utf-8") as fh:
    docs = [d for d in yaml.safe_load_all(fh) if d is not None]
assert len(docs) > 0, "no Kubernetes manifests rendered"
' "$rendered"
  fi
}

# Variant 3A (default): K8s control plane + bundled Postgres + external systemd agents
render_and_check "variant-3a-default" \
  --set oidc.clientSecret="ci-placeholder-oidc-secret"

# Variant 3B: Converged KVM worker nodes with agent DaemonSet enabled
render_and_check "variant-3b-daemonset" \
  --set oidc.clientSecret="ci-placeholder-oidc-secret" \
  --set agentDaemonSet.enabled=true \
  --set agentDaemonSet.allowVmActions=true \
  --set agentDaemonSet.allowConsole=true

# Variant 3C: Multi-replica HA + external PostgreSQL + cert-manager + PDB/HPA/ServiceMonitor
render_and_check "variant-3c-ha-external-db" \
  --set oidc.clientSecret="ci-placeholder-oidc-secret" \
  --set backend.replicaCount=2 \
  --set 'imageStorage.accessModes[0]=ReadWriteMany' \
  --set postgresql.enabled=false \
  --set externalDatabase.host="pg.example.internal" \
  --set externalDatabase.existingSecret="virtbyte-external-db" \
  --set ingress.certManagerClusterIssuer="letsencrypt-prod" \
  --set pdb.enabled=true \
  --set hpa.enabled=true \
  --set monitoring.serviceMonitor.enabled=true \
  --set monitoring.metricsSecretName="virtbyte-metrics-token"

if [[ -n "$PACKAGE_OUT" ]]; then
  mkdir -p "$PACKAGE_OUT"
  helm package "$CHART_DIR" --destination "$PACKAGE_OUT"
  ls -lh "$PACKAGE_OUT"
fi

echo "Helm chart validation passed across all profiles."

#!/usr/bin/env bash
# Stage the static project site and its shared branding assets.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
output="${1:-$repo_root/dist/pages}"

mkdir -p "$output/assets"
cp "$repo_root/site/"{index.html,style.css,site.js} "$output/"
cp "$repo_root/docs/assets/brand/virtbyte-logo.svg" "$output/assets/"
cp "$repo_root/docs/assets/workloads.png" "$output/assets/"
cp "$repo_root/LICENSE" "$output/"

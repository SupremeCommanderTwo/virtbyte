#!/usr/bin/env bash
# Stamp workspace distributions in a disposable release checkout.
set -euo pipefail

version="${1:?provide the release version}"
if [[ ! "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
  echo "Expected a stable release version (MAJOR.MINOR.PATCH)." >&2
  exit 1
fi

cd "$(dirname "${BASH_SOURCE[0]}")/.."
for project in virtbyte virtbyte-contracts virtbyte-backend virtbyte-agent; do
  uv version "$version" --package "$project" --frozen
done
# Keep locked third-party dependencies and refresh workspace version records.
uv lock

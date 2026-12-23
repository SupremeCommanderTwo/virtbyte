#!/usr/bin/env bash
# Verify both native package formats and execute the relocated launchers.
set -euo pipefail

packages="$(realpath "${1:?provide the native package directory}")"
version="${2:?provide the release version}"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

verify_package() {
  local package="$1"
  local component="$2"
  local destination="$scratch/$(basename "$package")"
  mkdir -p "$destination"

  case "$package" in
    *.deb)
      dpkg-deb -x "$package" "$destination"
      ;;
    *.rpm)
      (cd "$destination" && rpm2cpio "$package" | cpio -id --quiet)
      ;;
    *) echo "Unsupported native package format: $package" >&2; return 1 ;;
  esac

  test -s "$destination/usr/share/doc/virtbyte-$component/LICENSE"

  local runtime="/opt/virtbyte/agent-venv"
  local executable="virtbyte-agent"
  if [[ "$component" == "control-plane" ]]; then
    runtime="/opt/virtbyte/venv"
    executable="virtbyte-backend"
    test -s "$destination/opt/virtbyte/frontend/index.html"
    test -f "$destination/usr/share/virtbyte/tools/pki_types.py"
    test ! -e "$destination$runtime/bin/virtbyte-agent"
  else
    test ! -e "$destination/opt/virtbyte/frontend"
    test ! -e "$destination$runtime/bin/virtbyte-backend"
  fi

  test "$(readlink "$destination$runtime/bin/python")" == /usr/bin/python3.14
  grep -Fxq 'home = /usr/bin' "$destination$runtime/pyvenv.cfg"
  grep -Fxq 'relocatable = true' "$destination$runtime/pyvenv.cfg"

  if [[ -x /usr/bin/python3.14 ]]; then
    "$destination$runtime/bin/$executable" --help >/dev/null
    if [[ "$component" == "control-plane" ]]; then
      "$destination$runtime/bin/python" "$destination/usr/share/virtbyte/tools/pki_bootstrap.py" --help >/dev/null
    fi
  else
    docker run --rm --mount "type=bind,source=$destination,target=/package,readonly" \
      python:3.14-slim sh -ec '
        ln -s /usr/local/bin/python3.14 /usr/bin/python3.14
        "/package$1/bin/$2" --help >/dev/null
        if [ "$2" = virtbyte-backend ]; then
          "/package$1/bin/python" /package/usr/share/virtbyte/tools/pki_bootstrap.py --help >/dev/null
        fi
      ' sh "$runtime" "$executable"
  fi

  echo "Verified $(basename "$package")"
}

for component in control-plane agent; do
  verify_package "$packages/virtbyte-${component}_${version}_amd64.deb" "$component"
  verify_package "$packages/virtbyte-$component-$version-1.x86_64.rpm" "$component"
done

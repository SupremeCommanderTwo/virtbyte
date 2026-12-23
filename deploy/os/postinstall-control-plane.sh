#!/usr/bin/env bash
set -euo pipefail

if ! id -u virtbyte >/dev/null 2>&1; then
  useradd --system --user-group --home-dir /var/lib/virtbyte --shell /usr/sbin/nologin virtbyte
fi

install -d -m 0700 -o virtbyte -g virtbyte /var/lib/virtbyte /var/lib/virtbyte/images
install -d -m 0750 -o root -g virtbyte /etc/virtbyte/pki

if [[ -f /etc/virtbyte/backend.env ]]; then
  chown root:virtbyte /etc/virtbyte/backend.env
  chmod 0640 /etc/virtbyte/backend.env
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload || true
fi

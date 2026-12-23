#!/usr/bin/env bash
set -euo pipefail

if ! id -u virtbyte-agent >/dev/null 2>&1; then
  useradd --system --user-group --home-dir /var/lib/virtbyte-agent --shell /usr/sbin/nologin virtbyte-agent
fi

if getent group libvirt >/dev/null 2>&1; then
  usermod -aG libvirt virtbyte-agent
fi

install -d -m 0700 -o virtbyte-agent -g virtbyte-agent /var/lib/virtbyte-agent

if [[ -f /etc/virtbyte/agent.env ]]; then
  chown root:virtbyte-agent /etc/virtbyte/agent.env
  chmod 0640 /etc/virtbyte/agent.env
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload || true
fi

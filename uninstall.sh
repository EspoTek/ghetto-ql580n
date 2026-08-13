#!/bin/bash
# Remove everything ghetto-ql580n installed.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }

systemctl disable --now ql-proxy brother-snmp 2>/dev/null || true
rm -f /etc/systemd/system/ql-proxy.service \
      /etc/systemd/system/brother-snmp.service \
      /usr/local/sbin/ql-proxy.py \
      /usr/local/sbin/brother-snmp.py \
      /etc/avahi/services/brother-ql580n.service \
      /etc/udev/rules.d/60-ql570.rules
systemctl daemon-reload
udevadm control --reload
systemctl reload-or-restart avahi-daemon 2>/dev/null || true
echo "ghetto-ql580n removed. (Firewall rules for 9100/161/5353 were left in place.)"

#!/bin/bash
# ghetto-ql580n installer — turns a USB Brother QL-570 into a network QL-580N.
#
# From a clone:   sudo ./install.sh
# Or one-liner:   curl -sSL https://raw.githubusercontent.com/EspoTek/ghetto-ql580n/master/install.sh | sudo bash
set -euo pipefail

RAW_BASE="https://raw.githubusercontent.com/EspoTek/ghetto-ql580n/master"
FILES=(ql-proxy.py brother-snmp.py conf/60-ql570.rules
       conf/brother-ql580n-avahi.service conf/ql-proxy.service
       conf/brother-snmp.service)

[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
command -v systemctl >/dev/null || { echo "systemd required"; exit 1; }

# Locate payload: alongside this script (git clone) or fetch from GitHub.
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" 2>/dev/null && pwd)"
if [ ! -f "$SRC/ql-proxy.py" ]; then
    echo "==> fetching files from $RAW_BASE ..."
    SRC="$(mktemp -d)"
    mkdir -p "$SRC/conf"
    for f in "${FILES[@]}"; do
        curl -fsSL "$RAW_BASE/$f" -o "$SRC/$f"
    done
fi

echo "==> [1/6] Checking for QL-570 on USB (04f9:2028)..."
if command -v lsusb >/dev/null && lsusb | grep -q "04f9:2028"; then
    echo "    found."
else
    echo "    NOT detected — continuing anyway (udev picks it up when plugged in)."
fi

echo "==> [2/6] Installing dependencies (python3, avahi)..."
if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get install -y --no-install-recommends python3 avahi-daemon >/dev/null
elif command -v dnf >/dev/null; then
    dnf install -y python3 avahi >/dev/null
else
    echo "    unknown package manager — ensure python3 and avahi-daemon are installed."
fi

echo "==> [3/6] udev rule: stable /dev/ql570 symlink..."
install -m 644 "$SRC/conf/60-ql570.rules" /etc/udev/rules.d/60-ql570.rules
udevadm control --reload
udevadm trigger --subsystem-match=usbmisc || true

echo "==> [4/6] Installing services..."
if ss -tln 2>/dev/null | grep -q ":9100 "; then
    if ! systemctl is-active --quiet ql-proxy 2>/dev/null; then
        echo "ERROR: something else already listens on port 9100 (p910nd?)."
        echo "       Stop and disable it first, then re-run."
        exit 1
    fi
fi
install -m 755 "$SRC/ql-proxy.py" /usr/local/sbin/ql-proxy.py
install -m 755 "$SRC/brother-snmp.py" /usr/local/sbin/brother-snmp.py
install -m 644 "$SRC/conf/ql-proxy.service" /etc/systemd/system/ql-proxy.service
install -m 644 "$SRC/conf/brother-snmp.service" /etc/systemd/system/brother-snmp.service
systemctl daemon-reload
systemctl enable --now ql-proxy brother-snmp
systemctl enable --now avahi-daemon

echo "==> [5/6] Advertising 'Brother QL-580N' via mDNS..."
install -m 644 "$SRC/conf/brother-ql580n-avahi.service" \
    /etc/avahi/services/brother-ql580n.service
systemctl reload-or-restart avahi-daemon

echo "==> [6/6] Firewall (if ufw/firewalld active): 9100/tcp, 515/tcp, 161/udp, 5353/udp..."
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "^Status: active"; then
    ufw allow 9100/tcp >/dev/null
    ufw allow 515/tcp >/dev/null
    ufw allow 161/udp >/dev/null
    ufw allow 5353/udp >/dev/null
elif command -v firewall-cmd >/dev/null && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd -q --permanent --add-port=9100/tcp --add-port=515/tcp \
        --add-port=161/udp --add-port=5353/udp
    firewall-cmd -q --reload
fi

echo
echo "==> Verifying..."
sleep 2
systemctl is-active --quiet ql-proxy && echo "    ql-proxy: active" \
    || { echo "    ql-proxy FAILED:"; journalctl -u ql-proxy -n 5 --no-pager; exit 1; }
systemctl is-active --quiet brother-snmp && echo "    brother-snmp: active" \
    || { echo "    brother-snmp FAILED:"; journalctl -u brother-snmp -n 5 --no-pager; exit 1; }
if [ -e /dev/ql570 ]; then
    python3 - <<'EOF'
import socket
s = socket.create_connection(("127.0.0.1", 9100), timeout=3)
s.settimeout(3)
s.sendall(b"\x00" * 200 + b"\x1b\x40" + b"\x1b\x69\x53")
buf = b""
while len(buf) < 32:
    chunk = s.recv(32 - len(buf))
    if not chunk:
        break
    buf += chunk
s.close()
assert len(buf) == 32, f"expected 32 status bytes, got {len(buf)}"
print(f"    live printer status OK — media: {buf[10]}mm x {buf[17]}mm")
EOF
else
    echo "    /dev/ql570 not present (printer unplugged/off) — will work once connected."
fi

echo
echo "Done. Your network now has a 'Brother QL-580N' at this machine's address."
echo "Point Brother apps/drivers at it (they discover it via Bonjour/SNMP), or"
echo "print raw to port 9100. Logs: journalctl -u ql-proxy -f"

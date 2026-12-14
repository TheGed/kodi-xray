#!/bin/sh
set -eu
CTID="${XRAY_CTID:-113}"
BUNDLE="${1:?usage: update.sh /path/to/kodi-xray.tar.gz}"
pct push "$CTID" "$BUNDLE" /root/kodi-xray.tar.gz
# Stops at the first failed step (review #19), and the services must come back.
pct exec "$CTID" -- sh -c 'set -e
# The gallery runs inside the engine. Retire the separate service on upgrades.
if [ -f /etc/systemd/system/xray-worker.service ]; then
  systemctl disable --now xray-worker.service
fi
systemctl stop xray-api
tar -xzf /root/kodi-xray.tar.gz -C /opt/xray --strip-components=1
rm /root/kodi-xray.tar.gz
/opt/xray/.venv/bin/pip install --upgrade /opt/xray
if [ -L /usr/local/bin/xrayctl ]; then unlink /usr/local/bin/xrayctl; fi
install -m 0755 /opt/xray/infra/bin/xrayctl /usr/local/bin/xrayctl
install -m 0644 /opt/xray/infra/config/nftables.conf /etc/nftables.conf
for unit in xray-firewall xray-api; do
  install -m 0644 /opt/xray/infra/systemd/$unit.service /etc/systemd/system/$unit.service
done
systemctl daemon-reload
systemctl enable xray-firewall.service
systemctl restart xray-firewall xray-api
if [ -f /var/lib/xray/xray.db ]; then chmod 0640 /var/lib/xray/xray.db; fi
systemctl is-active xray-firewall
systemctl is-active xray-api'

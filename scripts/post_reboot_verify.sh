#!/bin/bash
# After a reboot, wait for services then print a short health snapshot.
# Point this at your pi-monitor /api/health if you run the dashboard.

set -u

PI_HOME="${PI_HOME:-${HOME:-/home/pi}}"
LOG="${REBOOT_VERIFY_LOG:-$PI_HOME/pi-post-reboot-verify.log}"
SETTLE_SEC="${SETTLE_SEC:-15}"
MONITOR_HEALTH="${MONITOR_HEALTH_URL:-http://127.0.0.1:8080/api/health}"
read -r -a CHECK_SERVICES <<< "${CHECK_SERVICES:-pihole-FTL dnscrypt-proxy pi-monitor smbd plexmediaserver}"

exec >>"$LOG" 2>&1
echo "===== $(date) boot verify start ====="
sleep "$SETTLE_SEC"
uptime
free -h

echo '--- services ---'
for u in "${CHECK_SERVICES[@]}"; do
    printf '%-20s %s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)"
done

echo '--- dns ---'
if command -v dig >/dev/null 2>&1; then
    dig @127.0.0.1 example.com +short +time=3 | head -3
fi

echo '--- pi-monitor ---'
if command -v curl >/dev/null 2>&1; then
    curl -sS --max-time 3 "$MONITOR_HEALTH" || echo 'monitor health fail'
fi

echo "===== $(date) boot verify done ====="
exit 0

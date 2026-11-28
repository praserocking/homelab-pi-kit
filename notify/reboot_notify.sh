#!/usr/bin/env bash
# Post a short "Pi is up" note after boot (oneshot systemd unit).

set -u

export HOME="${HOME:-/home/pi}"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

TG_NOTIFY="${TG_NOTIFY:-$(dirname "$0")/tg-notify}"
LOG_FILE="${REBOOT_NOTIFY_LOG:-$HOME/pi_reboot_notify.log}"
MAX_WAIT_SEC="${REBOOT_NOTIFY_NET_WAIT:-120}"
IFACE="${ETH_IFACE:-eth0}"

log() {
    local line="[$(date '+%Y-%m-%d %H:%M:%S')] $*"
    echo "$line"
    mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
    echo "$line" >>"$LOG_FILE" 2>/dev/null || true
}

wait_for_network() {
    local i=0
    while [[ $i -lt $MAX_WAIT_SEC ]]; do
        if /usr/bin/python3 - <<'PY' 2>/dev/null
import socket
s = socket.socket()
s.settimeout(3)
try:
    s.connect(("api.telegram.org", 443))
    raise SystemExit(0)
except Exception:
    raise SystemExit(1)
finally:
    s.close()
PY
        then
            return 0
        fi
        sleep 2
        i=$((i + 2))
    done
    return 1
}

boot_iso=$(uptime -s 2>/dev/null || date '+%Y-%m-%d %H:%M:%S')
kernel=$(uname -r)
host=$(hostname)
ip=$(ip -4 -o addr show dev "$IFACE" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)
ip=${ip:-unknown}
uptime_pretty=$(uptime -p 2>/dev/null || true)
temp=""
if command -v vcgencmd >/dev/null 2>&1; then
    temp=$(vcgencmd measure_temp 2>/dev/null || true)
fi

msg="Pi is up — ${host}
$(date '+%a %d %b %H:%M %Z')
IP: ${ip}
Kernel: ${kernel}
Boot: ${boot_iso}"
if [[ -n "$uptime_pretty" ]]; then
    msg+=$'\n'"Uptime: ${uptime_pretty}"
fi
if [[ -n "$temp" ]]; then
    msg+=$'\n'"Temp: ${temp}"
fi

log "=== reboot notify starting ==="
if ! wait_for_network; then
    log "WARN Telegram not reachable within ${MAX_WAIT_SEC}s; trying send anyway"
fi

if [[ ! -f "$TG_NOTIFY" ]]; then
    log "ERR tg-notify missing: $TG_NOTIFY"
    exit 1
fi

out=$("$TG_NOTIFY" --raw "$msg" 2>&1) && rc=0 || rc=$?
if [[ $rc -eq 0 ]]; then
    log "OK sent"
    exit 0
fi
log "ERR send failed (rc=$rc): $out"
exit 1

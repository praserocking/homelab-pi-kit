#!/bin/bash
# Daily Pi maintenance — lightweight, no reboot.
# Optional: REBOOT=1 daily_cleanup.sh
# Optional: NOTIFY_HOOK=/path/to/script  — called at the end with a facts JSON path.
# Copy config.example.env and export it, or edit the defaults below.

set -u

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export DEBIAN_FRONTEND=noninteractive
export APT_LISTCHANGES_FRONTEND=none
export NEEDRESTART_MODE=a

PI_HOME="${PI_HOME:-${HOME:-/home/pi}}"
LOG_FILE="${MAINTENANCE_LOG:-$PI_HOME/pi_maintenance.log}"
DISK_WARN_PCT="${DISK_WARN_PCT:-80}"
PLEX_CACHE_MAX_MB="${PLEX_CACHE_MAX_MB:-512}"
LOG_MAX_BYTES=$((2 * 1024 * 1024))
PLEX_CACHE_ROOT="${PLEX_CACHE_ROOT:-/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Cache}"

# Space-separated mount points to check (root plus extra disks).
read -r -a WATCH_MOUNTS <<< "${WATCH_MOUNTS:-/ /mnt/media /mnt/bulk}"
read -r -a CHECK_SERVICES <<< "${CHECK_SERVICES:-plexmediaserver smbd pihole-FTL transmission-daemon pi-monitor}"

ETH_IFACE="${ETH_IFACE:-eth0}"
ETH_WANT_MBPS="${ETH_WANT_MBPS:-1000}"
ETH_BOUNCE_SLEEP=5
ETH_WAIT_UP=20
ETH_SPEED=""
ETH_BOUNCED=0
ETH_NOTE=""

mkdir -p "$(dirname "$LOG_FILE")"
if [[ -f "$LOG_FILE" ]] && [[ $(stat -c%s "$LOG_FILE" 2>/dev/null || echo 0) -gt $LOG_MAX_BYTES ]]; then
    tail -c "$LOG_MAX_BYTES" "$LOG_FILE" > "${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "$LOG_FILE"
fi

exec 1> >(tee -a "$LOG_FILE") 2>&1

WARN_COUNT=0
WARN_NOTES=()
DISK_LINES=()
PLEX_CLEARED=()
SERVICES_DOWN=()

log()  { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }
ok()   { log "OK  $*"; }
warn() {
    log "WARN $*"
    WARN_COUNT=$((WARN_COUNT + 1))
    if [[ ${#WARN_NOTES[@]} -lt 8 ]]; then
        WARN_NOTES+=("$*")
    fi
}

check_service() { systemctl is-active --quiet "$1"; }

dir_size_mb() {
    local path=$1
    [[ -d "$path" ]] || { echo 0; return; }
    du -sm "$path" 2>/dev/null | awk '{print $1}'
}

eth_sysfs() {
    local f="/sys/class/net/${ETH_IFACE}/$1"
    [[ -r "$f" ]] && cat "$f" 2>/dev/null
}

# Some Pi 5 PHYs flap and come back at 100 Mb/s. Bounce the link; do not force 1000.
ensure_eth_gigabit() {
    local iface="$ETH_IFACE"
    local speed carrier i

    if [[ ! -d "/sys/class/net/${iface}" ]]; then
        ETH_SPEED="missing"
        ETH_NOTE="${iface} missing"
        warn "eth ${iface} missing"
        return 0
    fi

    carrier=$(eth_sysfs carrier || echo 0)
    speed=$(eth_sysfs speed || echo "")
    ETH_SPEED="${speed:-n/a}"

    if [[ "$carrier" != "1" ]]; then
        ETH_NOTE="${iface} no carrier (speed=${ETH_SPEED})"
        warn "eth ${iface} no carrier (speed=${ETH_SPEED})"
        return 0
    fi

    if [[ "$speed" == "$ETH_WANT_MBPS" ]]; then
        ETH_NOTE="${iface} ${speed} Mb/s"
        ok "eth ${iface} ${speed} Mb/s"
        return 0
    fi

    log "eth ${iface} at ${speed:-n/a} Mb/s (want ${ETH_WANT_MBPS}); bouncing link ${ETH_BOUNCE_SLEEP}s..."
    sudo ip link set "$iface" down 2>/dev/null || true
    sleep "$ETH_BOUNCE_SLEEP"
    sudo ip link set "$iface" up 2>/dev/null || true
    ETH_BOUNCED=1

    i=0
    while [[ $i -lt $ETH_WAIT_UP ]]; do
        sleep 1
        i=$((i + 1))
        carrier=$(eth_sysfs carrier || echo 0)
        speed=$(eth_sysfs speed || echo "")
        if [[ "$carrier" == "1" && "$speed" == "$ETH_WANT_MBPS" ]]; then
            break
        fi
    done

    i=0
    while [[ $i -lt 15 ]]; do
        if ip -4 -o addr show dev "$iface" 2>/dev/null | grep -q ' inet '; then
            break
        fi
        sleep 1
        i=$((i + 1))
    done

    speed=$(eth_sysfs speed || echo "")
    ETH_SPEED="${speed:-n/a}"
    if [[ "$speed" == "$ETH_WANT_MBPS" ]]; then
        ETH_NOTE="${iface} bounced; now ${speed} Mb/s"
        warn "eth ${iface} was not 1G; bounced; now ${speed} Mb/s"
    else
        ETH_NOTE="${iface} still ${ETH_SPEED} Mb/s after bounce — check cable/switch"
        warn "eth ${iface} still ${ETH_SPEED} Mb/s after bounce — check cable/switch, do not force 1000"
    fi
}

run_notify_hook() {
    local hook="${NOTIFY_HOOK:-}"
    if [[ -z "$hook" ]]; then
        return 0
    fi
    if [[ ! -x "$hook" && ! -f "$hook" ]]; then
        log "WARN NOTIFY_HOOK missing: ${hook}"
        return 0
    fi

    local facts_file
    facts_file=$(mktemp /tmp/pi-cleanup-facts.XXXXXX.json) || return 0

    WARN_COUNT="$WARN_COUNT" \
    UPGRADE_NOTE="$UPGRADE_NOTE" \
    APT_OK="$APT_OK" \
    ELAPSED="$ELAPSED" \
    TEMP_LINE="$TEMP_LINE" \
    ETH_NOTE="$ETH_NOTE" \
    ETH_SPEED="$ETH_SPEED" \
    ETH_BOUNCED="$ETH_BOUNCED" \
    PLEX_CLEARED_JSON="$(printf '%s\n' "${PLEX_CLEARED[@]+"${PLEX_CLEARED[@]}"}" | /usr/bin/python3 -c 'import json,sys; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')" \
    DISK_LINES_JSON="$(printf '%s\n' "${DISK_LINES[@]+"${DISK_LINES[@]}"}" | /usr/bin/python3 -c 'import json,sys; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')" \
    SERVICES_DOWN_JSON="$(printf '%s\n' "${SERVICES_DOWN[@]+"${SERVICES_DOWN[@]}"}" | /usr/bin/python3 -c 'import json,sys; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')" \
    WARN_NOTES_JSON="$(printf '%s\n' "${WARN_NOTES[@]+"${WARN_NOTES[@]}"}" | /usr/bin/python3 -c 'import json,sys; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')" \
    /usr/bin/python3 - "$facts_file" <<'PY'
import json, os, sys
from datetime import datetime
path = sys.argv[1]
facts = {
    "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M %Z").strip(),
    "elapsed_seconds": int(os.environ.get("ELAPSED") or 0),
    "warning_count": int(os.environ.get("WARN_COUNT") or 0),
    "packages": os.environ.get("UPGRADE_NOTE") or "n/a",
    "apt_update_ok": os.environ.get("APT_OK", "1") == "1",
    "plex_cache_cleared": json.loads(os.environ.get("PLEX_CLEARED_JSON") or "[]"),
    "disks": json.loads(os.environ.get("DISK_LINES_JSON") or "[]"),
    "services_down": json.loads(os.environ.get("SERVICES_DOWN_JSON") or "[]"),
    "temperature": os.environ.get("TEMP_LINE") or None,
    "ethernet": os.environ.get("ETH_NOTE") or None,
    "ethernet_speed_mbps": os.environ.get("ETH_SPEED") or None,
    "ethernet_bounced": os.environ.get("ETH_BOUNCED", "0") == "1",
    "warnings": json.loads(os.environ.get("WARN_NOTES_JSON") or "[]"),
}
with open(path, "w", encoding="utf-8") as f:
    json.dump(facts, f, indent=2)
PY

    if "$hook" "$facts_file"; then
        ok "notify hook ran"
    else
        warn "notify hook failed"
    fi
    rm -f "$facts_file" 2>/dev/null || true
}

START_TS=$(date +%s)
log "=== Maintenance started ==="

ensure_eth_gigabit

log "Vacuuming journal (keep 7 days)..."
if sudo journalctl --vacuum-time=7d; then
    ok "journal vacuum"
else
    warn "journal vacuum failed"
fi

log "Refreshing package lists..."
APT_OK=1
if sudo apt-get update -qq; then
    ok "apt update"
else
    warn "apt update failed (continuing)"
    APT_OK=0
fi

UPGRADABLE=$(apt-get -s upgrade 2>/dev/null | awk '/^Inst /{c++} END{print c+0}')
UPGRADE_NOTE="none pending"
if [[ "${UPGRADABLE:-0}" -gt 0 ]]; then
    log "Upgrading ${UPGRADABLE} package(s)..."
    if sudo apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade; then
        ok "apt upgrade"
        UPGRADE_NOTE="upgraded ${UPGRADABLE} package(s)"
    else
        warn "apt upgrade had errors"
        UPGRADE_NOTE="upgrade attempted (${UPGRADABLE}) with errors"
    fi
    sudo apt-get -y autoremove --purge >/dev/null 2>&1 || true
    sudo apt-get autoclean -qq >/dev/null 2>&1 || true
else
    ok "no package upgrades pending"
fi

log "Pruning old rotated logs (>14 days)..."
sudo find /var/log -type f \( -name '*.gz' -o -name '*.1' -o -name '*.old' \) -mtime +14 -delete 2>/dev/null || true
ok "log prune"

if check_service plexmediaserver; then
    for sub in PhotoTranscoder Transcode; do
        cache_dir="${PLEX_CACHE_ROOT}/${sub}"
        size_mb=$(dir_size_mb "$cache_dir")
        if [[ "$size_mb" -gt "$PLEX_CACHE_MAX_MB" ]]; then
            log "Plex ${sub} cache is ${size_mb}MB (>${PLEX_CACHE_MAX_MB}MB); clearing..."
            sudo find "$cache_dir" -mindepth 1 -delete 2>/dev/null || true
            ok "cleared Plex ${sub} (${size_mb}MB)"
            PLEX_CLEARED+=("${sub} ${size_mb}MB")
        else
            ok "Plex ${sub} cache fine (${size_mb}MB)"
        fi
    done
else
    log "plexmediaserver not running; skipped cache check"
fi

if check_service pihole-FTL; then
    ok "pihole-FTL running (gravity/logs left to Pi-hole cron)"
else
    warn "pihole-FTL not running"
fi

if check_service smbd; then
    ok "smbd running"
else
    warn "smbd not running"
fi

log "Pruning temp files older than 7 days..."
sudo find /tmp /var/tmp -xdev -type f -mtime +7 -delete 2>/dev/null || true
sudo find /tmp /var/tmp -xdev -type d -empty -mtime +7 -delete 2>/dev/null || true
ok "temp prune"

log "Disk usage:"
for mnt in "${WATCH_MOUNTS[@]}"; do
    if findmnt -rno TARGET "$mnt" >/dev/null 2>&1 || [[ "$mnt" == "/" ]]; then
        read -r use_pct avail < <(df -P "$mnt" 2>/dev/null | awk 'NR==2 {gsub(/%/,"",$5); print $5, $4}')
        human=$(df -hP "$mnt" 2>/dev/null | awk 'NR==2 {print $3"/"$2" used, "$4" free"}')
        log "  ${mnt}: ${human}"
        DISK_LINES+=("${mnt}: ${human}")
        if [[ -n "${use_pct:-}" ]] && [[ "$use_pct" -gt "$DISK_WARN_PCT" ]]; then
            warn "disk usage on ${mnt} is ${use_pct}% (threshold ${DISK_WARN_PCT}%)"
        fi
    else
        warn "mount ${mnt} not present"
        DISK_LINES+=("${mnt}: not mounted")
    fi
done

log "Memory:"
free -h | sed 's/^/  /'
log "Load: $(cat /proc/loadavg)"
TEMP_LINE=""
if command -v vcgencmd >/dev/null 2>&1; then
    TEMP_LINE=$(vcgencmd measure_temp 2>/dev/null || true)
    log "Temp: ${TEMP_LINE}"
fi

for svc in "${CHECK_SERVICES[@]}"; do
    if check_service "$svc"; then
        ok "service ${svc}"
    else
        warn "service ${svc} inactive"
        SERVICES_DOWN+=("$svc")
    fi
done

ELAPSED=$(( $(date +%s) - START_TS ))
log "=== Maintenance completed in ${ELAPSED}s ==="

run_notify_hook

if [[ "${REBOOT:-0}" == "1" ]]; then
    log "REBOOT=1 set — rebooting now"
    sudo reboot
fi

exit 0

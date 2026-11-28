#!/usr/bin/env bash
# Copy a list of markdown/notes onto a bulk disk so they survive a microSD loss.
# List file format (one per line):  /absolute/or/HOME-relative/src   dest-relative-path

set -u

export PATH="/usr/local/bin:/usr/bin:/bin"

PI_HOME="${PI_HOME:-${HOME:-/home/pi}}"
DEST_ROOT="${DOCS_DEST:-/mnt/bulk/pi-docs}"
DEST_MOUNT="${DOCS_DEST_MOUNT:-/mnt/bulk}"
LOG_FILE="${DOCS_SYNC_LOG:-$PI_HOME/pi_markdown_sync.log}"
LIST_FILE="${DOCS_LIST:-$PI_HOME/homelab-pi-kit/scripts/docs-list.example}"
STAMP_FILE="${DEST_ROOT}/LAST_SYNC.txt"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

mkdir -p "$(dirname "$LOG_FILE")"
exec >>"$LOG_FILE" 2>&1

log "=== docs sync started ==="

if ! findmnt -rno TARGET "$DEST_MOUNT" >/dev/null 2>&1; then
    log "ERR ${DEST_MOUNT} not mounted — skip"
    exit 1
fi

if [[ ! -f "$LIST_FILE" ]]; then
    log "ERR list file missing: ${LIST_FILE}"
    exit 1
fi

mkdir -p "$DEST_ROOT" || {
    log "ERR cannot create $DEST_ROOT"
    exit 1
}

copy_one() {
    local src=$1
    local rel=$2
    local dest="${DEST_ROOT}/${rel}"
    src="${src/#\~/$PI_HOME}"
    if [[ ! -f "$src" ]]; then
        log "WARN missing source: $src"
        return 1
    fi
    mkdir -p "$(dirname "$dest")"
    if cp -a "$src" "$dest"; then
        log "OK  $src → $dest"
        return 0
    fi
    log "ERR failed: $src"
    return 1
}

errs=0
copied=0
while read -r src rel || [[ -n "${src:-}" ]]; do
    [[ -z "${src:-}" || "$src" == \#* ]] && continue
    copy_one "$src" "$rel" && copied=$((copied + 1)) || errs=$((errs + 1))
done < <(awk 'NF>=2 && $1 !~ /^#/ {print $1, $2}' "$LIST_FILE")

{
    echo "Last sync: $(date -Is)"
    echo "Host: $(hostname)"
    echo "List: ${LIST_FILE}"
    echo "Destination: ${DEST_ROOT}/"
    echo "Copied: ${copied}"
    if [[ "$errs" -eq 0 ]]; then
        echo "Result: OK"
    else
        echo "Result: ${errs} error(s)"
    fi
} >"$STAMP_FILE"

if [[ -f "$LOG_FILE" ]] && [[ $(stat -c%s "$LOG_FILE" 2>/dev/null || echo 0) -gt 524288 ]]; then
    tail -c 262144 "$LOG_FILE" >"${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "$LOG_FILE"
fi

if [[ "$errs" -eq 0 ]]; then
    log "=== docs sync OK (${copied} files) ==="
    exit 0
fi
log "=== docs sync finished with ${errs} error(s) ==="
exit 1

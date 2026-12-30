#!/bin/sh
# Daily PostgreSQL custom-format backup loop for the Docker Compose backup service.
# Usage:
#   sh scripts/backup_db.sh --once   # run one backup and exit
#   sh scripts/backup_db.sh          # loop every BACKUP_INTERVAL_SECONDS (default 86400)
#
# Uses libpq env vars (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE) set by compose.
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
DATABASE="${PGDATABASE:-pakistan_news}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
ONCE=0
if [ "${1:-}" = "--once" ]; then
    ONCE=1
fi

log() {
    printf '%s backup_db: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

run_backup() {
    mkdir -p "$BACKUP_DIR"
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    final="$BACKUP_DIR/${DATABASE}_${stamp}.dump"
    partial="$final.partial"
    log "starting backup to $final"
    if ! pg_dump --format=custom --no-owner --no-privileges --file="$partial" "$DATABASE"; then
        log "backup FAILED; leaving partial file for inspection: $partial"
        return 1
    fi
    mv "$partial" "$final"
    log "backup complete: $final ($(wc -c < "$final" | tr -d ' ') bytes)"
    if [ "$RETENTION_DAYS" -gt 0 ] 2>/dev/null; then
        find "$BACKUP_DIR" -maxdepth 1 -type f -name "${DATABASE}_*.dump" \
            -mtime "+$RETENTION_DAYS" -delete 2>/dev/null || true
        find "$BACKUP_DIR" -maxdepth 1 -type f -name "${DATABASE}_*.dump.partial" \
            -mtime +1 -delete 2>/dev/null || true
    fi
    return 0
}

if [ "$ONCE" -eq 1 ]; then
    run_backup
    exit $?
fi

while true; do
    if run_backup; then
        sleep "$INTERVAL"
    else
        log "retrying after 300s"
        sleep 300
    fi
done

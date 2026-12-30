#!/bin/sh
# Restore a custom-format backup into a throwaway database, verify core tables,
# then drop the throwaway database. Works inside the compose `backup` service:
#   docker compose exec backup sh /scripts/verify_backup.sh /backups/<file>.dump
set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: $0 <backup-file.dump>" >&2
    exit 2
fi

BACKUP_FILE="$1"
if [ ! -f "$BACKUP_FILE" ]; then
    echo "backup file not found: $BACKUP_FILE" >&2
    exit 1
fi

ADMIN_DB="${PGADMIN_DATABASE:-postgres}"
TARGET="${PGDATABASE:-pakistan_news}_restore_test_$(date -u +%Y%m%dT%H%M%SZ)_$$"

cleanup() {
    psql -d "$ADMIN_DB" -v ON_ERROR_STOP=1 \
        -c "DROP DATABASE IF EXISTS \"$TARGET\" WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

psql -d "$ADMIN_DB" -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$TARGET\"" >/dev/null
pg_restore --no-owner --no-privileges --exit-on-error \
    --dbname="$TARGET" "$BACKUP_FILE"

for table in sources items outputs publications approval_notifications alert_states alembic_version; do
    exists="$(psql -d "$TARGET" -tAc "SELECT to_regclass('public.$table') IS NOT NULL")"
    if [ "$exists" != "t" ]; then
        echo "restore verification FAILED: missing table $table" >&2
        exit 1
    fi
done

vector_ext="$(psql -d "$TARGET" -tAc "SELECT count(*) FROM pg_extension WHERE extname = 'vector'")"
if [ "$vector_ext" != "1" ]; then
    echo "restore verification FAILED: pgvector extension missing" >&2
    exit 1
fi

counts="$(psql -d "$TARGET" -tAc \
    "SELECT 'sources=' || (SELECT count(*) FROM sources) ||
            ' items=' || (SELECT count(*) FROM items) ||
            ' outputs=' || (SELECT count(*) FROM outputs) ||
            ' publications=' || (SELECT count(*) FROM publications)")"
echo "restore verification OK: $counts"

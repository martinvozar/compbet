#!/bin/bash
# Daily pg_dump to /backups; --once does a single dump and exits.
set -u
export PGPASSWORD="${PGPASSWORD:-compbet}"
HOST="${PGHOST:-db}"
USER_="${PGUSER:-compbet}"
DB="${PGDATABASE:-compbet}"

dump() {
  f="/backups/compbet-$(date +%Y%m%d).dump"
  if pg_dump -h "$HOST" -U "$USER_" -Fc -f "$f.tmp" "$DB"; then
    mv "$f.tmp" "$f"
    echo "backup written: $f"
  else
    rm -f "$f.tmp"
    echo "backup FAILED" >&2
    return 1
  fi
  find /backups -name 'compbet-*.dump' -mtime +14 -delete
}

if [ "${1:-}" = "--once" ]; then
  dump
  exit $?
fi

while true; do
  dump || true
  sleep 86400
done

#!/bin/bash
# First dump at container start, then every 24 h, to /backups; --once = single dump and exit.
set -u
export PGPASSWORD="${PGPASSWORD:-compbet}"
HOST="${PGHOST:-db}"
USER_="${PGUSER:-compbet}"
DB="${PGDATABASE:-compbet}"

trap 'exit 0' TERM INT

dump_once() {
  f="/backups/compbet-$(date +%Y%m%d).dump"
  if pg_dump -h "$HOST" -U "$USER_" -Fc -f "$f.tmp" "$DB"; then
    mv "$f.tmp" "$f"
    echo "backup written: $f"
    return 0
  fi
  rm -f "$f.tmp"
  return 1
}

dump() {
  for attempt in 1 2 3; do
    if dump_once; then
      find /backups -name 'compbet-*.dump' -mtime +14 -delete
      return 0
    fi
    echo "backup attempt $attempt failed" >&2
    [ "$attempt" -lt 3 ] && { sleep 60 & wait $!; }
  done
  echo "backup FAILED" >&2
  return 1
}

if [ "${1:-}" = "--once" ]; then
  dump
  exit $?
fi

while true; do
  dump || true
  sleep 86400 &
  wait $!
done

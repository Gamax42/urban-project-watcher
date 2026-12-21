#!/bin/sh
# Run the application as PUID:PGID with the requested umask, never as root (spec §12.1).
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
umask "${UMASK:-022}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p /config
    # Only fix ownership when needed, so large /config folders start fast.
    if [ "$(stat -c %u:%g /config)" != "${PUID}:${PGID}" ]; then
        chown -R "${PUID}:${PGID}" /config
    fi
    exec gosu "${PUID}:${PGID}" "$@"
fi

exec "$@"

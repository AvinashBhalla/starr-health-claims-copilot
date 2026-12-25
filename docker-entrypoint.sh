#!/bin/sh
set -eu

if [ "$(id -u)" -eq 0 ]; then
    if [ "$(stat -c '%u' /srv/starr/data)" != "10001" ]; then
        chown -R 10001:10001 /srv/starr/data
    fi
    exec gosu 10001:10001 "$@"
fi

exec "$@"

#!/bin/sh
# Start the private print server as root, then run the app as an ordinary user.
set -e

if [ -z "$APP_PASSWORD" ]; then
    echo "APP_PASSWORD is not set. Copy .env.example to .env and choose one." >&2
    exit 1
fi

mkdir -p /run/cups
rm -f /run/cups/cups.sock
env -u APP_PASSWORD -u ANTHROPIC_API_KEY /usr/sbin/cupsd
chown brief:brief /data

exec setpriv --reuid=brief --regid=brief --init-groups env HOME=/home/brief "$@"

#!/bin/sh
# Run as PUID:PGID (Unraid default 99:100 = nobody:users) so notes on the NAS share stay editable over SMB.
set -e
umask "${UMASK:-002}"

if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-99}"
  PGID="${PGID:-100}"
  if ! getent group "$PGID" >/dev/null 2>&1; then
    groupadd -o -g "$PGID" summaryhub
  fi
  if ! getent passwd "$PUID" >/dev/null 2>&1; then
    useradd -o -u "$PUID" -g "$PGID" -d /config -s /usr/sbin/nologin summaryhub
  fi
  # only the app's own data folder is changed; the library and processing shares are left as they are
  mkdir -p /config/cache
  chown -R "$PUID:$PGID" /config
  exec gosu "$PUID:$PGID" "$@"
fi
exec "$@"

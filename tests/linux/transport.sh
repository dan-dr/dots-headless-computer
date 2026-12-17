#!/bin/sh
# A private network namespace has only loopback. Never passes real credentials.
set -eu
[ "$(id -u)" != 0 ] || { echo "Run without sudo on a disposable VM after prepare." >&2; exit 2; }
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
exec sudo unshare --net sh -ec '
    ip link set lo up
    runuser -u "$1" -- /usr/bin/python3 -ISB "$2/device_login.py"
    runuser -u "$1" -- /usr/bin/python3 -ISB "$2/private_terminal.py"
    exec runuser -u "$1" -- /usr/bin/python3 -ISB "$2/transport.py" --heartbeat
' sh "$(id -un)" "$here"

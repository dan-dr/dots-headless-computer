#!/bin/sh
# Use a single private port forward to a prepared host. The server keeps the CLI.
set -eu
if [ "$#" != 1 ] || [ -z "$1" ]; then
    echo "Usage: ./examples/unkernel/remote.sh ssh-host" >&2
    exit 2
fi
case "$1" in
    -*|*[!A-Za-z0-9_@.-]*) echo "Use a simple SSH host alias or user@hostname." >&2; exit 2 ;;
esac
exec ssh -t -a -x -o ExitOnForwardFailure=yes \
    -L 127.0.0.1:47821:127.0.0.1:47821 -- "$1" \
    'sudo -H -u dots-run /opt/dots-headless-computer/unkernel/tab.sh host'

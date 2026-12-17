#!/bin/sh
# Run as the owner on the computer with the browser. Never pipe this through an agent.
set -eu
umask 077
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
if ! command -v python3 >/dev/null; then
    echo "No client Python 3. Use a private SSH terminal and run sudo /opt/dots-headless-computer/setup.sh there." >&2
    exit 1
fi
exec python3 -ISB "$here/scripts/client.py" "$@"

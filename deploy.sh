#!/bin/sh
# Agent entry point. This process never runs the sign-in flow in its own terminal.
set -eu
umask 077
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
exec python3 -ISB "$here/scripts/deploy.py" "$@"

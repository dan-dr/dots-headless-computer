#!/bin/sh
# Run as a regular Linux user. Only a disposable guest does a system installation.
set -eu
umask 077
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
exec python3 -ISB "$here/vm.py" "$@"

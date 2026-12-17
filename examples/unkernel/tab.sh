#!/bin/sh
set -eu
umask 077
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
exec python3 -ISB "$here/tab.py" "$@"

#!/bin/sh
# Only on a fresh, disposable Debian cloud VM with its standard debian user.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077
if [ "$#" != 2 ] || [ "$1" != --disposable ] || [ "$(id -u)" != 0 ]; then
    echo "Usage on a fresh Debian VM: sudo ./tests/linux/ssh.sh --disposable /absolute/package.tar.gz" >&2
    exit 2
fi
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
# The inner shell expands its own positional parameters after unshare.
# shellcheck disable=SC2016
exec unshare --net /bin/sh -ec '
    ip link set lo up
    exec /usr/bin/python3 -ISB "$1/ssh_deploy.py" --disposable "$2"
' sh "$here" "$2"

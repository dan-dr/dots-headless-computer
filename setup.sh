#!/bin/sh
# Use a reviewed checkout. Packages are installed by deps or an explicit Ubuntu opt-in.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
if [ "$#" -gt 0 ] && [ "$1" = provision ]; then
    [ "$(id -u)" = 0 ] || { echo "Run sudo ./setup.sh provision" >&2; exit 2; }
    if [ "$(uname -s)" != Linux ] || [ ! -d /run/systemd/system ] ||
        ! command -v systemctl >/dev/null || ! command -v systemd-analyze >/dev/null; then
        echo "Use a Linux host running systemd." >&2
        exit 1
    fi
    case "$(uname -m)" in x86_64|aarch64) ;; *) echo "Unsupported CPU." >&2; exit 1 ;; esac
    for location in /opt/dots-headless-computer /etc/dots-headless-computer \
        /etc/systemd/system/dots-headless-computer.service /var/lib/dots-auth /var/lib/dots-run; do
        if [ -e "$location" ] || [ -L "$location" ]; then
            echo "Existing connector files. Inspect before continuing." >&2
            exit 1
        fi
    done
    for name in dots-auth dots-run; do
        if id -u "$name" >/dev/null 2>&1 || getent group "$name" >/dev/null 2>&1; then
            echo "A service account or group already exists. Inspect first." >&2
            exit 1
        fi
    done
    [ "$(systemctl show dots-headless-computer.service -p LoadState --value)" = not-found ] ||
        { echo "A service with this name exists. Inspect first." >&2; exit 1; }
    shift
    /bin/sh "$here/setup.sh" deps
    exec /bin/sh "$here/setup.sh" prepare "$@"
fi
if [ "${1:-}" = deps ]; then
    [ "$#" = 1 ] || { echo "Usage: sudo ./setup.sh deps" >&2; exit 2; }
    [ "$(id -u)" = 0 ] || { echo "Run sudo ./setup.sh deps" >&2; exit 2; }
    set --
    [ -x /usr/bin/python3 ] || set -- "$@" python3
    if [ ! -s /etc/ssl/certs/ca-certificates.crt ] && [ ! -s /etc/pki/tls/certs/ca-bundle.crt ]; then
        set -- "$@" ca-certificates
    fi
    if command -v apt-get >/dev/null; then
        command -v useradd >/dev/null || set -- "$@" passwd
        command -v nologin >/dev/null || set -- "$@" util-linux
        [ "$#" -gt 0 ] || { echo "Prerequisites already installed."; exit 0; }
        apt-get update
        exec apt-get install -y --no-upgrade --no-remove --no-install-recommends "$@"
    elif command -v dnf >/dev/null; then
        command -v useradd >/dev/null || set -- "$@" shadow-utils
        command -v nologin >/dev/null || set -- "$@" util-linux
        [ "$#" -gt 0 ] || { echo "Prerequisites already installed."; exit 0; }
        exec dnf install -y "$@"
    elif command -v apk >/dev/null; then
        [ "$#" -gt 0 ] || { echo "Prerequisites already installed."; exit 0; }
        exec apk add "$@"
    else
        echo "Install Python 3.9+ and CA certificates using your distro's package manager." >&2
        exit 1
    fi
fi
if [ ! -x /usr/bin/python3 ]; then
    echo "Missing /usr/bin/python3. Run sudo ./setup.sh deps on Debian, Ubuntu, Fedora or Alpine." >&2
    exit 1
fi
if [ "$here" = /opt/dots-headless-computer ]; then
    exec /usr/bin/python3 -ISB "$here/install.py" "$@"
fi
exec /usr/bin/python3 -ISB "$here/scripts/install.py" "$@"

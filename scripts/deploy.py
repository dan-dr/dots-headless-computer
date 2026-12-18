#!/usr/bin/env python3
"""Prepare a fresh systemd host over trusted SSH and launch a separate owner handoff."""

import argparse
import hashlib
import io
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client

FILES = (
    "setup.sh",
    "scripts/connector.py",
    "scripts/discovery.py",
    "scripts/enroll.py",
    "scripts/install.py",
    "scripts/proof.py",
    "scripts/release.py",
    "scripts/service.py",
    "scripts/smoke.py",
    "scripts/ubuntu_sandbox.py",
    "systemd/dots-headless-computer.service.example",
)
BASE = "/opt/dots-headless-computer"

PREFLIGHT = """
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
test "$(uname -s)" = Linux && test -d /run/systemd/system &&
    command -v systemd-analyze >/dev/null && command -v systemctl >/dev/null ||
    { echo "Use a Linux host running systemd."; exit 1; }
case "$(uname -m)" in x86_64|aarch64) ;; *) echo "Unsupported CPU."; exit 1 ;; esac
command -v tar >/dev/null && command -v sha256sum >/dev/null ||
    { echo "The target needs tar and sha256sum."; exit 1; }
echo "Linux $(uname -m) with systemd."
if test -e /opt/dots-headless-computer || test -L /opt/dots-headless-computer; then
    echo "Existing installation. Checking it without preparing again."
    exit 10
fi
echo "Fresh target."
"""


def files(root):
    payload = {}
    for name in FILES:
        path = root / name
        if not path.is_file() or path.is_symlink() or path.resolve() != path or path.stat().st_size > 256000:
            raise SystemExit("Check the installer files before deploying.")
        payload[name] = path.read_bytes()
    return payload


def archive(payload):
    """Use a fixed list. Exclude Git history, local files, links and Mac metadata."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in FILES:
            entry = tarfile.TarInfo(name)
            entry.mode = 0o700 if name == "setup.sh" else 0o600
            entry.size = len(payload[name])
            tar.addfile(entry, io.BytesIO(payload[name]))
    return stream.getvalue()


def checks(payload, *, installed):
    lines = []
    for name in FILES:
        path = f"{BASE}/{Path(name).name}" if installed else name
        if installed:
            mode = "755" if name == "setup.sh" else "644"
            lines.append(
                f'test -f {path} && test ! -L {path} && test "$(stat -c %u:%g:%a {path})" = 0:0:{mode} || exit 1'
            )
        digest = hashlib.sha256(payload[name]).hexdigest()
        lines.append(f'echo "{digest}  {path}" | sha256sum -c --status -')
    return "\n".join(lines)


def as_root(body):
    return (
        'if [ "$(id -u)" = 0 ]; then exec /bin/sh -ec '
        + shlex.quote(body)
        + ("; else exec sudo -n /bin/sh -ec " + shlex.quote(body) + "; fi")
    )


def stage(payload):
    cleanup = "\n".join(f'test ! -f "$dir/{name}" || unlink "$dir/{name}"' for name in FILES)
    return as_root(
        """PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077
dir=$(mktemp -d /run/dots-install.XXXXXXXXXX)
cleanup() {
    cd /
"""
        + cleanup
        + """
    for subdir in scripts systemd; do
        test ! -d "$dir/$subdir" || rmdir "$dir/$subdir"
    done
    rmdir "$dir"
}
trap cleanup EXIT
cd "$dir"
tar -xf - --no-same-owner --no-same-permissions
"""
        + checks(payload, installed=False)
        + """
/bin/sh ./setup.sh provision </dev/null
"""
    )


def remote(host, body, data=b""):
    return subprocess.run(client.ssh(host) + ["sh -c " + shlex.quote(body)], input=data).returncode


def checked_remote(host, command):
    status = remote(host, command)
    if status:
        raise SystemExit(status)


def verify_files(host, payload):
    print("Checking the installed files against the reviewed checkout.", flush=True)
    status = remote(
        host,
        as_root(
            f'test -d {BASE} && test ! -L {BASE} && test "$(stat -c %u:%g:%a {BASE})" = 0:0:755 || exit 1\n'
            + checks(payload, installed=True)
        ),
    )
    if status:
        raise SystemExit("Cannot verify installed files. Stop and inspect the existing installation.")


def checkpoint(host):
    stamp = subprocess.run(
        client.ssh(host) + ["sh -c " + shlex.quote(client.admin("handoff-time"))],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
    )
    value = stamp.stdout.strip()
    if stamp.returncode or not value.isdigit() or len(value) > 20 or not int(value):
        raise SystemExit("Cannot start private setup. Check SSH and the installed version.")
    return int(value)


def deploy(
    host,
    *,
    prepare_only=False,
    resume=False,
    report_only=False,
    request=False,
    request_write=False,
    compare=False,
    root=client.ROOT,
):
    payload = files(root)
    status = remote(host, PREFLIGHT)
    if status not in (0, 10):
        raise SystemExit(status)
    if status == 10:
        verify_files(host, payload)
        if request or request_write or compare:
            data = b""
            if compare:
                if sys.stdin.isatty():
                    raise SystemExit("Pipe only the three result lines to --compare.")
                data = sys.stdin.buffer.read(129)
                if not re.fullmatch(
                    rb"[A-Za-z0-9._-]{1,48}\r?\n[A-Za-z0-9_-]{1,32}\r?\n[0-9a-f]{16}\r?\n?", data
                ):
                    raise SystemExit(
                        "Supply the user, architecture and 16-digit hex result on separate lines."
                    )
            action = "compare" if compare else "request-write" if request_write else "request"
            status = remote(host, client.admin(action), data)
            if status:
                raise SystemExit(status)
            return
        if report_only:
            checked_remote(host, client.admin("report"))
            print(client.WORKSPACE_HINT)
            return
        if not resume:
            checked_remote(host, client.admin("status"))
            print("No changes. Use --report for access or --resume to finish a known preparation.")
            return
    else:
        if resume or report_only or request or request_write or compare:
            raise SystemExit("No installation found. No changes.")
        print("Preparing the two service users and verified Linux package. No login yet.", flush=True)
        status = remote(host, stage(payload), archive(payload))
        if status not in (0, 3):
            raise SystemExit(status)
        verify_files(host, payload)
        if status == 3:
            print("Restricted execution failed. The private setup can offer Ubuntu's optional profile.")
            if prepare_only:
                raise SystemExit(3)
    if prepare_only:
        print("Prepared. No owner terminal requested.")
        return
    after = checkpoint(host)
    if not client.private_window(host, False):
        raise SystemExit("Open a private terminal on your own computer and run ./connect.sh " + host)
    print("Private window requested. Waiting for the owner's sign-in and approval.", flush=True)
    checked_remote(host, client.admin("wait", after=after))
    print(client.WORKSPACE_HINT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="Existing, verified SSH alias or user@hostname")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare-only", action="store_true", help="Stop before the private login")
    group.add_argument(
        "--resume", action="store_true", help="Open the private terminal on a matching installation"
    )
    group.add_argument(
        "--report", dest="report_only", action="store_true", help="Verify existing task permission only"
    )
    group.add_argument(
        "--request", action="store_true", help="Create a fresh task check and print only its request"
    )
    group.add_argument(
        "--request-write", action="store_true", help="Also request one new workspace file if authorized"
    )
    group.add_argument(
        "--compare", action="store_true", help="Compare three result lines from stdin on the target"
    )
    os.umask(0o077)
    deploy(**vars(parser.parse_args()))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyboardInterrupt):
        raise SystemExit("Stopped. Inspect the target before continuing.") from None

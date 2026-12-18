#!/usr/bin/env python3
"""Open a private owner terminal and the fixed official device sign-in page on this client."""

import argparse
import errno
import os
from pathlib import Path
import pty
import re
import resource
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DEVICE = "https://auth.openai.com/codex/device"
HOST = re.compile(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,252}")
SETUP = "/opt/dots-headless-computer/setup.sh"
SYSTEM_PATH = "/usr/bin:/bin:/usr/local/bin"
WORKSPACE_HINT = (
    "Default project folder: /var/lib/dots-run/workspace. The service hides /home. Tasks may be read-only."
)
SILENT = dict(
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    start_new_session=True,
    close_fds=True,
)


def graphical_client():
    if os.getuid() == 0 or any(os.getenv(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return False
    return sys.platform == "darwin" or bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def valid_target(host):
    if not host or len(host) > 320 or not HOST.fullmatch(host):
        raise SystemExit("Use an existing SSH alias or user@hostname.")
    return host


def open_device():
    """Never pass a remote URL, a login code or any terminal text to the OS."""
    if not graphical_client():
        return False
    opener = "/usr/bin/open" if sys.platform == "darwin" else shutil.which("xdg-open", path=SYSTEM_PATH)
    if opener:
        try:
            subprocess.Popen([opener, DEVICE], **SILENT)
            return True
        except OSError:
            pass
    return False


class SignIn:
    """Match only the pinned CLI's exact device URL line, including split ANSI output."""

    def __init__(self):
        self.opened = False
        self.pending = b""
        self.ignore = False

    def observe(self, chunk):
        if self.opened:
            return
        for line in chunk.splitlines(keepends=True):
            if not self.ignore:
                if len(line) + len(self.pending) <= 160:
                    self.pending += line
                else:
                    self.ignore = True
            if line.endswith((b"\r", b"\n")):
                plain = re.sub(rb"\x1b\[[0-9;]*m", b"", self.pending).strip(b" \r\n\t")
                self.pending = b""
                if not self.ignore and plain == DEVICE.encode():
                    self.opened = True
                    open_device()
                    return
                self.ignore = False


def ssh(host, *, tty=False):
    valid_target(host)
    return [
        "/usr/bin/ssh",
        "-tt" if tty else "-T",
        "-a",
        "-x",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPath=none",
        "-o",
        "ConnectTimeout=15",
        *([] if tty else ["-o", "BatchMode=yes"]),
        "--",
        host,
    ]


def admin(action, *, tty=False, after=None):
    if action not in (
        "setup",
        "setup-link",
        "report",
        "handoff-time",
        "wait",
        "status",
        "request",
        "request-write",
        "compare",
    ):
        raise ValueError("Unsupported action")
    command = SETUP + " " + action
    if action == "wait":
        if type(after) is not int or after <= 0:
            raise ValueError("Invalid handoff time")
        command += " --after " + str(after)
    sudo = "sudo " if tty else "sudo -n "
    return 'if [ "$(id -u)" = 0 ]; then exec ' + command + "; else exec " + sudo + command + "; fi"


def session_command(host, use_link):
    action = "setup-link" if use_link else "setup"
    if not host:
        if sys.platform != "linux":
            raise SystemExit("Supply the prepared Linux host's SSH alias.")
        return (["sudo"] if os.getuid() else []) + [str(ROOT / "setup.sh"), action]
    return ssh(host, tty=True) + ["sh -c " + shlex.quote(admin(action, tty=True))]


def private_window(host, use_link):
    """Launch the handoff on the owner's desktop, without capturing any terminal output."""
    if not graphical_client():
        return False
    command = [str(ROOT / "connect.sh")]
    if use_link:
        command.append("--link")
    if host:
        command.append(valid_target(host))
    try:
        if sys.platform == "darwin":
            # Terminal.app accepts a file. The temporary file contains only a path and SSH alias.
            folder = Path(tempfile.mkdtemp(prefix="dots-"))
            script = folder / "Connect Linux.command"
            script.write_text(
                "#!/bin/sh\nset -eu\n"
                + "unlink "
                + shlex.quote(str(script))
                + "\nrmdir "
                + shlex.quote(str(folder))
                + "\nexec "
                + shlex.join(command)
                + "\n"
            )
            script.chmod(0o700)
            result = subprocess.run(["/usr/bin/open", "-a", "Terminal", str(script)], **SILENT)
            return result.returncode == 0
        for name, flag in (
            ("gnome-terminal", "--"),
            ("x-terminal-emulator", "-e"),
            ("konsole", "-e"),
            ("xterm", "-e"),
        ):
            program = shutil.which(name, path=SYSTEM_PATH)
            if program:
                subprocess.Popen([program, flag, *command], **SILENT)
                return True
    except OSError:
        pass
    return False


def relay_output(fd, watch):
    raw = os.read(fd, 4096)
    if not raw:
        # Older macOS Python keeps polling stdin on a zero-length PTY read.
        # Linux returns EIO here. Normalize the two so pty.spawn restores the terminal.
        raise OSError(errno.EIO, "Terminal closed")
    watch.observe(raw)
    return raw


def private_session(command):
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise SystemExit("Use an unrecorded private terminal on the owner's computer.")
    print("Sign in to save a renewable login on Linux, register it and enable startup.")
    print("If the page does not open, use the official link below. Keep the code private.", flush=True)
    watch = SignIn()

    return os.waitstatus_to_exitcode(pty.spawn(command, master_read=lambda fd: relay_output(fd, watch)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--open-terminal", action="store_true", help="Ask the local desktop for a new private terminal"
    )
    parser.add_argument(
        "--link", action="store_true", help="Ask privately for an exact chat link instead of discovery"
    )
    parser.add_argument("host", nargs="?", help="Prepared Linux SSH alias. Omit on the Linux server itself.")
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    command = session_command(args.host, args.link)
    if args.open_terminal:
        if not private_window(args.host, args.link):
            raise SystemExit(
                "No desktop terminal opened. Run ./connect.sh with the same host in your private terminal."
            )
        print("Requested a private window. Use setup.sh report on Linux after approval.")
        return 0
    # The remote installer knows its working directory, including on earlier releases.
    return private_session(command)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyboardInterrupt):
        raise SystemExit("Stopped. Check the target before resuming setup.") from None

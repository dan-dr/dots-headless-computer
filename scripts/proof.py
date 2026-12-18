"""A disposable task to check the selected computer without giving the answer to the dot."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release
from connector import require, write_private_json
from service import PYTHON, WORKER, WORKSPACE, enter_workspace, run_as


def proof_request(path, name, reply_path=None):
    # Avoid interpolating free-form account data into copyable instructions.
    simple = isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}", name)
    target = f'"{name}"' if simple else "<computer>"
    hint = "" if simple else " Replace <computer> with the computer name."
    print("\nSend only the next line to the intended dot." + hint)
    instruction = "Do not write files."
    if reply_path:
        instruction = (
            f"If this task allows writes, create {reply_path} exclusively with the value you read "
            "on one line. If blocked or the file exists, skip the write. Do not change permissions "
            "or write anywhere else."
        )
    print(
        f"Use only the computer {target}. Run id -un, uname -m and cat {path}. "
        f"{instruction} Return just the three output lines."
    )


def target(runtime):
    require(
        runtime.is_dir()
        and not runtime.is_symlink()
        and runtime.stat().st_uid == 0
        and not runtime.stat().st_mode & 0o022,
        "Unexpected service runtime",
    )
    path = runtime / "verification.txt"
    require(
        not path.is_symlink() and (not path.exists() or (path.is_file() and path.stat().st_uid == 0)),
        "Unexpected verification file",
    )
    return path


def generate(runtime, name=None, *, reveal, write=False):
    path = target(runtime)
    value = secrets.token_hex(8)
    body = (value + "\n").encode()
    reply_path = None
    if write:
        reply_path = WORKSPACE / ("reply-" + secrets.token_hex(8) + ".txt")
        require(check_reply(reply_path), "Cannot confirm an empty reply path. Check the worker workspace.")
        write_private_json(
            runtime / "write-check.json",
            {
                "check": hashlib.sha256(body).hexdigest(),
                "reply": reply_path.name,
            },
        )
    with tempfile.NamedTemporaryFile(dir=runtime, delete=False) as stage:
        stage.write(body)
        stage.flush()
        os.fchmod(stage.fileno(), 0o444)
    os.replace(stage.name, path)
    proof_request(path, name, reply_path)
    if reveal:
        print(f"\nCompare privately. Expect {WORKER}, {release.machine()} and {value}.")
        print("A matching reply confirms command access. The check value expires on service restart.")


def reply_for(runtime, expected):
    marker = runtime / "write-check.json"
    if not os.path.lexists(marker):
        return None
    info = marker.lstat()
    require(
        stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o077 and info.st_size < 200,
        "Unexpected write check. Request a fresh task.",
    )
    record = json.loads(marker.read_text())
    if record["check"] != hashlib.sha256(expected).hexdigest():
        return None
    name = record["reply"]
    require(re.fullmatch(r"reply-[0-9a-f]{16}\.txt", name), "Unexpected reply name")
    return WORKSPACE / name


def matches_reply(path, expected):
    """Run only as the unprivileged worker. Never print data from that account."""
    info = path.lstat()
    if not (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and info.st_size in (16, 17)
    ):
        return False
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    try:
        current = os.fstat(fd)
        if not os.path.samestat(info, current) or current.st_nlink != 1 or current.st_uid != os.getuid():
            return False
        data = os.read(fd, 18)
        return data in (expected, expected[:-1])
    finally:
        os.close(fd)


def check_reply(path, expected=None):
    """Check absence or exact contents in the worker's own directory, never as root."""
    require(path.parent == WORKSPACE, "Invalid workspace path")
    result = subprocess.run(
        PYTHON + [str(Path(__file__).resolve()), "absent" if expected is None else "compare", path.name],
        **run_as(WORKER),
        input=b"" if expected is None else expected,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )
    return result.returncode == 0


def compare(runtime, lines):
    path = target(runtime)
    require(
        path.is_file() and path.stat().st_size == 17 and stat.S_IMODE(path.stat().st_mode) == 0o444,
        "No current verification. Request a fresh task.",
    )
    expected = path.read_bytes()
    require(re.fullmatch(rb"[0-9a-f]{16}\n", expected), "Unexpected verification file")
    reply = lines.splitlines()
    require(len(lines) <= 128 and len(reply) == 3, "Supply the three result lines only.")
    ok_command = reply[:2] == [WORKER.encode(), release.machine().encode()]
    ok_read = hmac.compare_digest(reply[2], expected.strip())
    print("Command output " + ("matches." if ok_command else "differs."))
    print("File value " + ("matches." if ok_read else "differs."))
    reply_path = reply_for(runtime, expected)
    if reply_path is None:
        print("Write access untested.")
    else:
        verified = check_reply(reply_path, expected)
        print("Worker reply file matches." if verified else "Write unverified. No matching worker file.")
        require(verified, "Write unverified. Leave task restrictions in place.")
    require(ok_command and ok_read, "Reply mismatch. Check the computer and task.")


if __name__ == "__main__":
    if os.getuid() == 0 or len(sys.argv) != 3 or sys.stdin.isatty():
        raise SystemExit(2)
    try:
        action, name = sys.argv[1:]
        if not re.fullmatch(r"reply-[0-9a-f]{16}\.txt", name):
            raise SystemExit(2)
        enter_workspace()
        path = Path(name)
        if action == "absent":
            try:
                path.lstat()
            except FileNotFoundError:
                raise SystemExit(0) from None
            raise SystemExit(1)
        expected = sys.stdin.buffer.read(18)
        if action != "compare" or not re.fullmatch(rb"[0-9a-f]{16}\n", expected):
            raise SystemExit(2)
        raise SystemExit(0 if matches_reply(path, expected) else 1)
    except (OSError, RuntimeError):
        raise SystemExit(1) from None

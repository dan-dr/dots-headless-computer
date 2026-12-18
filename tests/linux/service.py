#!/usr/bin/env python3
"""Systemd-only offline fixture. This file is never installed by setup.sh."""

import base64
import json
import os
from pathlib import Path
import pwd
import resource
import secrets
import subprocess
import sys
import tempfile

sys.path.insert(0, "/opt/dots-headless-computer")
import connector
import service
import smoke

ROOT = Path(__file__).resolve().parent
TEST = ROOT / "login"
TOKEN = (
    "fixture."
    + base64.urlsafe_b64encode(
        json.dumps(
            {
                "exp": 4102444800,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "test-workspace",
                    "chatgpt_user_id": "test-user",
                },
            }
        ).encode()
    )
    .decode()
    .rstrip("=")
    + ".test"
)


def fixture_login():
    os.umask(0o077)
    assert os.getuid() == pwd.getpwnam(service.AUTH).pw_uid
    config = {
        "home": str(TEST),
        "runtime": str(service.RUNTIME / "auth"),
        "binary": str(service.BINARY),
        "binary_sha256": connector.checksum(service.BINARY),
        "owner_hash": connector.owner_hash(TOKEN),
        "environment_id": "offline-test",
    }
    (TEST / ".codex").mkdir()
    connector.record_once(
        TEST / ".codex/auth.json",
        {
            "auth_mode": "chatgpt",
            "tokens": {"access_token": TOKEN, "refresh_token": "fixture-only", "id_token": "fixture-only"},
        },
    )
    print(json.dumps(config))


def check_worker_home(env):
    """Test the service's filesystem view before any additional per-task restrictions."""
    project = service.home(service.WORKER)
    assert project == Path("/var/lib/dots-run") == Path(env["HOME"])
    assert Path.cwd() == service.WORKSPACE == project / "workspace"
    assert Path(env["CODEX_HOME"]) == service.RUNTIME / "worker/.codex"
    assert Path(env["XDG_RUNTIME_DIR"]) == service.RUNTIME / "worker"
    assert not (service.WORKSPACE / ".codex").exists()
    assert not os.access("/home", os.X_OK)
    with tempfile.TemporaryFile(dir=project) as scratch:
        scratch.write(b"worker")
        scratch.seek(0)
        assert scratch.read() == b"worker"
        assert os.fstat(scratch.fileno()).st_uid == os.getuid()


FILE_TASK = """
import errno, os, sys
from pathlib import Path
path = Path(sys.argv[1])
allowed = sys.argv[2] == "project"
assert path.parent == Path(".") and Path.cwd() == Path("/var/lib/dots-run/workspace")
assert not os.access("/home", os.X_OK)
assert os.access("/var/lib/dots-run", os.X_OK)
assert not os.access("/var/lib/dots-run", os.W_OK)
assert os.access(path.parent, os.W_OK) == allowed
try:
    with path.open("xb") as handle:
        handle.write(b"native task")
except OSError as error:
    assert not allowed and error.errno in (errno.EROFS, errno.EACCES, errno.EPERM)
else:
    assert allowed
"""


def run_file_task(config, env, path, *, writable):
    """Run a relative-path command using the native executor's advertised directory."""
    cwd = service.WORKSPACE.as_uri()
    sandbox = smoke.readonly_sandbox(cwd)
    if writable:
        entry = {"path": {"type": "path", "path": path.parent.as_uri()}, "access": "write"}
        sandbox["permissions"]["file_system"]["entries"].append(entry)
    args = ["exec-server", "--concurrent-requests", "1", "--listen", "stdio"]
    with smoke.local_rpc(config, args, env=env) as (request, send):
        response = request(1, "initialize", {"clientName": "dots-worker-check"})
        advertised = response["environmentInfo"]["cwd"]
        assert advertised.rstrip("/") == cwd
        send({"method": "initialized", "params": {}})
        mode = "project" if writable else "read-only"
        started = request(
            2,
            "process/start",
            dict(
                processId="directories",
                argv=[*service.PYTHON, "-c", FILE_TASK, path.name, mode],
                cwd=advertised,
                env={"PATH": "/usr/bin:/bin"},
                tty=False,
                pipeStdin=False,
                sandbox=sandbox,
            ),
        )
        assert started.get("sandboxType") == "linuxSeccomp"
        after = None
        for number in range(3, 18):
            event = request(
                number,
                "process/read",
                dict(processId="directories", afterSeq=after, maxBytes=1024, waitMs=1000),
            )
            after = event["nextSeq"] - 1
            if event["exited"]:
                assert event.get("exitCode") == 0 and not event.get("sandboxDenied")
                return
        raise AssertionError("Native file test timed out")


def check_task_permissions(config, env):
    path = service.WORKSPACE / ("native-" + secrets.token_hex(8))
    run_file_task(config, env, path, writable=False)
    assert not os.path.lexists(path)
    run_file_task(config, env, path, writable=True)
    assert path.is_file() and not path.is_symlink()
    assert path.stat().st_uid == os.getuid() and path.read_bytes() == b"native task"
    assert not (service.WORKSPACE / ".codex").exists()
    (service.RUNTIME / "worker/created").write_text(path.name)


def offline_executor(binary, args, env):
    assert os.getuid() == pwd.getpwnam(service.WORKER).pw_uid
    assert binary == service.BINARY and args[-2:] == ["--chatgpt-token-stdin", "--exit-on-stdin-close"]
    assert "--remote" in args and "--listen" not in args and "offline-test" in args
    assert TOKEN not in str(args) + str(env)
    assert os.environ.get("OPENAI_API_KEY") is None
    assert not os.access(TEST / ".codex/auth.json", os.R_OK)
    assert not os.access(service.home(service.AUTH), os.X_OK)
    assert not os.access(service.RUNTIME / "auth", os.X_OK)
    assert not os.access(service.CONFIG, os.R_OK)
    check_worker_home(env)
    assert "NoNewPrivs:\t1" in Path("/proc/self/status").read_text()
    assert "CapEff:\t0000000000000000" in Path("/proc/self/status").read_text()
    assert sys.stdin.buffer.readline() == TOKEN.encode() + b"\n"
    command = subprocess.run([binary, "--version"], env=env, check=True, capture_output=True)
    assert b"codex-cli" in command.stdout
    runtime = env["XDG_RUNTIME_DIR"]
    config = {"binary": str(binary), "home": runtime, "runtime": runtime}
    result = smoke.exec_probe(config, restricted=True)
    check_task_permissions(dict(config, home=os.getcwd()), env)
    (service.RUNTIME / "worker/sandbox").write_text(result)
    path = service.RUNTIME / "worker/received"
    path.write_text(str(os.getpid()))
    assert not sys.stdin.buffer.read(1)


def launch():
    # Keep the real process tree, UIDs, hashing, unit protections and pipe.
    # Only the last execve and paths for this unit's private fixture are changed.
    service.BASE = ROOT
    service.CONFIG = ROOT / "config.json"
    service.RUNTIME = Path("/run/dots-offline-" + ROOT.name.split("-")[-1])
    actual_home = service.home
    actual_check = service.read_config

    def test_config():
        try:
            service.home = lambda user: TEST if user == service.AUTH else actual_home(user)
            return actual_check()
        finally:
            service.home = actual_home

    service.read_config = test_config
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    if len(sys.argv) == 1:
        return service.launch()
    if sys.argv[1:] == ["fixture"]:
        fixture_login()
        return 0
    assert sys.argv[1:] == ["worker", "offline-test"]
    os.execve = offline_executor
    service.worker("offline-test")
    return 0


if __name__ == "__main__":
    raise SystemExit(launch())

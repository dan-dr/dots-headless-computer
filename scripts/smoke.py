"""Run a credential-free check of the actual Codex app-server and exec-server."""

import base64
import contextlib
import json
import os
from pathlib import Path
import platform
import selectors
import subprocess
import tempfile
import time

from connector import environment, native_args, require
from release import VERSION


@contextlib.contextmanager
def local_rpc(config, args, *, env=None):
    child = subprocess.Popen(
        native_args(config) + args,
        env=environment(config) if env is None else env,
        cwd=config["home"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        buffer = b""

        def send(message):
            child.stdin.write((json.dumps(message) + "\n").encode())
            child.stdin.flush()

        def request(number, method, params):
            nonlocal buffer
            send({"id": number, "method": method, "params": params})
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    frame = json.loads(line)
                    if frame.get("id") != number:
                        continue
                    require("result" in frame, "Native RPC denied " + method)
                    return frame["result"]
                require(
                    selector.select(max(0, deadline - time.monotonic())), "Native RPC timed out on " + method
                )
                chunk = os.read(child.stdout.fileno(), 65536)
                require(chunk and len(buffer) < 1048576, "Native process exited or frame too large")
                buffer += chunk
            raise RuntimeError("Native RPC timed out")

        try:
            yield request, send
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            child.stdout.close()


def readonly_sandbox(cwd):
    """Pinned executor's read-only profile with network access restricted."""
    entry = {"path": {"type": "special", "value": {"kind": "root"}}, "access": "read"}
    return {
        "permissions": {
            "type": "managed",
            "file_system": {"type": "restricted", "entries": [entry]},
            "network": "restricted",
        },
        "cwd": cwd,
        "windowsSandboxLevel": "disabled",
    }


def uname(request, home, *, restricted):
    cwd = Path(home).as_uri()
    name = "read-only" if restricted else "check"
    params = {
        "processId": name,
        "argv": ["/usr/bin/uname", "-m"],
        "cwd": cwd,
        "env": {"PATH": "/usr/bin:/bin"},
        "tty": False,
        "pipeStdin": False,
    }
    if restricted:
        params["sandbox"] = readonly_sandbox(cwd)
    started = request(10, "process/start", params)
    if restricted:
        require(started.get("sandboxType") == "linuxSeccomp", "Unexpected sandbox selection")
    after = None
    output = b""
    errors = b""
    for index in range(11, 26):
        result = request(
            index,
            "process/read",
            {"processId": name, "afterSeq": after, "maxBytes": 1024, "waitMs": 1000},
        )
        for chunk in result["chunks"]:
            part = base64.b64decode(chunk["chunk"], validate=True)
            if chunk.get("stream") == "stdout":
                output += part
            else:
                errors += part
        # afterSeq is exclusive. nextSeq names a future chunk, even after an empty read.
        after = result["nextSeq"] - 1
        if result["exited"] and (output or errors):
            break
    if restricted and (result.get("exitCode") != 0 or result.get("sandboxDenied")):
        message = errors.lower()
        reason = "check host policy"
        if b"seccomp" in message:
            reason = "seccomp rejected"
        elif b"rtm_newaddr" in message:
            reason = "Bubblewrap could not set up loopback"
        elif b"namespace" in message:
            reason = "namespace unavailable"
        return f"WARN  Codex sandbox unavailable ({reason}). See docs/usage.md before sign-in."
    require(
        result["exited"] and result.get("exitCode") == 0 and output.strip() == platform.machine().encode(),
        "Local uname check failed",
    )
    if restricted:
        return "PASS  The executor ran uname -m with read-only files and restricted networking."
    return f"PASS  Local exec-server ran uname -m and returned {platform.machine()}."


def exec_probe(config, *, restricted):
    with local_rpc(config, ["exec-server", "--concurrent-requests", "1", "--listen", "stdio"]) as (
        request,
        send,
    ):
        request(1, "initialize", {"clientName": "dots-smoke"})
        send({"method": "initialized", "params": {}})
        try:
            return uname(request, config["home"], restricted=restricted)
        except RuntimeError as err:
            if not restricted or str(err) != "Native RPC denied process/start":
                raise
            return "WARN  The executor rejected a read-only command. See docs/usage.md before sign-in."


def smoke(binary):
    require(os.getuid() != 0, "Smoke tests require an unprivileged user")
    with tempfile.TemporaryDirectory(prefix="dots-smoke-") as home:
        Path(home, ".codex").mkdir(mode=0o700)
        config = dict(binary=str(binary), home=home, runtime=str(Path(home, "runtime")))
        env = environment(config)
        version = (
            subprocess.run(
                [binary, "--version"], env=env, cwd=home, capture_output=True, timeout=60, check=True
            )
            .stdout.decode()
            .strip()
        )
        require(version == "codex-cli " + VERSION, "Unexpected Codex version")
        help_text = subprocess.run(
            [binary, "exec-server", "--help"], cwd=home, env=env, capture_output=True, timeout=60, check=True
        ).stdout
        for flag in [b"--chatgpt-token-stdin", b"--exit-on-stdin-close", b"--remote"]:
            require(flag in help_text, "Executor lacks a required command-line option")
        print(f"PASS  {version}, remote flags present.", flush=True)
        with local_rpc(config, ["app-server", "--listen", "stdio://"]) as (request, send):
            request(
                1,
                "initialize",
                {
                    "clientInfo": {"name": "dots_check", "version": "1.0.0"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            send({"method": "initialized"})
            account = request(2, "account/read", {"refreshToken": False})
            require(account.get("account") is None, "Smoke test unexpectedly found a login")
            request(3, "configRequirements/read", {})
            status = request(4, "getAuthStatus", {"includeToken": False, "refreshToken": False})
            require(not status.get("authToken"), "Unexpected credentials in smoke test")
        print("PASS  Local app-server responded with an empty login.", flush=True)
        print(exec_probe(config, restricted=False), flush=True)
        sandbox = exec_probe(config, restricted=True)
        print(sandbox, flush=True)
        print("No login, remote connection, enrollment or dot grant tested.", flush=True)
        return sandbox.startswith("PASS  ")

#!/usr/bin/env python3
"""Exercise the owner's actual terminal prompts in a loopback-only Linux fixture."""

import errno
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[2] / "scripts"))
import device_login
import connector
import discovery
import enroll
import install
import service

LINK = "https://chatgpt.com/dots/" + device_login.DOT


def check_dialogue(home, *, inspect_link=True):
    """Replace only the host installation and cloud calls with local test doubles."""
    assert Path.cwd() == home and all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))
    state = home / "simulated-config"
    fake = device_login.ComputerAPI()
    config = dict(home=str(home), binary=str(service.BINARY), runtime=str(home / "runtime"))
    with ThreadingHTTPServer(("127.0.0.1", 0), device_login.Issuer) as server:
        server.calls = []
        server.sample = device_login.example_token()
        fake.sample = server.sample
        url = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        (home / ".codex").mkdir(mode=0o700)
        (home / ".codex/config.toml").write_text(f"chatgpt_base_url = '{url}/backend-api/'\n")
        original_run = subprocess.run

        def sign_in(args, **opts):
            assert args == connector.native_args(config) + ["login", "--device-auth"]
            return original_run(args + ["--experimental_issuer", url], timeout=45, **opts)

        def login_step(step):
            if step == "login":
                with patch.object(enroll.subprocess, "run", side_effect=sign_in):
                    return enroll.login(config)
            assert step == "connect"
            enroll.wait_connected(connector.API(config), config)
            discovery.inspect_or_grant(config, allow_change=True)

        def stage():
            record = enroll.load_record(connector.state_directory(home))
            assert record["environment_id"] == "offline-test"
            config.update(record)
            state.touch(exist_ok=True)
            return record["label"]

        try:
            with (
                patch.object(install, "STAMP", home / "prepared"),
                patch.object(install, "HANDOFF", home / "handoff"),
                patch.object(install, "CONFIG", state),
                patch.object(enroll, "CONFIG", state),
                patch.object(install, "prepare", side_effect=lambda _: (home / "prepared").touch() or True),
                patch.object(install, "as_login", side_effect=login_step),
                patch.object(install, "read_config", return_value=config),
                patch.object(install, "stage_config", side_effect=stage),
                patch.object(install, "start") as start,
                patch.object(install, "systemctl", return_value=True),
                patch.object(install, "proof") as proof,
                patch.object(connector.urllib.request, "build_opener", return_value=fake),
            ):
                install.wizard(None)
                install.wizard(None)
                start.assert_called_once()
                assert re.fullmatch(r"[a-zA-Z0-9_-]+-[0-9a-f]{8}", fake.display)
                assert [call.args for call in proof.call_args_list] == [(fake.display,), (fake.display,)]
                discovery.report(config)
                if inspect_link:
                    discovery.inspect_or_grant(config, allow_change=False, private_link=True)
            assert server.calls.count("/oauth/token") == 1
            assert fake.attached and len([m for m, p in fake.actions if m == "POST"]) == 2
            print("Private handoff fixture complete.", flush=True)
        finally:
            server.shutdown()


def dialogue(home):
    # Use a fresh controlling terminal so getpass and the native login both see a TTY.
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execv(sys.executable, [sys.executable, "-ISB", str(Path(__file__).resolve()), "--child"])
    shown = b""
    answer = 0
    inputs = [
        ("Allow this dot to use this computer? [y/N] ", "y"),
        ("Full dot link from ChatGPT (hidden): ", LINK),
    ]
    deadline = time.monotonic() + 180
    cursor = 0
    try:
        while time.monotonic() < deadline:
            if not select.select([fd], [], [], 1)[0]:
                continue
            try:
                block = os.read(fd, 4096)
            except OSError as err:
                if err.errno == errno.EIO:
                    break
                raise
            if not block:
                break
            shown += block
            assert len(shown) < 262144
            if answer < len(inputs):
                prompt, value = inputs[answer]
                pos = shown.find(prompt.encode(), cursor)
                if pos != -1:
                    cursor = pos + len(prompt)
                    os.write(fd, value.encode() + b"\n")
                    answer += 1
        else:
            raise TimeoutError("Timed out during private terminal step " + str(answer + 1))
        _, status = os.waitpid(pid, 0)
        pid = None
        assert answer == len(inputs) and status == 0, f"Private terminal stopped after {answer} inputs"
        assert b"Private handoff fixture complete." in shown and b"Already attached." in shown
        assert b"SAMPLE" in shown and b"Attachment verified." in shown
        assert device_login.DOT.encode() not in shown and b"test-only" not in shown
        assert not re.search(rb"e30\.[a-zA-Z0-9_-]+\.dGVzdA", shown)
        assert shown.count(b"Allow this dot") == 1 and b"Verified the same dot" in shown
        assert shown.index(b"Verified the same dot") < shown.index(b"Full dot link")
        print("PASS  One consent, no repeat consent, verified report and separate hidden-link inspection.")
    finally:
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.close(fd)


if __name__ == "__main__":
    if not __debug__ or os.getuid() == 0 or {n for _, n in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Use the disposable transport test namespace.")
    os.umask(0o077)
    if sys.argv[1:] == ["--child"]:
        check_dialogue(Path.cwd())
    elif sys.argv[1:] == ["--ssh-owner"]:
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            os.chdir(tmp)
            check_dialogue(Path(tmp), inspect_link=False)
    elif len(sys.argv) == 1:
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            dialogue(Path(tmp))
    else:
        raise SystemExit(2)

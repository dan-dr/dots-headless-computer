#!/usr/bin/env python3
"""Exercise the pinned CLI's device login and app-server with an offline test issuer."""

import base64
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, "/opt/dots-headless-computer")
import connector
import discovery
import enroll
import service

WORKSPACE = "fixture-workspace"
DOT = "00000000-0000-4000-8000-000000000003~" + "2" * 32
THREAD = "00000000-0000-4000-8000-000000000004"


def example_token(extra=0):
    payload = {
        "exp": int(time.time()) + 172800 + extra,
        "sub": "offline-test-user",
        "https://api.openai.com/auth": {
            "chatgpt_account_id": WORKSPACE,
            "chatgpt_user_id": "example-user",
            "chatgpt_plan_type": "plus",
        },
    }
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return "e30." + body + ".dGVzdA"


class Issuer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/backend-api/wham/accounts/check":
            assert self.headers["ChatGPT-Account-Id"] == WORKSPACE
            return self.send(
                {
                    "accounts": [
                        {
                            "id": WORKSPACE,
                            "name": "Offline testing",
                            "workspace_backend_origin": "https://chatgpt.com",
                            "account_routing_override": "NO_CONSTRAINT",
                        }
                    ]
                }
            )
        if path == "/backend-api/wham/config/bundle":
            return self.send({})
        self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append(self.path)
        if self.path == "/api/accounts/deviceauth/usercode":
            return self.send(dict(device_auth_id="local", user_code="SAMPLE", interval="0"))
        if self.path == "/api/accounts/deviceauth/token":
            assert json.loads(body)["user_code"] == "SAMPLE"
            return self.send(
                dict(authorization_code="synthetic", code_challenge="example", code_verifier="local")
            )
        if self.path == "/oauth/token":
            return self.send(
                dict(access_token=self.server.sample, id_token=self.server.sample, refresh_token="test-only")
            )
        if self.path == "/fixture/refresh":
            claim = json.loads(body)
            assert claim["grant_type"] == "refresh_token" and claim["refresh_token"] == "test-only"
            self.server.sample = example_token(3600)
            return self.send(
                dict(
                    access_token=self.server.sample, id_token=self.server.sample, refresh_token="test-renewed"
                )
            )
        self.send_error(404)


class ComputerAPI:
    """Provide static enrollment and grant responses without any external request."""

    def __init__(self):
        self.attached = False
        self.actions = []
        self.display = None

    def open(self, request, timeout):
        assert request.get_header("Authorization") == "Bearer " + self.sample
        assert request.get_header("Chatgpt-account-id") == WORKSPACE
        path = request.selector
        method = request.get_method()
        profile = dict(
            id=DOT,
            status="active",
            display_name="Example",
            active_root_thread_id=THREAD,
            is_primary=True,
            is_managed_dot=False,
            created_by_me=True,
        )
        self.actions.append((method, path))
        if path == "/backend-api/flora/cca/executor":
            assert method == "POST"
            self.display = connector.label(json.loads(request.data)["displayName"])
            result = {"executor_id": "offline-test"}
        elif path == "/backend-api" + discovery.PRIMARY:
            assert method == "GET"
            result = dict(selection={"available": True, "aeon_id": DOT}, profile=profile)
        elif path == "/backend-api" + discovery.LIST:
            assert method == "GET"
            result = dict(items=[profile], cursor=None)
        elif path == "/backend-api/tbo/" + DOT:
            assert method == "GET"
            result = profile
        elif path == f"/backend-api/tbo/{DOT}/computers?expected_thread_id={THREAD}":
            assert method == "GET"
            row = dict(
                environment_id="offline-test",
                kind="user",
                status="connected",
                can_connect=not self.attached,
                is_attached=self.attached,
                can_use_for_tasks=self.attached,
            )
            result = dict(
                thread_id=THREAD,
                local_computer_access_disabled_by_admin=False,
                computers=[row, dict(environment_id="other", is_attached=True)],
            )
        elif path == f"/backend-api/tbo/{DOT}/computers/offline-test/connect?expected_thread_id={THREAD}":
            assert method == "POST" and request.data is None and not self.attached
            self.attached = True
            result = {}
        elif path == "/api/cloud/environment/offline-test/status":
            assert method == "GET"
            result = {"status": "connected"}
        else:
            raise AssertionError("Unexpected API request")
        response = io.BytesIO(json.dumps(result).encode())
        response.status = 200
        response.headers = {}
        return response


def verify(home, server):
    server.calls = []
    server.sample = example_token()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    codex = home / ".codex"
    codex.mkdir(mode=0o700)
    (codex / "config.toml").write_text(f"chatgpt_base_url = '{url}/backend-api/'\n")
    config = {"home": str(home), "binary": str(service.BINARY), "runtime": str(home / "runtime")}
    args = connector.native_args(config) + ["login", "--device-auth", "--experimental_issuer", url]
    result = subprocess.run(
        args, cwd=home, capture_output=True, env=connector.environment(config), timeout=45
    )
    if result.returncode or b"SAMPLE" not in result.stdout + result.stderr:
        raise RuntimeError("Device login against the local test issuer failed.")
    assert server.calls[:3] == [
        "/api/accounts/deviceauth/usercode",
        "/api/accounts/deviceauth/token",
        "/oauth/token",
    ]
    assert connector.check_credentials(config)["access_token"] == server.sample
    print("PASS  Real device-login CLI wrote a private renewable test login using a loopback issuer.")
    os.chdir(home)
    api = connector.API(config)
    assert api.owner == connector.owner_hash(server.sample)
    assert api.plan == "plus" and api.origin == "https://chatgpt.com/backend-api"
    print("PASS  Real app-server returned the selected workspace, plan and same synthetic login.")
    fake = ComputerAPI()
    fake.sample = server.sample
    api.opener = fake
    registration = enroll.enroll(config, api, "Test VM")
    assert fake.display == "Test VM"
    config.update(registration)
    assert connector.registry_status(api, config) == "connected"
    output = io.StringIO()
    with (
        contextlib.redirect_stdout(output),
        patch.object(connector, "API", return_value=api),
        patch.object(connector, "read_target", side_effect=AssertionError),
        patch("builtins.input", return_value="y") as consent,
    ):
        discovery.inspect_or_grant(config, allow_change=True)
        discovery.inspect_or_grant(config, allow_change=False)
        discovery.inspect_or_grant(config, allow_change=True)
        discovery.report(config)
        consent.assert_called_once()
    assert fake.attached and len([m for m, p in fake.actions if m == "POST"]) == 2
    assert "Already attached" in output.getvalue() and server.sample not in output.getvalue()
    print("PASS  Simulated enrollment, registry, permission and repeated inspection sent one grant only.")
    original = connector.credential_state(config)
    test_env = dict(connector.environment(config), CODEX_REFRESH_TOKEN_URL_OVERRIDE=url + "/fixture/refresh")
    with patch.object(connector, "environment", return_value=test_env):
        after = connector.refresh_credentials(config)
    assert original != after and after[1] > original[1]
    assert server.calls.count("/fixture/refresh") == 1
    assert connector.check_credentials(config)["refresh_token"] == "test-renewed"
    assert connector.API(config).owner == api.owner
    print("PASS  Native refresh saved a rotated test login. A fresh app-server confirmed the same owner.")


if __name__ == "__main__":
    if not __debug__ or os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Use a regular account in the loopback test namespace.")
    os.umask(0o077)
    cwd = Path.cwd()
    with (
        tempfile.TemporaryDirectory(dir=Path.home()) as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Issuer) as server,
    ):
        try:
            verify(Path(tmp), server)
        finally:
            os.chdir(cwd)
            server.shutdown()

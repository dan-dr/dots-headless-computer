#!/usr/bin/env python3
"""Exercise the actual remote Codex process against an isolated loopback test registry."""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, "/opt/dots-headless-computer")
import service


def synthetic_login():
    claims = {
        "exp": int(time.time()) + 3600 * 48,
        "sub": "offline-test-user",
        "https://api.openai.com/auth": {
            "chatgpt_account_id": "example-workspace",
            "chatgpt_user_id": "example-user",
            "chatgpt_plan_type": "plus",
        },
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "e30." + payload + ".dGVzdA"


class Registry(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/api/cloud/environment/offline-test/register":
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", 0))
        assert 0 < length < 8192
        record = json.loads(self.rfile.read(length))
        assert record["executor_public_key"] and record["security_profile"]
        assert self.headers["Authorization"] == "Bearer " + self.server.token
        assert self.headers["ChatGPT-Account-Id"] == "example-workspace"
        print("PASS  Real native client registered a public key using the synthetic pipe login.", flush=True)
        response = {
            "url": self.server.url.replace("https:", "wss:") + "/ws",
            "environment_id": "offline-test",
            "executor_registration_id": "fixture",
            "security_profile": record["security_profile"],
        }
        body = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/ws":
            return self.send_error(404)
        assert self.headers["Upgrade"].lower() == "websocket"
        assert not self.headers.get("Authorization")
        challenge = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept = base64.b64encode(hashlib.sha1(challenge.encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        if not self.server.first.is_set():
            self.server.first.set()
            return
        self.server.reconnected.set()
        if self.server.heartbeat:
            self.connection.settimeout(45)
            first = self.rfile.read(2)
            assert len(first) == 2 and first[0] == 0x89 and first[1] & 0x80
            length = first[1] & 0x7F
            assert length <= 125
            mask = self.rfile.read(4)
            data = self.rfile.read(length)
            payload = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            self.wfile.write(bytes((0x8A, length)) + payload)
            self.wfile.flush()
            self.server.ping.set()
        self.server.finished.wait(60)


def local_cert(path):
    key, cert = path / "local.key", path / "local.pem"
    ca, ca_key = path / "issuer.pem", path / "issuer.key"
    request = path / "server.csr"
    subprocess.run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-x509",
            "-sha256",
            "-days",
            "1",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca),
            "-subj",
            "/CN=Single-use test issuer",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(request),
            "-subj",
            "/CN=localhost",
        ],
        check=True,
        capture_output=True,
    )
    ext = path / "extensions"
    ext.write_text(
        "subjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n"
    )
    subprocess.run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(request),
            "-CA",
            str(ca),
            "-CAkey",
            str(ca_key),
            "-days",
            "1",
            "-sha256",
            "-out",
            str(cert),
            "-extfile",
            str(ext),
        ],
        check=True,
        capture_output=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    return ctx, ca


def probe(directory, server):
    ctx, cert = local_cert(directory)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    server.first = threading.Event()
    server.heartbeat = "--heartbeat" in sys.argv
    server.ping = threading.Event()
    server.reconnected = threading.Event()
    server.finished = threading.Event()
    server.url = f"https://127.0.0.1:{server.server_port}"
    server.token = synthetic_login()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    codex = directory / ".codex"
    codex.mkdir()
    workspace = directory / "workspace"
    workspace.mkdir(mode=0o700)
    args = [
        str(service.BINARY),
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        "log_dir=" + json.dumps(str(directory)),
        "exec-server",
        "--concurrent-requests",
        "1",
        "--remote",
        server.url + "/api",
        "--environment-id",
        "offline-test",
        "--chatgpt-token-stdin",
        "--exit-on-stdin-close",
    ]
    env = dict(
        service.CLEAN,
        HOME=str(directory),
        CODEX_HOME=str(codex),
        XDG_RUNTIME_DIR=str(directory),
        SSL_CERT_FILE=str(cert),
        CODEX_CA_CERTIFICATE=str(cert),
        RUST_LOG="off",
    )
    process = subprocess.Popen(
        args, cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )
    try:
        process.stdin.write(server.token.encode() + b"\n")
        process.stdin.flush()
        for _ in range(160):
            if server.reconnected.wait(0.25) or process.poll() is not None:
                break
        assert server.first.is_set(), "No local WSS handshake"
        assert server.reconnected.is_set(), "No reconnect"
        print("PASS  Native WebSocket reconnected after a dropped loopback connection.")
        if server.heartbeat:
            before = time.monotonic()
            assert server.ping.wait(46), "No heartbeat"
            print(
                f"PASS  Saw a native WebSocket ping after {time.monotonic() - before:.1f} seconds and returned pong."
            )
        process.stdin.close()
        assert process.wait(timeout=15) == 0
        assert not (codex / "auth.json").exists()
        assert not (workspace / ".codex").exists()
        print("PASS  Closing the login pipe stopped the executor without saving the synthetic login.")
    finally:
        server.finished.set()
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.returncode:
            print(
                process.stderr.read(1800).decode(errors="replace").replace(server.token, "[test input]"),
                file=sys.stderr,
            )
        process.stderr.close()
        server.shutdown()


if __name__ == "__main__":
    if not __debug__ or os.getuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Use an unprivileged account inside a private network namespace with only loopback.")
    os.umask(0o077)
    with (
        tempfile.TemporaryDirectory(dir=Path.home()) as temp,
        ThreadingHTTPServer(("127.0.0.1", 0), Registry) as app,
    ):
        probe(Path(temp), app)

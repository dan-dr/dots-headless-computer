#!/usr/bin/env python3
"""One local command queue for one disposable Unkernel guest."""

import argparse
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import stat
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import assets

ADDRESS = ("127.0.0.1", 47821)
HOST = "%s:%s" % ADDRESS
SOCKET = "commands.sock"
MAX_COMMAND = 8192
MAX_BODY = 128 * 1024
PAIR_SECONDS = 120
LIVE_SECONDS = 20


class Queue:
    def __init__(self):
        self.lock = threading.Condition()
        self.pending = {}
        self.tab = None
        self.last = 0
        self.job = None
        self.answer = None
        self.sent = False

    def poll(self, key, code):
        if not re.fullmatch("[0-9a-f]{48}", key) or not re.fullmatch("[0-9]{6}", code):
            raise ValueError
        with self.lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if now - v[1] < PAIR_SECONDS}
            if not self.tab:
                if code in self.pending and not hmac.compare_digest(self.pending[code][0], key):
                    return {"state": "conflict"}
                if code in self.pending or len(self.pending) < 16:
                    self.pending[code] = (key, now)
                return {"state": "waiting"}
            if not hmac.compare_digest(key, self.tab):
                return {"state": "busy"}
            self.last = now
            if self.job and not self.sent:
                self.sent = True
                return dict(self.job, state="paired")
            return {"state": "paired"}

    def complete(self, key, response):
        with self.lock:
            if (
                not self.tab
                or not hmac.compare_digest(self.tab, key)
                or not self.job
                or not self.sent
                or response.get("id") != self.job["id"]
                or self.answer
            ):
                raise ValueError
            code = response.get("exitCode")
            if type(code) is not int or not 0 <= code <= 255:
                raise ValueError
            if not all(isinstance(response.get(x), str) for x in ("stdout", "stderr")):
                raise ValueError
            self.answer = {k: response[k] for k in ("exitCode", "stdout", "stderr")}
            self.lock.notify_all()

    def control(self, args):
        with self.lock:
            now = time.monotonic()
            if args == ["status"]:
                return "Online" if self.tab and now - self.last < LIVE_SECONDS else "No active tab"
            if args == ["unpair"]:
                self.tab = None
                self.pending.clear()
                self.lock.notify_all()
                return "Disconnected"
            if len(args) == 2 and args[0] == "pair":
                entry = self.pending.get(args[1])
                if self.tab or not entry or now - entry[1] > PAIR_SECONDS or self.job:
                    raise RuntimeError("No matching live tab, or already paired")
                self.tab, self.last = entry
                self.pending.clear()
                return "Paired. The tab can now receive guest commands."
            if len(args) < 2 or args[0] != "run" or not args[1]:
                raise RuntimeError("Use tab.sh run COMMAND [ARG ...]")
            if not self.tab or now - self.last >= LIVE_SECONDS or self.job:
                raise RuntimeError("Tab offline or busy. Check it before submitting another command.")
            self.job = {"id": secrets.token_hex(16), "argv": args[1:]}
            self.sent = False
            try:
                self.lock.wait_for(lambda: self.answer is not None or not self.tab, timeout=25)
                if self.answer is None:
                    raise RuntimeError("No result. The command might have run. It will not be replayed.")
                return self.answer
            finally:
                self.job = self.answer = None


class Browser(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *_):
        pass

    def reply(self, status, data=b"", mime="text/plain", bounds=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.path == "/debian.erofs":
            self.send_header("ETag", '"' + assets.DEBIAN[2] + '"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; "
            "object-src 'none'; base-uri 'none'; form-action 'none'; "
            "script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:",
        )
        if bounds:
            self.send_header("Content-Range", bounds)
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != HOST or self.path not in self.server.files:
            return self.reply(404)
        mime, data = self.server.files[self.path]
        if "Range" not in self.headers:
            return self.reply(200, data, mime)
        match = re.fullmatch(r"bytes=(\d{1,10})-(\d{0,10})", self.headers["Range"])
        if not match:
            return self.reply(416)
        start = int(match[1])
        stop = min(len(data), int(match[2]) + 1) if match[2] else len(data)
        if not 0 <= start < stop:
            return self.reply(416)
        return self.reply(206, data[start:stop], mime, f"bytes {start}-{stop - 1}/{len(data)}")

    do_HEAD = do_GET

    def do_POST(self):
        if (
            self.headers.get("Host") != HOST
            or self.headers.get("Origin") != "http://" + HOST
            or self.headers.get("Content-Type") != "application/json"
            or self.path not in ("/poll", "/result")
        ):
            return self.reply(403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_BODY:
                return self.reply(413)
            data = json.loads(self.rfile.read(size))
            if self.path == "/poll":
                answer = self.server.queue.poll(data["key"], data["code"])
            else:
                self.server.queue.complete(data["key"], data)
                answer = {"ok": True}
            self.reply(200, json.dumps(answer).encode(), "application/json")
        except (ValueError, KeyError, TypeError, RecursionError):
            self.reply(400)


class Local(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            raw = self.rfile.readline(MAX_COMMAND + 1)
            args = json.loads(raw)
            if (
                len(raw) > MAX_COMMAND
                or not isinstance(args, list)
                or not all(isinstance(v, str) and "\0" not in v for v in args)
            ):
                raise ValueError
            result = self.server.queue.control(args)
            if isinstance(result, str):
                result = {"exitCode": 0, "stdout": result + "\n", "stderr": ""}
        except (RuntimeError, ValueError, RecursionError) as error:
            message = str(error) if type(error) is RuntimeError else "Invalid command"
            result = {"exitCode": 1, "stderr": message + "\n", "stdout": ""}
        self.wfile.write(json.dumps(result).encode() + b"\n")


def owner_prompt(queue):
    while True:
        code = input("Tab number (or Enter to stop): ").strip()
        if not code:
            return
        try:
            print(queue.control(["pair", code]))
            input("Press Enter to disconnect and stop the demo.")
            queue.control(["unpair"])
            return
        except RuntimeError as error:
            print(error)


def serve(cache, interactive):
    # No subprocess or host shell. Only the private Unix socket can enqueue work.
    with open("serve.lock", "a") as lock, ThreadingHTTPServer(ADDRESS, Browser) as http:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(SOCKET):
            stale = os.lstat(SOCKET)
            if not stat.S_ISSOCK(stale.st_mode) or stale.st_uid != os.getuid():
                raise RuntimeError("Unexpected file in the socket directory")
            os.unlink(SOCKET)
        print("Checking the Unkernel SDK and Debian image (81 MiB).", flush=True)
        http.files = assets.load(cache)
        if interactive:
            mime, page = http.files["/"]
            http.files["/"] = (mime, page.replace(b"<main>", b"<main data-owner-prompt>"))
        queue = Queue()
        http.queue = queue
        with socketserver.ThreadingUnixStreamServer(SOCKET, Local) as local:
            local.queue = queue
            local.daemon_threads = True
            try:
                threading.Thread(target=local.serve_forever, daemon=True).start()
                print(f"Open http://{HOST}/ in a browser.", flush=True)
                if interactive:
                    threading.Thread(target=http.serve_forever, daemon=True).start()
                    try:
                        owner_prompt(queue)
                    finally:
                        http.shutdown()
                else:
                    print("Pair the tab from another terminal.", flush=True)
                    http.serve_forever()
            finally:
                local.shutdown()
                os.unlink(SOCKET)


def clean(text):
    # Output is untrusted. Do not pass terminal control sequences through.
    return "".join(c for c in text if c.isprintable() or c in "\n\t")


def connect():
    try:
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.settimeout(30)
            sock.connect(SOCKET)
            return sock
        except BaseException:
            sock.close()
            raise
    except PermissionError:
        raise RuntimeError(
            "The local socket is blocked for this task or user. Stop here. "
            "Keep task restrictions enabled and use the owner's terminal demo."
        ) from None
    except (FileNotFoundError, ConnectionRefusedError):
        raise RuntimeError("Start tab.sh host under this same user and pair one tab first.") from None


def main():
    global ADDRESS, HOST
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=ADDRESS[1], help="Loopback port for serve")
    parser.add_argument("action", choices=("host", "serve", "pair", "unpair", "status", "run"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port from 1024 to 65535")
    ADDRESS = ("127.0.0.1", args.port)
    HOST = "%s:%s" % ADDRESS
    if os.getuid() == 0:
        raise SystemExit("Run under a regular account. Do not use root.")
    os.umask(0o077)
    directory = Path.home() / ".dots-unkernel"
    cache = None
    hosting = args.action in ("host", "serve")
    if args.action == "host" and not sys.stdin.isatty():
        parser.error("Use a private terminal for host mode")
    if hosting and args.args:
        if len(args.args) != 2 or args.args[0] != "--cache":
            parser.error("Use serve [--cache DIRECTORY]")
        cache = Path(args.args[1]).resolve()
    if hosting:
        directory.mkdir(mode=0o700, exist_ok=True)
    if (
        not directory.is_dir()
        or directory.is_symlink()
        or directory.stat().st_uid != os.getuid()
        or directory.stat().st_mode & 0o077
    ):
        raise SystemExit("Start tab.sh serve under this user with a private ~/.dots-unkernel directory.")
    os.chdir(directory)
    if hosting:
        return serve(cache, args.action == "host")
    with connect() as sock:
        request = json.dumps([args.action, *args.args]).encode() + b"\n"
        if len(request) > MAX_COMMAND:
            raise SystemExit("Command too long")
        sock.sendall(request)
        with sock.makefile("rb") as reader:
            reply = json.loads(reader.readline(MAX_BODY * 4))
        sys.stdout.write(clean(reply["stdout"]))
        sys.stderr.write(clean(reply["stderr"]))
        raise SystemExit(reply["exitCode"])


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        pass
    except (OSError, RuntimeError) as error:
        raise SystemExit("Tab demo stopped. " + str(error)) from None

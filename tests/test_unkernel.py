"""Test the optional example without browser assets, local listeners or cloud accounts."""

import contextlib
import hashlib
from http import HTTPStatus
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples/unkernel"))
import assets
import tab

EXAMPLE = Path(tab.__file__).resolve().parent
KEY = "a" * 48
OTHER = "b" * 48
NUMBER = "123456"


class GuestQueue(unittest.TestCase):
    def setUp(self):
        self.queue = tab.Queue()

    def pair(self):
        self.assertEqual(self.queue.poll(KEY, NUMBER), {"state": "waiting"})
        self.queue.control(["pair", NUMBER])
        self.assertEqual(self.queue.control(["status"]), "Online")

    def get_command(self):
        # Wait for the worker to release the condition when its command is queued.
        ready = threading.Event()
        wait = self.queue.lock.wait_for

        def announced(*args, **kwargs):
            ready.set()
            return wait(*args, **kwargs)

        self.queue.lock.wait_for = announced
        self.result = []

        def ask():
            try:
                self.result.append(self.queue.control(["run", "cat", "/tmp/demo file"]))
            except RuntimeError as err:
                self.result.append(str(err))

        worker = threading.Thread(target=ask, daemon=True)
        worker.start()
        self.assertTrue(ready.wait(2))
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.queue.control, ["unpair"])
        return worker

    def test_requires_pairing_and_recent_heartbeat(self):
        with self.assertRaisesRegex(RuntimeError, "offline"):
            self.queue.control(["run", "uname"])
        with self.assertRaisesRegex(RuntimeError, "live tab"):
            self.queue.control(["pair", NUMBER])
        self.pair()
        self.assertEqual(self.queue.poll(OTHER, NUMBER), {"state": "busy"})
        self.queue.last -= tab.LIVE_SECONDS + 1
        self.assertEqual(self.queue.control(["status"]), "No active tab")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            self.queue.control(["run", "uname"])

    def test_bad_keys_codes_collisions_and_expiry(self):
        for key, number in [("X", NUMBER), (KEY, "0000"), ("Z" * 48, NUMBER), (KEY, "１２３４５６")]:
            with self.assertRaises(ValueError):
                self.queue.poll(key, number)
        with patch.object(tab.time, "monotonic", return_value=1):
            self.queue.poll(KEY, NUMBER)
            self.assertEqual(self.queue.poll(OTHER, NUMBER), {"state": "conflict"})
        with patch.object(tab.time, "monotonic", return_value=2 + tab.PAIR_SECONDS):
            with self.assertRaisesRegex(RuntimeError, "live"):
                self.queue.control(["pair", NUMBER])

    def test_single_delivery_and_exact_result(self):
        self.pair()
        worker = self.get_command()
        sent = self.queue.poll(KEY, NUMBER)
        self.assertEqual(sent["argv"], ["cat", "/tmp/demo file"])
        self.assertNotIn("id", self.queue.poll(KEY, NUMBER))
        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.queue.control(["run", "uname"])
        answer = dict(id=sent["id"], exitCode=17, stdout="one", stderr="failure")
        for key, body in [
            (OTHER, answer),
            (KEY, dict(answer, id="unrelated")),
            (KEY, dict(answer, exitCode=True)),
            (KEY, dict(answer, exitCode=256)),
            (KEY, dict(answer, stderr=[])),
        ]:
            with self.assertRaises(ValueError):
                self.queue.complete(key, body)
        self.queue.complete(KEY, answer)
        worker.join(timeout=2)
        self.assertEqual(self.result, [dict(exitCode=17, stdout="one", stderr="failure")])
        with self.assertRaises(ValueError):
            self.queue.complete(KEY, answer)

    def test_disconnect_after_delivery_never_replays(self):
        self.pair()
        worker = self.get_command()
        first = self.queue.poll(KEY, NUMBER)
        self.queue.control(["unpair"])
        worker.join(timeout=2)
        self.assertIn("might have run", self.result[0])
        self.pair()
        self.assertNotIn("argv", self.queue.poll(KEY, NUMBER))
        with self.assertRaises(ValueError):
            self.queue.complete(KEY, dict(id=first["id"], exitCode=0, stdout="", stderr=""))

    def test_timeout_does_not_repeat(self):
        self.pair()
        with (
            patch.object(self.queue.lock, "wait_for", return_value=False),
            self.assertRaisesRegex(RuntimeError, "replayed"),
        ):
            self.queue.control(["run", "one"])
        self.assertNotIn("id", self.queue.poll(KEY, NUMBER))

    def test_interactive_prompt_pairs_then_disconnects(self):
        self.queue.poll(KEY, NUMBER)

        def answer(prompt):
            if "Enter to disconnect" in prompt:
                self.assertEqual(self.queue.control(["status"]), "Online")
                return ""
            return NUMBER

        with patch("builtins.input", side_effect=answer), contextlib.redirect_stdout(io.StringIO()):
            tab.owner_prompt(self.queue)
        self.assertEqual(self.queue.control(["status"]), "No active tab")

    def test_sanitized_output(self):
        output = tab.clean("\033]52;c;sequence\007x\n\u202e")
        self.assertEqual(output, "]52;c;sequencex\n")


class Boundaries(unittest.TestCase):
    def test_denied_socket_stops_without_a_fallback(self):
        for error in (PermissionError, FileNotFoundError, ConnectionRefusedError):
            with self.subTest(error=error), patch.object(tab.socket, "socket") as call:
                call.return_value.connect.side_effect = error
                expected = "Keep task restrictions enabled" if error is PermissionError else "pair one tab"
                with self.assertRaisesRegex(RuntimeError, expected):
                    tab.connect()
                call.assert_called_once_with(tab.socket.AF_UNIX)
                call.return_value.close.assert_called_once()

    def handler(self, path, **headers):
        handler = tab.Browser.__new__(tab.Browser)
        handler.reply = Mock()
        handler.path = path
        body = json.dumps({"key": KEY, "code": NUMBER}).encode()
        handler.headers = {
            "Content-Type": "application/json",
            "Host": tab.HOST,
            "Origin": "http://" + tab.HOST,
            "Content-Length": str(len(body)),
            **headers,
        }
        handler.rfile = io.BytesIO(body)
        handler.server = Mock(queue=tab.Queue(), files={"/": ("text/html", b"1234")})
        return handler

    def test_http_cannot_submit_commands_or_call_other_origins(self):
        for path, header, expected in [
            ("/run", {}, 403),
            ("/pair", {}, 403),
            ("/poll", {"Origin": "https://bad.invalid"}, 403),
            ("/poll", {"Host": "bad.invalid"}, 403),
            ("/poll", {"Content-Type": "text/plain"}, 403),
            ("/poll", {"Content-Length": str(tab.MAX_BODY + 1)}, 413),
            ("/poll", {}, HTTPStatus.OK),
        ]:
            browser = self.handler(path, **header)
            browser.do_POST()
            self.assertEqual(browser.reply.call_args.args[0], expected)
            self.assertIsNone(browser.server.queue.job)

    def test_only_bundled_files_and_ranges(self):
        for path, bounds, status in [
            ("/../../etc/passwd", "", 404),
            ("/?test", "", 404),
            ("/", "bytes=1-2", 206),
            ("/", "bytes=9-10", 416),
            ("/", "bytes=1-2,3-4", 416),
            ("/", "", 200),
        ]:
            browser = self.handler(path)
            if bounds:
                browser.headers["Range"] = bounds
            browser.do_GET()
            self.assertEqual(browser.reply.call_args.args[0], status)
            if status == 206:
                self.assertEqual(browser.reply.call_args.args[1], b"23")

    def test_offline_assets_are_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "test"
            package.write_bytes(b"demo")
            good = ("https://example.invalid", 4, hashlib.sha256(b"demo").hexdigest())
            self.assertEqual(assets.asset(good, package), b"demo")
            package.write_bytes(b"fake")
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                assets.asset(good, package)

    def test_ssh_arguments_are_fixed_and_forward_only_loopback(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "ssh"
            fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            fake.chmod(0o700)
            env = {"PATH": tmp + os.pathsep + "/usr/bin:/bin"}
            script = EXAMPLE / "remote.sh"
            for value in ["-oProxyCommand=bad", "a:b", "bad;uname", "user@alias file", ""]:
                result = subprocess.run([script, value], env=env, capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
            args = subprocess.check_output([script, "me@host-1"], env=env, text=True).splitlines()
            self.assertEqual(
                args,
                [
                    "-t",
                    "-a",
                    "-x",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-L",
                    "127.0.0.1:47821:127.0.0.1:47821",
                    "--",
                    "me@host-1",
                    "sudo -H -u dots-run /opt/dots-headless-computer/unkernel/tab.sh host",
                ],
            )


if __name__ == "__main__":
    unittest.main()

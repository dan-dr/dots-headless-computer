"""Verify optional worker replies without asking a live dot to run anything."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import proof


class WriteCheck(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.runtime = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (self.runtime / "worker").mkdir()
        self.challenge = self.runtime / "verification.txt"
        stack.enter_context(patch.object(proof, "target", return_value=self.challenge))
        stack.enter_context(patch.object(proof.release, "machine", return_value="x86_64"))
        original = Path.lstat

        def metadata(path):
            info = original(path)
            if path.name == "write-check.json":
                return os.stat_result((*info[:4], 0, *info[5:]))
            return info

        stack.enter_context(patch.object(Path, "lstat", metadata))
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def start(self):
        proof.generate(self.runtime, "Debian-example", reveal=False, write=True)
        expected = self.challenge.read_bytes()
        path = proof.reply_for(self.runtime, expected)
        self.assertIn(str(path), self.output.getvalue())
        self.assertIn("exclusively", self.output.getvalue())
        self.assertNotIn(expected.strip().decode(), self.output.getvalue())
        self.assertEqual(path.parent, self.runtime / "worker")
        self.assertFalse(path.exists())
        return expected, path

    def test_request_remains_read_only_by_default_and_replaces_last_challenge(self):
        old, path = self.start()
        path.write_bytes(old)
        with contextlib.redirect_stdout(io.StringIO()) as request:
            proof.generate(self.runtime, "Debian-example", reveal=False)
        self.assertIn("Do not write files", request.getvalue())
        self.assertNotIn("reply-", request.getvalue())
        self.assertIsNone(proof.reply_for(self.runtime, self.challenge.read_bytes()))
        self.assertEqual(path.read_bytes(), old)
        with patch.object(proof, "verify_reply", side_effect=AssertionError):
            proof.compare(self.runtime, b"dots-run\nx86_64\n" + self.challenge.read_bytes())
        self.assertIn("Write access untested.", self.output.getvalue())

    def test_write_and_read_checked_independently(self):
        expected, _ = self.start()
        with (
            patch.object(proof, "verify_reply", return_value=False),
            self.assertRaisesRegex(RuntimeError, "Write unverified"),
        ):
            proof.compare(self.runtime, b"dots-run\nx86_64\n" + expected)
        self.assertIn("Command output matches.", self.output.getvalue())
        self.assertIn("File value matches.", self.output.getvalue())
        self.assertNotIn("reply file matches", self.output.getvalue())
        with (
            patch.object(proof, "verify_reply", return_value=True),
            self.assertRaisesRegex(RuntimeError, "Reply mismatch"),
        ):
            proof.compare(self.runtime, b"dots-run\nx86_64\nwrong\n")
        self.assertIn("Worker reply file matches.", self.output.getvalue())
        self.assertIn("File value differs.", self.output.getvalue())

    def test_reader_does_not_run_as_root_or_log_expected_answer(self):
        expected, path = self.start()
        with (
            patch.object(proof, "run_as", return_value=dict(user=1234)) as worker,
            patch.object(proof.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as child,
        ):
            self.assertTrue(proof.verify_reply(path, expected))
        worker.assert_called_once_with("dots-run")
        self.assertEqual(child.call_args.kwargs["user"], 1234)
        self.assertEqual(child.call_args.kwargs["input"], expected)
        self.assertNotIn(expected.strip().decode(), str(child.call_args.args))
        self.assertEqual(child.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(child.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_rejects_stale_extra_and_wrong_owner(self):
        expected, path = self.start()
        for data, valid in [
            (expected, True),
            (expected[:-1], True),
            (b"x" * 17, False),
            (expected + b"x", False),
        ]:
            path.write_bytes(data)
            self.assertEqual(proof.matches_reply(path, expected), valid)
        path.write_bytes(expected)
        with patch.object(proof.os, "getuid", return_value=path.stat().st_uid + 1):
            self.assertFalse(proof.matches_reply(path, expected))
        self.assertNotIn(expected.strip().decode(), self.output.getvalue())

    def test_refuses_link_directory_and_fifo_before_open(self):
        expected, path = self.start()
        source = self.runtime / "other"
        source.write_bytes(expected)
        path.symlink_to(source)
        fifo = path.with_suffix(".fifo")
        os.mkfifo(fifo)
        hard = path.with_suffix(".hard")
        os.link(source, hard)
        with patch.object(proof.os, "open", side_effect=AssertionError):
            for entry in (path, hard, fifo, path.parent):
                self.assertFalse(proof.matches_reply(entry, expected))

    def test_marker_cannot_point_to_an_arbitrary_path(self):
        expected, path = self.start()
        marker = self.runtime / "write-check.json"
        marker.write_text(marker.read_text().replace(path.name, "../other"))
        with self.assertRaisesRegex(RuntimeError, "reply name"):
            proof.reply_for(self.runtime, expected)

    def test_existing_reply_path_is_never_reused(self):
        name = "a" * 16
        path = self.runtime / "worker" / f"reply-{name}.txt"
        path.write_text("unchanged")
        with (
            patch.object(proof.secrets, "token_hex", return_value=name),
            self.assertRaisesRegex(RuntimeError, "already exists"),
        ):
            proof.generate(self.runtime, "Example", reveal=False, write=True)
        self.assertEqual(path.read_text(), "unchanged")
        self.assertFalse(self.challenge.exists())

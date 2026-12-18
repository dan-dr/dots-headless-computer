"""Client-side setup tests. Never open a browser, a real GUI or a network connection."""

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import client
import deploy
import install


class Browser(unittest.TestCase):
    def test_client_leaves_project_path_to_the_installed_version(self):
        for result in (0, 1):
            with (
                patch.object(sys, "argv", ["connect.sh", "my-server"]),
                patch.object(client.resource, "setrlimit"),
                patch.object(client.os, "umask"),
                patch.object(client, "private_session", return_value=result),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(client.main(), result)
            self.assertNotIn(client.WORKSPACE_HINT, output.getvalue())

    def test_empty_pty_read_ends_the_session_even_on_older_mac_python(self):
        watcher = Mock()
        with patch.object(client.os, "read", return_value=b""), self.assertRaises(OSError):
            client.relay_output(11, watcher)
        watcher.observe.assert_not_called()
        with patch.object(client.os, "read", return_value=b"data"):
            self.assertEqual(client.relay_output(11, watcher), b"data")
        watcher.observe.assert_called_once_with(b"data")

    def test_device_url_split_in_every_position_once_only(self):
        message = b"\n   \x1b[34m" + client.DEVICE.encode() + b"\x1b[0m\r\n   SAMPLE\r\n"
        for idx in range(len(message)):
            watcher = client.SignIn()
            with patch.object(client, "open_device") as open_device:
                watcher.observe(message[:idx])
                watcher.observe(message[idx:])
                watcher.observe(message)
                open_device.assert_called_once_with()
                self.assertEqual(watcher.pending, b"")

    def test_lookalikes_and_arbitrary_terminal_output_never_open(self):
        watcher = client.SignIn()
        with patch.object(client, "open_device") as open_device:
            for candidate in [
                "https://auth.openai.com.invalid/codex/device",
                "https://example.org",
                client.DEVICE + "?code=SAMPLE",
                client.DEVICE + "/",
                "prefix " + client.DEVICE,
                "X" * 200 + client.DEVICE,
                "http://auth.openai.com/codex/device",
                client.DEVICE + "#secret",
                client.DEVICE + "; echo invalid",
            ]:
                watcher.observe(candidate.encode() + b"\n")
            open_device.assert_not_called()

    def test_opener_receives_only_a_constant(self):
        with (
            patch.object(client, "graphical_client", return_value=True),
            patch.object(client.sys, "platform", "darwin"),
            patch.object(client.subprocess, "Popen") as run,
        ):
            self.assertTrue(client.open_device())
        run.assert_called_once_with(
            ["/usr/bin/open", "https://auth.openai.com/codex/device"], **client.SILENT
        )

    def test_ssh_root_and_headless_have_private_fallback(self):
        for uid, env in [(0, {"DISPLAY": "fake"}), (501, {"SSH_TTY": "tty", "DISPLAY": "fake"}), (501, {})]:
            with (
                patch.object(client.os, "getuid", return_value=uid),
                patch.object(client.sys, "platform", "linux"),
                patch.dict(os.environ, env, clear=True),
                patch.object(client.subprocess, "Popen") as run,
            ):
                self.assertFalse(client.open_device())
                self.assertFalse(client.private_window("linux-test", False))
                run.assert_not_called()

    def test_private_mac_launcher_is_quoted_and_only_contains_alias(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(client, "graphical_client", return_value=True),
            patch.object(client.sys, "platform", "darwin"),
            patch.object(client.tempfile, "mkdtemp", return_value=tmp),
            patch.object(client, "ROOT", Path(tmp) / "a'b project;$HOME"),
            patch.object(client.subprocess, "run", return_value=Mock(returncode=0)) as run,
        ):
            self.assertTrue(client.private_window("linux-test", False))
            script = Path(run.call_args.args[0][-1])
            self.assertEqual(script.stat().st_mode & 0o777, 0o700)
            self.assertEqual(
                shlex.split(script.read_text().splitlines()[-1]),
                ["exec", str(client.ROOT / "connect.sh"), "linux-test"],
            )
            self.assertNotIn("https:", script.read_text())

    def test_untrusted_ssh_target_and_options(self):
        for host in [
            "-oProxyCommand=calc",
            "host;echo",
            "@name",
            "host\nid",
            "a@b@c",
            "host/path",
            "user@-host",
            "a%p",
            "127.0.0.1:22",
            "a" * 500,
        ]:
            with self.subTest(host=host), self.assertRaises(SystemExit):
                client.session_command(host, False)
        for host in ["linux-test", "me@linux.tailnet.example", "192.0.2.10"]:
            cmd = client.session_command(host, False)
            self.assertEqual(cmd[-2], host)
            self.assertNotIn(host, cmd[-1])
            for flag in [
                "-a",
                "-x",
                "StrictHostKeyChecking=yes",
                "ControlPath=none",
                "PermitLocalCommand=no",
                "ClearAllForwardings=yes",
                "-tt",
            ]:
                self.assertIn(flag, cmd)
            self.assertIn("BatchMode=yes", client.ssh(host))
            self.assertNotIn("BatchMode=yes", cmd)
            self.assertIn("setup-link", client.session_command(host, True)[-1])

    def test_recorded_or_piped_handoff_refused(self):
        with patch.object(sys, "stdout", io.StringIO()), patch.object(client.pty, "spawn") as spawn:
            with self.assertRaisesRegex(SystemExit, "private terminal"):
                client.private_session(["unused"])
            spawn.assert_not_called()

    def test_unknown_action_and_untrusted_checkpoints_rejected(self):
        for value in [False, 0, -1, None, "5; exit"]:
            with self.assertRaises(ValueError):
                client.admin("wait", after=value)
        with self.assertRaises(ValueError):
            client.admin("prepare")


class Deployment(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.window = stack.enter_context(patch.object(client, "private_window", return_value=True))
        self.stamp = stack.enter_context(patch.object(deploy, "checkpoint", return_value=42))
        self.send = stack.enter_context(patch.object(deploy, "remote", return_value=0))

    def test_archive_has_only_the_install_inputs(self):
        payload = deploy.files(client.ROOT)
        with tarfile.open(fileobj=io.BytesIO(deploy.archive(payload))) as archive:
            self.assertEqual(set(archive.getnames()), set(deploy.FILES))
            self.assertEqual(
                {Path(n).name for n in deploy.FILES},
                {*install.SOURCES, "setup.sh", install.UNIT + ".example"},
            )
            for item in archive:
                self.assertTrue(item.isfile())
                self.assertFalse(item.mode & 0o077)
                self.assertEqual(archive.extractfile(item).read(), payload[item.name])
        for script in [
            deploy.PREFLIGHT,
            deploy.stage(payload),
            client.admin("status"),
            client.admin("wait", after=42),
        ]:
            subprocess.run(["/bin/sh", "-n", "-c", script], check=True)
            self.assertNotIn("auth.json", script)

    def test_clean_run_prepares_waits_but_no_agent_login(self):
        deploy.deploy("my-server")
        self.assertEqual(self.send.call_count, 4)
        self.window.assert_called_once_with("my-server", False)
        self.assertEqual(self.send.call_args.args[1], client.admin("wait", after=42))
        self.assertIn("setup.sh provision", self.send.call_args_list[1].args[1])
        self.assertNotIn("device-auth", self.output.getvalue())
        self.assertIn(client.WORKSPACE_HINT, self.output.getvalue())

    def test_project_path_only_after_verified_report(self):
        self.send.side_effect = [10, 0, 1, 10, 0, 0]
        with self.assertRaises(SystemExit):
            deploy.deploy("my-server", report_only=True)
        self.assertNotIn(client.WORKSPACE_HINT, self.output.getvalue())
        deploy.deploy("my-server", report_only=True)
        self.assertIn("/var/lib/dots-run/workspace", self.output.getvalue())
        self.assertIn("read-only", self.output.getvalue())
        self.window.assert_not_called()

    def test_noninteractive_preparation_never_opens_browser(self):
        deploy.deploy("my-server", prepare_only=True)
        self.window.assert_not_called()
        self.stamp.assert_not_called()

    def test_no_reinstall_or_prompt_for_existing(self):
        self.send.side_effect = [10, 0, 0]
        deploy.deploy("my-server")
        self.assertEqual(self.send.call_args.args[1], client.admin("status"))
        self.window.assert_not_called()

    def test_unknown_host_existing_mismatch_or_no_admin_stops(self):
        for responses in [[255], [10, 1], [0, 1], [0, 0, 1]]:
            self.send.side_effect = responses
            with self.assertRaises(SystemExit):
                deploy.deploy("my-server")
            self.window.assert_not_called()

    def test_report_and_resume_never_provision_missing_host(self):
        for args in [
            dict(report_only=True),
            dict(resume=True),
            dict(request=True),
            dict(request_write=True),
            dict(compare=True),
        ]:
            with self.assertRaisesRegex(SystemExit, "No installation"):
                deploy.deploy("my-server", **args)
        self.window.assert_not_called()
        self.assertEqual(self.send.call_count, 5)

    def test_write_check_requires_separate_flag_and_never_opens_owner_window(self):
        for write, action in [(False, "request"), (True, "request-write")]:
            self.send.side_effect = [10, 0, 0]
            deploy.deploy("my-server", request=not write, request_write=write)
            self.assertEqual(self.send.call_args.args, ("my-server", client.admin(action), b""))
            self.window.assert_not_called()

    def test_compare_three_lines_over_stdin_never_in_arguments(self):
        self.send.side_effect = [10, 0, 0]
        data = b"dots-run\nx86_64\n0123456789abcdef\n"
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))):
            deploy.deploy("my-server", compare=True)
        self.assertEqual(self.send.call_args.args, ("my-server", client.admin("compare"), data))
        self.assertNotIn("0123456789abcdef", self.output.getvalue())
        self.window.assert_not_called()

    def test_refuse_malformed_reply_before_transmission(self):
        self.send.side_effect = [10, 0]
        data = b"dots-run\nx86_64\n$(whoami)\n"
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))), self.assertRaises(SystemExit):
            deploy.deploy("my-server", compare=True)
        self.assertEqual(self.send.call_count, 2)
        self.window.assert_not_called()

    def test_no_window_falls_back_to_one_unlogged_owner_command(self):
        self.window.return_value = False
        with self.assertRaisesRegex(SystemExit, "./connect.sh my-server"):
            deploy.deploy("my-server")
        self.assertEqual(self.send.call_count, 3)


class Progress(unittest.TestCase):
    def test_stale_success_and_cancellation(self):
        for started, state, message in [(1, "verified", "unconfirmed"), (5, "stopped", "stopped")]:
            with (
                patch.object(install, "HANDOFF") as path,
                patch.object(install.time, "monotonic", side_effect=[0, 1, 100]),
                patch.object(install.time, "sleep"),
                patch.object(install, "systemctl") as service,
                self.assertRaisesRegex(RuntimeError, message),
            ):
                path.lstat.return_value = Mock(st_mode=0o100600, st_uid=0, st_size=40)
                path.read_text.return_value = json.dumps(dict(started=started, state=state))
                install.wait_for_owner(3, timeout=10)
            service.assert_not_called()

    def test_only_new_verified_state_and_running_service(self):
        with (
            patch.object(install, "HANDOFF") as path,
            patch.object(install, "systemctl", return_value=True) as service,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            path.lstat.return_value = Mock(st_mode=0o100600, st_uid=0, st_size=40)
            path.read_text.return_value = json.dumps(dict(started=5, state="verified"))
            install.wait_for_owner(3, timeout=2)
            self.assertEqual(service.call_count, 2)
            self.assertIn("dot attached", output.getvalue())
            service.return_value = False
            with self.assertRaisesRegex(RuntimeError, "not running"):
                install.wait_for_owner(3, timeout=2)

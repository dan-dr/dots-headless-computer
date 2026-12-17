"""Ubuntu's optional sandbox step must never silently change host policy."""

from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install
import ubuntu_sandbox as ubuntu


class Ubuntu(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(ubuntu, "DIRECTORY", self.root))
        self.target = self.root / ubuntu.PROFILE

    def test_denial_and_agent_sessions_never_run_apt(self):
        with patch.object(ubuntu, "packages") as apt:
            for stream in ("stdin", "stdout", "stderr", "owner"):
                with self.subTest(stream=stream), ExitStack() as stack:
                    for case in ("stdin", "stdout", "stderr"):
                        stack.enter_context(patch.object(ubuntu.sys, case)).isatty.return_value = (
                            stream != case
                        )
                    stack.enter_context(patch.object(ubuntu, "check_policy"))
                    stack.enter_context(patch("builtins.input", return_value="no"))
                    with self.assertRaisesRegex(RuntimeError, "canceled|private terminal"):
                        ubuntu.repair(Mock())
                    apt.assert_not_called()

    def test_ubuntu_fails_closed_when_system_is_unsuitable(self):
        with (
            patch.object(ubuntu, "applicable", return_value=False),
            patch.object(ubuntu.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "24.04"):
                ubuntu.check_policy()
            run.assert_not_called()

    def test_profile_requires_verified_bytes_and_regular_file(self):
        self.target.write_bytes(b"unexpected profile")
        with self.assertRaisesRegex(RuntimeError, "changed"):
            ubuntu.profile_bytes(self.target)
        other = self.root / "symlink"
        other.symlink_to(self.target)
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            ubuntu.profile_bytes(other)

    def simulate(self):
        self.stack.enter_context(patch.object(ubuntu, "check_policy"))
        return self.stack.enter_context(patch.object(ubuntu.subprocess, "run"))

    def test_probe_failure_rolls_back_only_the_profile_it_loaded(self):
        run = self.simulate()
        with self.assertRaisesRegex(RuntimeError, "still unavailable"):
            ubuntu.activate(b"test", lambda: False)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["-a", "-R"])
        self.assertEqual(run.call_args_list[0].args[0][-1], run.call_args_list[1].args[0][-1])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_success_installs_the_exact_file_after_probe(self):
        run = self.simulate()
        ubuntu.activate(b"test", lambda: not self.target.exists())
        self.assertEqual(self.target.read_bytes(), b"test")
        self.assertEqual(os.stat(self.target).st_mode & 0o777, 0o644)
        self.assertEqual(run.call_count, 1)

    def test_name_collision_does_not_replace_an_administrator_file(self):
        run = self.simulate()
        self.target.write_bytes(b"administrator")
        with self.assertRaises(FileExistsError):
            ubuntu.activate(b"test", lambda: True)
        self.assertEqual(self.target.read_bytes(), b"administrator")
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["-a", "-R"])

    def test_failed_probe_stops_wizard_before_account_steps(self):
        for name in ("stdin", "stdout", "stderr"):
            self.stack.enter_context(patch.object(install.sys, name)).isatty.return_value = True
        self.stack.enter_context(patch.object(install, "STAMP", self.root / "stamp"))
        self.stack.enter_context(patch.object(install, "HANDOFF", self.root / "handoff"))
        self.stack.enter_context(patch.object(install, "prepare", return_value=False))
        self.stack.enter_context(patch.object(install, "repair_allowed", return_value=False))
        self.stack.enter_context(patch("builtins.input", side_effect=AssertionError))
        with patch.object(install, "as_login") as login, self.assertRaises(SystemExit) as failure:
            install.wizard(None)
        self.assertEqual(failure.exception.code, 3)
        login.assert_not_called()

    def test_existing_login_or_active_unit_prevents_changes(self):
        self.stack.enter_context(patch.object(install, "home", return_value=self.root))
        self.stack.enter_context(patch.object(install, "CONFIG", self.root / "config"))
        self.stack.enter_context(patch.object(ubuntu, "applicable", return_value=True))
        with patch.object(install, "systemctl", return_value=True) as control:
            self.assertFalse(install.repair_allowed())
            control.return_value = False
            self.assertTrue(install.repair_allowed())
            (self.root / ".codex").mkdir()
            (self.root / ".codex/auth.json").touch()
            self.assertFalse(install.repair_allowed())

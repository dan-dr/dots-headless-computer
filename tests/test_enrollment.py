"""Offline enrollment and login replacement with synthetic credentials."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import connector
import enroll


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.state = self.home / ".local/state/dots-headless-computer"
        self.api = Mock(owner="1" * 64)
        self.api.request.return_value = {"executor_id": "synthetic-env"}

    def run_enroll(self):
        with contextlib.redirect_stderr(io.StringIO()):
            return enroll.enroll({"home": str(self.home)}, self.api, "Example")

    def test_only_connected_is_a_successful_registry_check(self):
        config = dict(environment_id="fixture")
        for state in ("connected", "offline", "disconnected", "connecting", "pending", "unavailable"):
            self.api.request.return_value = {"status": state}
            with (
                self.subTest(state=state),
                patch.object(connector, "API", return_value=self.api),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                if state == "connected":
                    enroll.status(config)
                else:
                    with self.assertRaisesRegex(RuntimeError, "not online"):
                        enroll.status(config)
                self.assertEqual(output.getvalue(), "Registry " + state + "\n")
        self.assertTrue(all(call.kwargs == {"registry": True} for call in self.api.request.call_args_list))

    def test_ambiguous_request_has_durable_marker_and_no_repeat_post(self):
        self.api.request.side_effect = TimeoutError("synthetic timeout")
        with self.assertRaises(TimeoutError):
            self.run_enroll()
        with self.assertRaisesRegex(RuntimeError, "Prior enrollment"):
            self.run_enroll()
        self.api.request.assert_called_once()
        marker = json.loads((self.state / "enrollment-attempt.json").read_text())
        self.assertTrue(marker["attempted"])
        self.assertIn("installation_id", marker)
        self.assertFalse((self.state / "registration.json").exists())

    def test_success_reuses_saved_registration_without_post(self):
        result = self.run_enroll()
        self.assertEqual(result["label"], "Example")
        self.assertEqual(self.api.request.call_args.args[0:2], ("/flora/cca/executor", "POST"))
        self.assertEqual(self.api.request.call_args.args[2]["selected_capability_roots"], [])
        self.api.reset_mock()
        self.assertEqual(self.run_enroll(), result)
        self.api.request.assert_not_called()
        record = self.state / "registration.json"
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(record.read_text())["environment_id"], "synthetic-env")

    def test_different_owner_never_registers_a_second_time(self):
        self.run_enroll()
        self.api.owner = "2" * 64
        with self.assertRaisesRegex(RuntimeError, "different"):
            self.run_enroll()
        self.api.request.assert_called_once()

    def test_orphan_or_invalid_saved_identity_never_posts(self):
        connector.state_directory(self.home)
        for file, value in [("environment-id", "existing"), ("registration.json", '{"environment_id":".."}')]:
            path = self.state / file
            connector.record_once(path, value)
            with self.assertRaises(RuntimeError):
                self.run_enroll()
            path.unlink()
        self.api.request.assert_not_called()

    def test_requires_local_access_before_recording_mutation(self):
        self.api.check_local_access.side_effect = RuntimeError("denied")
        with self.assertRaisesRegex(RuntimeError, "denied"):
            self.run_enroll()
        self.api.request.assert_not_called()
        self.assertFalse((self.state / "enrollment-attempt.json").exists())

    def test_untrusted_display_names_cannot_enter_prompts(self):
        for label in ("", " ", "\x1b[0m", "\nnext", "x" * 101):
            with self.assertRaises(RuntimeError):
                connector.label(label)

    def test_failed_or_canceled_sign_in_never_registers(self):
        config = {"home": str(self.home), "binary": "fake", "runtime": str(self.home / "runtime")}
        with (
            patch.object(enroll, "CONFIG", self.home / "config.json"),
            patch("builtins.input", side_effect=AssertionError),
            patch.object(enroll.subprocess, "run", return_value=Mock(returncode=1)),
            patch.object(connector, "API") as api,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(RuntimeError, "Login failed"):
                enroll.login(config)
        api.assert_not_called()
        self.assertFalse((self.state / "enrollment-attempt.json").exists())

    def test_private_flow_needs_no_typed_install_login_name_or_registration(self):
        config = {"home": str(self.home), "binary": "fake", "runtime": str(self.home / "runtime")}
        with (
            patch.object(enroll, "CONFIG", self.home / "config.json"),
            patch("builtins.input", side_effect=AssertionError),
            patch.object(enroll.subprocess, "run", return_value=Mock(returncode=0)) as process,
            patch.object(connector, "API", return_value=self.api),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            enroll.login(config)
            connector.record_once(self.home / ".codex/auth.json", "simulated")
            enroll.login(config)
        process.assert_called_once()
        self.assertEqual(process.call_args.args[0][-2:], ["login", "--device-auth"])
        self.api.request.assert_called_once()
        name = self.api.request.call_args.args[2]["displayName"]
        self.assertRegex(name, r"^[A-Za-z0-9_-]+-[0-9a-f]{8}$")
        self.assertEqual(enroll.load_record(self.state)["label"], name)

    def replace_login(self, owner, confirm):
        registration = self.run_enroll()
        self.api.reset_mock()
        self.api.owner = owner
        config = dict(registration, home=str(self.home), binary="/mock/codex")
        previous = self.home / ".codex/auth.json"
        previous.parent.mkdir(mode=0o700)
        connector.record_once(previous, "prior-login")

        def fake_login(*args, **kwargs):
            connector.record_once(Path(kwargs["cwd"]) / ".codex/auth.json", "candidate")
            return Mock(returncode=0)

        with (
            patch("builtins.input", side_effect=["LOGIN", confirm]),
            patch.object(enroll.subprocess, "run", side_effect=fake_login),
            patch.object(connector, "API", return_value=self.api),
            patch.object(connector, "credential_state", return_value=("synthetic", 4102444800)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            enroll.relogin(config)
        self.api.request.assert_not_called()
        return previous

    def test_renew_login_same_owner_only(self):
        with self.assertRaisesRegex(RuntimeError, "original owner"):
            self.replace_login("2" * 64, "REPLACE")
        self.assertEqual((self.home / ".codex/auth.json").read_text(), "prior-login")
        self.assertEqual(len(list(self.home.rglob("auth.json"))), 1)

    def test_cancel_replacement_leaves_old_login(self):
        with self.assertRaisesRegex(RuntimeError, "unchanged"):
            self.replace_login("1" * 64, "")
        self.assertEqual((self.home / ".codex/auth.json").read_text(), "prior-login")

    def test_confirm_replacement_does_not_change_registration(self):
        previous = self.replace_login("1" * 64, "REPLACE")
        self.assertEqual(previous.read_text(), "candidate")
        self.assertEqual(previous.stat().st_mode & 0o777, 0o600)
        self.assertEqual(enroll.load_record(self.state)["environment_id"], "synthetic-env")
        self.assertEqual(len(list(self.home.rglob("auth.json"))), 1)


if __name__ == "__main__":
    unittest.main()

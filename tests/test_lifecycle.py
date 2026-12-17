"""Offline native supervisor lifecycle checks; no real child processes or signals."""

import base64
import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("lifecycle_connector", SCRIPTS / "connector.py")
connector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(connector)


def jwt(claims):
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return "synthetic." + encoded + ".synthetic"


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.home.chmod(0o700)
        (self.home / ".codex").mkdir(mode=0o700)
        self.auth = self.home / ".codex/auth.json"
        self.runtime = self.home / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.config = dict(
            home=str(self.home),
            runtime=str(self.runtime),
            binary="/synthetic/native",
            environment_id="synthetic-env",
        )

    def save(self, claims):
        token = jwt(claims)
        self.auth.write_text(
            json.dumps(
                dict(
                    auth_mode="chatgpt",
                    tokens=dict(access_token=token, refresh_token="synthetic", id_token="synthetic"),
                )
            )
        )
        self.auth.chmod(0o600)
        return token

    def test_state_hash_and_expiry_without_returning_secret(self):
        token = self.save(dict(exp=200000))
        self.assertEqual(
            connector.credential_state(self.config), (hashlib.sha256(token.encode()).hexdigest(), 200000)
        )

    def test_expiry_must_be_integer_not_boolean_or_missing(self):
        for claims in [dict(exp=True), dict(exp="200000"), dict(exp=200000.0), {}]:
            with self.subTest(claims=claims):
                self.save(claims)
                with self.assertRaisesRegex(RuntimeError, "expiry"):
                    connector.credential_state(self.config)

    def test_state_checks_file_privacy(self):
        self.save(dict(exp=200000))
        self.auth.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "private"):
            connector.credential_state(self.config)

    def test_status_success_without_persisted_rotation_is_insufficient(self):
        self.save(dict(exp=200000))
        with (
            patch.object(connector, "auth_status", return_value=("synthetic-new", {})) as status,
            patch.object(connector.time, "time", return_value=1000),
        ):
            with self.assertRaisesRegex(RuntimeError, "persist"):
                connector.refresh_credentials(self.config)
            status.assert_called_once_with(self.config, refresh=True)

    def test_rotation_requires_more_than_day_remaining(self):
        for expiry in [1000, 87400, 87401]:
            self.save(dict(exp=200000))

            def rotate(*args, expiry=expiry, **kwargs):
                self.save(dict(exp=expiry))

            with (
                self.subTest(expiry=expiry),
                patch.object(connector, "auth_status", side_effect=rotate),
                patch.object(connector.time, "time", return_value=1000),
            ):
                if expiry > 87400:
                    self.assertEqual(connector.refresh_credentials(self.config)[1], expiry)
                else:
                    with self.assertRaises(RuntimeError):
                        connector.refresh_credentials(self.config)

    def test_native_busy_treats_missing_or_unreadable_proc_as_busy(self):
        with patch.object(connector.Path, "glob", return_value=[]):
            self.assertTrue(connector.native_busy(123))
        child = Mock()
        child.read_text.side_effect = PermissionError()
        with patch.object(connector.Path, "glob", return_value=[child]):
            self.assertTrue(connector.native_busy(123))

    def test_native_busy_checks_every_thread_children(self):
        for contents, expected in [(["", ""], False), (["", "456\n"], True)]:
            children = [Mock() for _ in contents]
            for child, content in zip(children, contents):
                child.read_text.return_value = content
            with self.subTest(contents=contents), patch.object(connector.Path, "glob", return_value=children):
                self.assertEqual(connector.native_busy(123), expected)

    def test_renewal_backoff_survives_a_new_process_and_rejects_public_state(self):
        with patch.object(connector.time, "time", return_value=1000):
            self.assertEqual(connector.refresh_deadline(self.config), 0)
            connector.refresh_deadline(self.config, 4600)
            self.assertEqual(connector.refresh_deadline(dict(self.config)), 4600)
            path = self.home / ".codex/dots-headless-renewal.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, "private"):
                connector.refresh_deadline(self.config)

    def test_renewal_backoff_rejects_nonfinite_values(self):
        path = self.home / ".codex/dots-headless-renewal.json"
        path.write_text('{"next_attempt":NaN}')
        path.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "deadline"):
            connector.refresh_deadline(self.config)

    def run_supervisor(self, states, *, busy=False, refresh_error=False):
        handlers = {}
        sleeps = 0

        def register(number, handler):
            handlers[number] = handler

        def wait(timeout):
            nonlocal sleeps
            sleeps += 1
            if sleeps == 120:
                handlers[connector.signal.SIGTERM](None, None)
            raise connector.subprocess.TimeoutExpired("fake", timeout)

        child = Mock(pid=123)
        child.poll.return_value = None
        child.wait.side_effect = wait
        token = "synthetic.token"
        first = hashlib.sha256(token.encode()).hexdigest()
        snapshots = [(first if value == "old" else value, expiry) for value, expiry in states]
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(connector.signal, "signal", side_effect=register))
            stack.enter_context(patch.object(connector.os, "chdir"))
            stack.enter_context(patch.object(connector, "credential_state", side_effect=snapshots))
            stack.enter_context(
                patch.object(connector, "check_credentials", return_value={"access_token": token})
            )
            refresh = stack.enter_context(
                patch.object(
                    connector,
                    "refresh_credentials",
                    side_effect=RuntimeError("synthetic") if refresh_error else None,
                    return_value=(first, 200000),
                )
            )
            stack.enter_context(patch.object(connector, "native_busy", return_value=busy))
            stack.enter_context(patch.object(connector.time, "time", return_value=1000))
            result = connector.supervise(self.config, child)
        child.stdin.close.assert_called_once()
        status = json.loads((self.runtime / "supervisor-status.json").read_text())["state"]
        return result, child, refresh, status

    def test_idle_rollover_returns_to_systemd(self):
        result, child, _, status = self.run_supervisor([("old", 200000), ("new", 200001)])
        self.assertEqual(result, 0)
        child.stdin.write.assert_called_once_with(b"synthetic.token\n")
        self.assertEqual(status, "restarting-after-renewal")

    def test_busy_rollover_waits_for_existing_task(self):
        _, child, _, status = self.run_supervisor([("old", 200000), ("new", 200001)], busy=True)
        child.stdin.write.assert_called_once()
        self.assertEqual(status, "renewal-waiting-for-idle")

    def test_expired_failed_refresh_keeps_token_out_of_child(self):
        result, child, refresh, status = self.run_supervisor([("old", 999), ("old", 999)], refresh_error=True)
        self.assertEqual(result, 1)
        child.stdin.write.assert_not_called()
        refresh.assert_called_once()
        self.assertEqual(status, "credentials-expired")

    def test_near_expiry_refresh_starts_with_new_snapshot(self):
        _, child, refresh, _ = self.run_supervisor([("old", 2000), ("old", 200000)])
        child.stdin.write.assert_called_once()
        refresh.assert_called_once()

    def test_login_owner_bound_to_workspace_and_user(self):
        def identity(account, user):
            return jwt(
                {"https://api.openai.com/auth": {"chatgpt_account_id": account, "chatgpt_user_id": user}}
            )

        saved = connector.owner_hash(identity("a", "user"))
        self.assertNotEqual(saved, connector.owner_hash(identity("b", "user")))
        self.assertNotEqual(saved, connector.owner_hash(identity("a", "different")))
        with self.assertRaises(RuntimeError):
            connector.owner_hash(identity("a", ""))


if __name__ == "__main__":
    unittest.main()
